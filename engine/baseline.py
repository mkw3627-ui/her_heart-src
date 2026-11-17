# -*- coding: utf-8 -*-
"""日常基线 + 偏离检测 + 波动频率（怀疑系统第二期，纯函数，无宿主依赖）。

输入是 activity_stream 的记录列表（``ts`` / ``app`` / ``title`` / ``media`` / ``idle_s``）。
这里只回答三件事，不做任何好坏判断（「是不是出轨」交给后续 deepseek 对照证据）：

1) **日常基线**：主人在某「星期几 × 2 小时时段」通常用哪些 app、频率多少；
2) **偏离检测**：当前 app 是否离开了这个时段的日常（偏离度 0.0 / 1.0）；
3) **波动频率**：最近 24h 内偏离了几次 → 换算成怀疑增量。

纯函数：不读文件、不联网、不碰宿主；记录由调用方从 activity_stream 读好后传入。
"""

from __future__ import annotations

import time

__all__ = [
    "build_baseline",
    "detect_deviation",
    "count_waves",
    "apply_waves",
    "wave_increment",
    "WINDOW_SECONDS",
    "COMMON_SHARE",
    "COMMON_MIN_COUNT",
    "MIN_BUCKET_SAMPLES",
    "WAVE_STEP",
    "WAVE_SATURATE",
    "WAVE_STEP_HIGH",
]

# 2 小时一桶：一天 12 个时段（0~11）。
HOUR_BUCKET_HOURS = 2
# 24h 滑窗：只看最近的波动，避免旧账一直压着怀疑值。
WINDOW_SECONDS = 24 * 3600
# 「常见 app」判据：份额 ≥ 20% 且至少出现过 2 次。
# 只看一次的偶发 app 不算日常（不然任何新开一次的程序都会被当成习惯）。
COMMON_SHARE = 0.20
COMMON_MIN_COUNT = 2
# 某个时段样本太少（新装 / 刚启动）→ 不判断偏离，fail-open 不冤枉。
MIN_BUCKET_SAMPLES = 3
# 波动增量（可调）：1 次 +0.10、2 次 +0.20、3 次 +0.30；第 4 次起每次再 +0.30。
WAVE_STEP = 0.10
WAVE_SATURATE = 3
WAVE_STEP_HIGH = 0.30


def _as_ts(value):
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    return ts if ts > 0 else None


def _clean_app(value) -> str:
    return " ".join(str(value or "").split())[:60]


def hour_bucket(ts, bucket_hours: int = HOUR_BUCKET_HOURS) -> int:
    """时间戳 → 当天第几个 2 小时时段（0~11，本地时间，按主人作息）。"""
    return time.localtime(float(ts)).tm_hour // max(1, int(bucket_hours))


def day_bucket(ts, bucket_hours: int = HOUR_BUCKET_HOURS) -> tuple[int, int]:
    """时间戳 → (星期几 0=周一, 2 小时时段)。基线和检测共用同一把钥匙。"""
    tm = time.localtime(float(ts))
    return int(tm.tm_wday), int(tm.tm_hour) // max(1, int(bucket_hours))


def _key(weekday: int, bucket: int) -> str:
    return "%d-%d" % (weekday, bucket)


def build_baseline(records) -> dict:
    """按 (星期几, 2 小时时段) 聚合「最常见的 app + 出现频率」。

    返回 ``{"buckets": {key: {"apps", "frequency", "common", "total", "enough"}}}``。
    ``common`` 是该时段里份额 ≥ ``COMMON_SHARE`` 且出现 ≥ ``COMMON_MIN_COUNT`` 次的 app，
    按频率从高到低排列；``enough`` 表示样本够不够做偏离判断。
    """
    buckets: dict[str, dict] = {}
    for item in records or ():
        if not isinstance(item, dict):
            continue
        app = _clean_app(item.get("app"))
        ts = _as_ts(item.get("ts"))
        if not app or ts is None:
            continue
        key = _key(*day_bucket(ts))
        bucket = buckets.setdefault(key, {"apps": {}, "total": 0})
        bucket["apps"][app] = int(bucket["apps"].get(app) or 0) + 1
        bucket["total"] = int(bucket["total"]) + 1

    for bucket in buckets.values():
        total = int(bucket["total"])
        frequency = {app: (count / total if total else 0.0)
                     for app, count in bucket["apps"].items()}
        common = [app for app, count in bucket["apps"].items()
                  if count >= COMMON_MIN_COUNT and frequency[app] >= COMMON_SHARE]
        common.sort(key=lambda app: (-frequency[app], app))
        bucket["frequency"] = {app: round(value, 4) for app, value in frequency.items()}
        bucket["common"] = common
        bucket["enough"] = total >= MIN_BUCKET_SAMPLES

    return {"buckets": buckets, "common_share": COMMON_SHARE,
            "common_min_count": COMMON_MIN_COUNT, "min_samples": MIN_BUCKET_SAMPLES}


def _latest_record(records, now: float):
    """now 之前（含）最近的一条有 app 的记录 → (app, ts)。没有就 None。"""
    latest = None
    for item in records or ():
        if not isinstance(item, dict):
            continue
        app = _clean_app(item.get("app"))
        ts = _as_ts(item.get("ts"))
        if not app or ts is None or ts > now:
            continue
        if latest is None or ts > latest[1]:
            latest = (app, ts)
    return latest


def detect_deviation(records, baseline, now: float) -> float:
    """当前 app 是否在该时段的日常里：不在 → 1.0，在 → 0.0。

    没有当前记录 / 该时段样本不足 → 0.0（没有日常就不谈偏离，绝不乱判）。
    """
    current = _latest_record(records, float(now))
    if current is None:
        return 0.0
    app, ts = current
    bucket = ((baseline or {}).get("buckets") or {}).get(_key(*day_bucket(ts)))
    if not isinstance(bucket, dict) or not bucket.get("enough"):
        return 0.0
    return 0.0 if app in (bucket.get("common") or []) else 1.0


def count_waves(records, now: float, window: float = WINDOW_SECONDS,
                baseline: dict | None = None, since: float | None = None) -> int:
    """24h 滑窗内「偏离日常」的波动次数。

    - ``since``：只数这个时间点之后的记录（调用方用它避免同一批波动每个 tick 重算）；
    - ``baseline``：默认用 **窗口之前** 的记录聚合（日常基线不该被正在发生的波动污染）；
    - 同一次偏离里同一个 app 的连续记录（窗口标题变了但程序没换）只算一次，
      否则浏览器切几个标签页就能把怀疑刷满。
    """
    now = float(now)
    floor = now - float(window)
    if since is not None:
        floor = max(floor, float(since))
    if not isinstance(baseline, dict):
        history = [item for item in (records or ())
                   if isinstance(item, dict)
                   and (_as_ts(item.get("ts")) is not None)
                   and float(_as_ts(item.get("ts"))) <= floor]
        baseline = build_baseline(history)

    waves = 0
    last_app = ""
    last_deviated = False
    for item in sorted((r for r in (records or ()) if isinstance(r, dict)),
                       key=lambda r: float(_as_ts(r.get("ts")) or 0.0)):
        ts = _as_ts(item.get("ts"))
        app = _clean_app(item.get("app"))
        if ts is None or not app:
            continue
        if ts <= floor or ts > now:
            continue
        bucket = ((baseline.get("buckets") or {}).get(_key(*day_bucket(ts))))
        deviated = bool(isinstance(bucket, dict) and bucket.get("enough")
                        and app not in (bucket.get("common") or []))
        # 同一个 app 连着偏离（标题变了、程序没换）算一次波动。
        if deviated and not (last_deviated and app == last_app):
            waves += 1
        last_app, last_deviated = app, deviated
    return waves


def wave_increment(waves: int) -> float:
    """波动次数 → 基础怀疑增量（情绪门之外）。"""
    try:
        count = max(0, int(waves))
    except (TypeError, ValueError):
        return 0.0
    if count <= 0:
        return 0.0
    if count <= WAVE_SATURATE:
        return WAVE_STEP * count
    return WAVE_STEP * WAVE_SATURATE + WAVE_STEP_HIGH * (count - WAVE_SATURATE)


def apply_waves(suspicion, waves: int, sensitivity: float = 1.0) -> float:
    """把波动增量累加到 suspicion：Δ = 基础增量 × 情绪门，clamp 0~1。

    ``sensitivity`` 来自第一期 ``_suspicion_sensitivity(valence)``：
    开心（>1 以下）压低、低落放大。这里自带 clamp（baseline 不反向依赖 choice，
    避免循环导入；语义与第一期 ``_clamp`` 相同）。
    """
    try:
        before = float(suspicion)
    except (TypeError, ValueError):
        before = 0.0
    try:
        gate = max(0.0, float(sensitivity))
    except (TypeError, ValueError):
        gate = 1.0
    value = before + wave_increment(waves) * gate
    return max(0.0, min(1.0, value))
