# -*- coding: utf-8 -*-
"""怀疑记忆条目（doubts）—— 怀疑不是瞬时标量，是「有来由、会淡忘」的记忆。

2026-11-13 用户要求：一次感情纠纷的怀疑不会因为说了句好话就降，只会随时间淡忘；
淡忘时长由怀疑程度决定（感情类约 1 个月 ~ 1 年，其他类 1 ~ 3 天）；
同题目的多次怀疑合并成一条（程度提高、淡忘拉长），不新开条目。

纯函数、无 I/O、无宿主依赖。
"""
from __future__ import annotations

from typing import Any

# 条目容量：太多会撑爆 state.json，且正常人不会同时记几百件事。
MAX_DOUBTS = 12

# 淡忘时长（秒）。degree 越高 → 淡忘越慢（时长在区间内按 degree 插值）。
FORGET_SECONDS_EMOTIONAL_MIN = 30 * 24 * 3600.0    # 约 1 个月（低程度）
FORGET_SECONDS_EMOTIONAL_MAX = 365 * 24 * 3600.0   # 约 1 年（满程度）
FORGET_SECONDS_OTHER_MIN = 1 * 24 * 3600.0         # 约 1 天
FORGET_SECONDS_OTHER_MAX = 3 * 24 * 3600.0         # 约 3 天
# 其他类：最后一次触发起满 1 周零新触发 → 整个条目删除（完全淡忘）。
OTHER_HARD_FORGET_SECONDS = 7 * 24 * 3600.0

EMOTIONAL = "emotional"
OTHER = "other"


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clamp01(value: Any) -> float:
    return max(0.0, min(1.0, _f(value, 0.0)))


def forget_seconds(kind: str, degree: float) -> float:
    """这条怀疑要多久才自然淡忘干净（秒）。程度越高忘得越慢。"""
    d = _clamp01(degree)
    if str(kind) == EMOTIONAL:
        return FORGET_SECONDS_EMOTIONAL_MIN + d * (FORGET_SECONDS_EMOTIONAL_MAX - FORGET_SECONDS_EMOTIONAL_MIN)
    return FORGET_SECONDS_OTHER_MIN + d * (FORGET_SECONDS_OTHER_MAX - FORGET_SECONDS_OTHER_MIN)


def normalize_doubts(raw: Any) -> list[dict[str, Any]]:
    """把 state 里的 doubts 洗成合法条目列表；脏值丢弃，超出容量截断。"""
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        kind = EMOTIONAL if str(item.get("kind")) == EMOTIONAL else OTHER
        degree = _clamp01(item.get("degree"))
        first_at = _f(item.get("first_at"))
        last_trigger = _f(item.get("last_trigger_at")) or first_at
        if first_at <= 0 or degree <= 0:
            continue
        topic = str(item.get("topic") or "").strip()[:60]
        out.append({
            "id": str(item.get("id") or "")[:20],
            "kind": kind,
            "topic": topic,
            "degree": round(degree, 4),
            "first_at": round(first_at, 3),
            "last_trigger_at": round(last_trigger, 3),
            "last_evidence_at": round(_f(item.get("last_evidence_at")), 3),
            "triggers": max(1, int(_f(item.get("triggers"), 1))),
        })
    out.sort(key=lambda x: x["last_trigger_at"])
    return out[-MAX_DOUBTS:]


def decay_doubts(doubts: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """按时间淡忘：返回衰减后的条目（不改入参）。完全淡忘的条目被删除。"""
    result: list[dict[str, Any]] = []
    for raw in doubts or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        kind = str(item.get("kind") or OTHER)
        degree = _clamp01(item.get("degree"))
        last_trigger = _f(item.get("last_trigger_at")) or _f(item.get("first_at"))
        span = forget_seconds(kind, degree)
        elapsed = max(0.0, now - last_trigger)
        # 其他类：最后一次触发起满 1 周 → 整个删掉（完全淡忘）。
        if kind != EMOTIONAL and elapsed >= OTHER_HARD_FORGET_SECONDS:
            continue
        if span > 0:
            remaining = max(0.0, degree * (1.0 - elapsed / span))
        else:
            remaining = 0.0
        if remaining <= 0.001:
            continue
        item["degree"] = round(remaining, 4)
        result.append(item)
    return _recap(result)


def _recap(doubts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    doubts.sort(key=lambda x: _f(x.get("last_trigger_at")))
    return doubts[-MAX_DOUBTS:]


def add_trigger(
    doubts: list[dict[str, Any]], *,
    kind: str, topic: str, degree_step: float,
    now: float, source: str = "",
) -> list[dict[str, Any]]:
    """新增/合并一次怀疑触发。

    同一 kind + topic 的已有条目 → 合并（程度提高、触发次数+1、刷新最近触发时间），
    不新开条目；否则新建一条。
    """
    kind = EMOTIONAL if str(kind) == EMOTIONAL else OTHER
    topic = str(topic or "").strip()[:60]
    items = [dict(x) for x in (doubts or []) if isinstance(x, dict)]
    for item in items:
        same_kind = str(item.get("kind") or OTHER) == kind
        same_topic = str(item.get("topic") or "").strip() == topic
        if same_kind and same_topic:
            item["degree"] = round(_clamp01(_f(item.get("degree")) + abs(degree_step)), 4)
            item["last_trigger_at"] = round(now, 3)
            item["triggers"] = max(1, int(_f(item.get("triggers"), 1))) + 1
            return _recap(items)
    items.append({
        "id": "%s-%d" % (kind, int(now)),
        "kind": kind,
        "topic": topic,
        "degree": round(_clamp01(abs(degree_step)), 4),
        "first_at": round(now, 3),
        "last_trigger_at": round(now, 3),
        "last_evidence_at": 0.0,
        "triggers": 1,
    })
    return _recap(items)


def aggregate(doubts: list[dict[str, Any]]) -> float:
    """活跃怀疑的整体强度（0~1），给打分 / 心境用。

    取「所有条目里最强的那个」并轻微叠加其他条目（同题合并已在 add_trigger 完成），
    避免多小事叠成满值、也避免被一堆弱条目淹没。
    """
    degrees = [_clamp01(x.get("degree")) for x in (doubts or []) if isinstance(x, dict)]
    if not degrees:
        return 0.0
    degrees.sort(reverse=True)
    top = degrees[0]
    rest = sum(degrees[1:]) * 0.15
    return _clamp01(top + rest)


def emotional_max(doubts: list[dict[str, Any]]) -> float:
    """感情类怀疑的最高程度（感情问题不因说话降，只随时间淡忘）。"""
    vals = [_clamp01(x.get("degree")) for x in (doubts or [])
            if isinstance(x, dict) and str(x.get("kind")) == EMOTIONAL]
    return max(vals) if vals else 0.0


def evidence_frequency_factor(doubts: list[dict[str, Any]]) -> float:
    """翻证据的勤快程度（1.0 ~ 3.0）：怀疑越重翻得越勤。

    返回的是「相对基线的倍数」，调用方据此缩短间隔 / 加大力度，不是绝对秒数。
    """
    agg = aggregate(doubts)
    return 1.0 + 2.0 * agg


def migrate_scalar(raw_state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    """旧状态迁移：把老的 suspicion 标量变成 1 条种子条目（向后兼容）。

    ``now`` 传 0 时用 1.0 占位（避免被 normalize 的 first_at<=0 丢掉），
    真正的触发时间由第一次 tick 按当前时间补上。
    """
    st = raw_state if isinstance(raw_state, dict) else {}
    existing = normalize_doubts(st.get("doubts"))
    if existing:
        return existing
    legacy = _clamp01(st.get("suspicion"))
    if legacy <= 0.01:
        return []
    stamp = now if now and now > 0 else 1.0
    return [{
        "id": "legacy-0",
        "kind": EMOTIONAL,
        "topic": "旧怀疑（迁移）",
        "degree": round(legacy, 4),
        "first_at": round(stamp, 3),
        "last_trigger_at": round(stamp, 3),
        "last_evidence_at": 0.0,
        "triggers": 1,
    }]
