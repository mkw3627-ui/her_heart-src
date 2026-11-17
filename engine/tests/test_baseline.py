# -*- coding: utf-8 -*-
"""怀疑系统第二期单测：日常基线 + 偏离检测 + 波动频率。

覆盖派工单：
- 聚合基线：按 (星期几, 2 小时时段) 聚合，常见 app 有频率、偶发 app 不算日常；
- detect_deviation：当前 app 不在基线 → 1.0，在 → 0.0，样本不足 → 0.0；
- count_waves：24h 滑窗计数（构造 3 次偏离 → 3），同 app 连续偏离只算一次；
- 波动增量累加到 suspicion：1 次 +0.10、2 次 +0.20、3 次 +0.30（乘情绪门）；
- choice_tick 接线：只累加新记录，同一批波动不会每个 tick 重复加。

全部纯内存：时间固定、不读真实活动流、不依赖宿主。
"""

import os
import sys
from datetime import datetime

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from engine.baseline import (  # noqa: E402
    apply_waves,
    build_baseline,
    count_waves,
    detect_deviation,
    wave_increment,
)
from engine.choice import choice_tick  # noqa: E402


def ts(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute).timestamp()


def rec(app, t, title=""):
    return {"ts": t, "app": app, "title": title, "media": "", "idle_s": 0.0}


MONDAYS = ((2026, 10, 19), (2026, 10, 26), (2026, 11, 2))  # 三个周一，同一时段
NOW = ts(2026, 11, 9, 20, 0)                                 # 周一晚上


def routine_records():
    """周一 10:00~12:00 的日常：Code 为主、Chrome 辅助，Zoom 只出现一次。"""
    items = []
    for year, month, day in MONDAYS:
        items += [rec("Code", ts(year, month, day, 10, 5)),
                  rec("Code", ts(year, month, day, 10, 40)),
                  rec("Chrome", ts(year, month, day, 11, 10))]
    items.append(rec("Zoom", ts(*MONDAYS[0], 10, 50)))  # 偶发一次，不算日常
    return items


def deviating_records():
    """周一 10 点前后切到三个没见过的程序（都在 NOW 的 24h 窗口内）。"""
    return [rec("Steam", ts(2026, 11, 9, 10, 5)),
            rec("WeChat", ts(2026, 11, 9, 10, 15)),
            rec("Douyin", ts(2026, 11, 9, 10, 45))]


# ── 1. 聚合基线 ─────────────────────────────────────────────────────────

def test_build_baseline_groups_by_weekday_and_hour_bucket():
    baseline = build_baseline(routine_records())
    bucket = baseline["buckets"]["0-5"]           # 周一 × 10~11 点
    assert bucket["total"] == 10
    assert bucket["enough"] is True
    assert "Code" in bucket["common"] and "Chrome" in bucket["common"]
    assert abs(bucket["frequency"]["Code"] - 0.6) < 1e-9
    assert "Zoom" not in bucket["common"], "只出现一次的偶发 app 不算日常"


def test_build_baseline_ignores_bad_records():
    baseline = build_baseline([{"ts": "坏", "app": "Code"}, {"ts": NOW, "app": ""}, None])
    assert baseline["buckets"] == {}


# ── 2. 偏离检测 ─────────────────────────────────────────────────────────

def test_detect_deviation_inside_routine_is_zero():
    baseline = build_baseline(routine_records())
    records = [rec("Code", ts(2026, 11, 9, 10, 30))]
    assert detect_deviation(records, baseline, now=ts(2026, 11, 9, 11, 0)) == 0.0


def test_detect_deviation_outside_routine_is_one():
    baseline = build_baseline(routine_records())
    records = [rec("Steam", ts(2026, 11, 9, 10, 30))]
    assert detect_deviation(records, baseline, now=ts(2026, 11, 9, 11, 0)) == 1.0


def test_detect_deviation_without_enough_history_fails_open():
    baseline = build_baseline(routine_records())
    # 周一晚上没有足够样本 → 不判断偏离
    records = [rec("Foo", ts(2026, 11, 9, 22, 10))]
    assert detect_deviation(records, baseline, now=ts(2026, 11, 9, 23, 0)) == 0.0
    assert detect_deviation([], baseline, now=NOW) == 0.0


# ── 3. 24h 波动计数 ─────────────────────────────────────────────────────

def test_count_waves_counts_three_deviations():
    records = routine_records() + deviating_records()
    assert count_waves(records, NOW) == 3


def test_count_waves_merges_same_app_title_changes():
    records = routine_records() + [
        rec("Steam", ts(2026, 11, 9, 10, 5), title="商店"),
        rec("Steam", ts(2026, 11, 9, 10, 6), title="打折"),
        rec("Steam", ts(2026, 11, 9, 10, 7), title="库"),
    ]
    assert count_waves(records, NOW) == 1, "同一个 app 换标题不算多次波动"


def test_count_waves_since_only_counts_new_records():
    records = routine_records() + deviating_records()
    assert count_waves(records, NOW, since=ts(2026, 11, 9, 10, 30)) == 1
    assert count_waves(records, NOW, since=NOW) == 0


def test_count_waves_uses_history_before_window_as_baseline():
    # 窗口里的偏离记录不能把自己抬成「日常」：基线只取 24h 之前的记录
    records = routine_records() + deviating_records()
    assert count_waves(records, NOW) == 3


# ── 4. 增量累加到 suspicion ─────────────────────────────────────────────

def test_wave_increment_follows_frequency_steps():
    assert wave_increment(0) == 0.0
    assert abs(wave_increment(1) - 0.10) < 1e-9
    assert abs(wave_increment(2) - 0.20) < 1e-9
    assert abs(wave_increment(3) - 0.30) < 1e-9
    assert abs(wave_increment(4) - 0.60) < 1e-9   # 第 4 次起每次再 +0.30


def test_apply_waves_accumulates_and_clamps():
    assert abs(apply_waves(0.0, 1) - 0.10) < 1e-9
    assert abs(apply_waves(0.0, 2) - 0.20) < 1e-9
    assert abs(apply_waves(0.0, 3) - 0.30) < 1e-9
    assert apply_waves(0.95, 3) == 1.0
    assert apply_waves("坏值", 1) == 0.10


def test_apply_waves_respects_emotion_gate():
    assert apply_waves(0.0, 1, sensitivity=0.0) == 0.0          # 很开心：完全不敏感
    assert abs(apply_waves(0.0, 1, sensitivity=1.5) - 0.15) < 1e-9


# ── 5. choice_tick 接线 ─────────────────────────────────────────────────

def _tick(state, records, valence=None):
    percepts = {"user_active": True, "events": [], "activity_records": records}
    if valence is not None:
        percepts["mood"] = {"valence": valence, "arousal": 0.5}
    return choice_tick(state, percepts, now=NOW)


def test_choice_tick_adds_waves_to_suspicion_once():
    records = routine_records() + deviating_records()
    first = _tick(None, records)
    assert abs(first["state"]["suspicion"] - 0.30) < 1e-9
    # 同一批记录再跑一拍：只处理 baseline_at 之后的新记录，不重复累加
    second = _tick(first["state"], records)
    assert abs(second["state"]["suspicion"] - 0.30) < 1e-9


def test_choice_tick_happy_mood_suppresses_deviation():
    records = routine_records() + deviating_records()
    result = _tick(None, records, valence=1.0)   # 情绪门敏感度 = 0
    assert result["state"]["suspicion"] == 0.0


def test_choice_tick_without_activity_records_is_unchanged():
    result = choice_tick(None, {"user_active": True, "events": []}, now=NOW)
    assert result["state"]["suspicion"] == 0.0
    assert result["state"]["baseline_at"] == 0.0
