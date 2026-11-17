# -*- coding: utf-8 -*-
"""怀疑系统第四期单测：怀疑来源压心情 / 证据对照三档回写 / 等待缩短 / 沉默加速。

覆盖派工单：
- mood_engine 加「怀疑」来源，valence 降 0.15 × suspicion；0.7 以上语气转烦躁；
- ask_expire 随 suspicion 缩短（0 → 600 秒，且单调递减）；
- 证据对照三档回写：对不上 +0.20、对得上 -0.15、无实质保持；
- 沉默加速：怀疑越高降幅越大、Δsuspicion 封顶 1.0；
- 「对不上」每条额外压 valence -0.15（仍走 mood 来源）。

全部纯内存：模型一律不调，不读写宿主记忆。
"""

import json
import os
import sys
from datetime import datetime

import pytest

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from engine.choice import ask_expire, choice_tick  # noqa: E402
from engine.derive import parse_decision  # noqa: E402
from engine.mood_engine import (  # noqa: E402
    EVIDENCE_MISMATCH_VALENCE,
    compute,
    silence_drift,
    silence_suspicion,
)

NOW = 1_800_000_000.0
NOON = datetime(2026, 11, 11, 15, 0, 0)   # 15 点：不触发任何时段分支
AFFECT = {"status": "ok", "label": "calm",
          "affect_dimensions": {"valence": 0.2, "arousal": 0.5}}
POSTURE = {"self_blame": 0.0, "want_reconcile": 0.0, "avoid": 0.0,
           "confront": 0.0, "cling": 0.0}


def mood(**kwargs):
    return compute(affect=AFFECT, situation={"presence": "idle"}, now=NOON, **kwargs)


# ---------------- 1. mood_engine：怀疑是「来源」，不是硬改 ----------------

def test_suspicion_is_a_source_and_lowers_valence():
    base = mood()
    suspicious = mood(suspicion=0.6)
    # 默认 0：旧行为逐字不变（没有怀疑来源）
    assert "怀疑" not in {item["source"] for item in base["sources"]}
    # 有怀疑：来源排在第一位（不会被 sources[:8] 截断），压 valence 0.15×0.6=0.09
    assert suspicious["sources"][0]["source"] == "怀疑"
    assert "怀疑度 0.60" in suspicious["sources"][0]["text"]
    assert base["valence"] - suspicious["valence"] == pytest.approx(0.09, abs=0.011)


def test_high_suspicion_turns_tone_irritable():
    low = mood(suspicion=0.3)
    high = mood(suspicion=0.8)
    assert "烦躁" not in low["tone_hint"] and "不耐烦" not in low["tone_hint"]
    assert "不耐烦" in high["tone_hint"] or "烦躁" in high["tone_hint"]
    assert "你到底在干嘛" in high["tone_hint"]


def test_evidence_mismatch_source_costs_valence_per_item():
    base = mood()
    one = mood(evidence_mismatch=1)
    two = mood(evidence_mismatch=2)
    assert base["valence"] - one["valence"] == pytest.approx(
        EVIDENCE_MISMATCH_VALENCE, abs=0.011)
    assert one["valence"] - two["valence"] == pytest.approx(
        EVIDENCE_MISMATCH_VALENCE, abs=0.011)
    assert "证据对照" in {item["source"] for item in one["sources"]}


# ---------------- 2. 等待缩短：ask_expire ----------------

def test_ask_expire_shortens_with_suspicion():
    assert ask_expire(0.0) == pytest.approx(600.0)
    # 公式按派工单 600/(1+9s)；实际输出与派工单注释里的示意值不同，见报告
    assert ask_expire(0.6) == pytest.approx(600.0 / 6.4)
    assert ask_expire(0.8) == pytest.approx(600.0 / 8.2)
    assert ask_expire(1.0) == pytest.approx(60.0)
    # 单调：怀疑越高等得越短
    assert ask_expire(1.0) < ask_expire(0.8) < ask_expire(0.6) < ask_expire(0.0)
    # 脏值 / 越界都落在 [60, 600]
    assert ask_expire(-1.0) == pytest.approx(600.0)
    assert ask_expire(2.0) == pytest.approx(60.0)
    assert ask_expire("abc") == pytest.approx(600.0)


# ---------------- 3. 证据对照三档回写 ----------------

def tick_with_evidence(state, evidence_match, now=NOW):
    derive = {
        "action": "speak.derive",
        "source": "derive:model",
        "strength": 0.6,
        "reason": "顺着刚才的话问一句",
        "query": "今天加班到几点",
        "relational_posture": dict(POSTURE),
    }
    if evidence_match is not None:
        derive["relational_posture"]["evidence_match"] = evidence_match
    return choice_tick(
        state, {"user_active": True, "events": [], "derive": derive}, now=now)["state"]


def test_evidence_mismatch_raises_suspicion():
    assert tick_with_evidence({"suspicion": 0.3}, "mismatch")["suspicion"] == \
        pytest.approx(0.5)
    # clamp 到 1.0
    assert tick_with_evidence({"suspicion": 0.9}, "mismatch")["suspicion"] == \
        pytest.approx(1.0)


def test_evidence_match_lowers_suspicion():
    assert tick_with_evidence({"suspicion": 0.5}, "match")["suspicion"] == \
        pytest.approx(0.35)
    # clamp 到 0.0
    assert tick_with_evidence({"suspicion": 0.05}, "match")["suspicion"] == \
        pytest.approx(0.0)


def test_no_substantive_evidence_keeps_suspicion():
    # "none" 与「整个键缺失」都必须保持原值（绝不补 0）
    assert tick_with_evidence({"suspicion": 0.42}, "none")["suspicion"] == \
        pytest.approx(0.42)
    assert tick_with_evidence({"suspicion": 0.42}, None)["suspicion"] == \
        pytest.approx(0.42)


def _decision(**extra):
    obj = {"should_derive": True, "reply_hint": "问问刚才的事"}
    obj.update(extra)
    return json.dumps(obj, ensure_ascii=False)


def test_parse_decision_carries_explicit_evidence_match():
    got = parse_decision(_decision(relational_posture={"evidence_match": "对不上"}))
    assert got["relational_posture"]["evidence_match"] == "mismatch"


def test_parse_decision_infers_evidence_match_from_suggestion():
    high = parse_decision(_decision(relational_posture={"suspicion": 0.8}))
    low = parse_decision(_decision(relational_posture={"suspicion": 0.1}))
    assert high["relational_posture"]["evidence_match"] == "mismatch"
    assert low["relational_posture"]["evidence_match"] == "match"


def test_parse_decision_without_suggestion_has_no_evidence_match():
    got = parse_decision(_decision(relational_posture={}))
    assert "evidence_match" not in got["relational_posture"]


# ---------------- 4. 沉默加速 ----------------

def test_silence_drift_is_hourly_and_accelerated_by_suspicion():
    quiet = silence_drift(3600, 0.0)
    suspicious = silence_drift(3600, 0.8)
    assert quiet[0] == pytest.approx(-0.02)
    assert quiet[1] == pytest.approx(0.05)
    assert suspicious[0] == pytest.approx(-0.036)      # 0.02 × (1+0.8)
    assert suspicious[1] == pytest.approx(0.09)        # 0.05 × (1+0.8)
    assert silence_drift(2 * 3600, 0.8)[0] == pytest.approx(-0.072)
    # 怀疑越高，同样沉默时长降得越多
    assert silence_drift(3600, 0.9)[0] < silence_drift(3600, 0.1)[0]


def test_silence_suspicion_caps_at_one_and_is_monotonic():
    assert silence_suspicion(0.0, 0) == pytest.approx(0.0)
    assert silence_suspicion(0.5, 3600) == pytest.approx(0.575)
    assert silence_suspicion(0.95, 2 * 3600) == pytest.approx(1.0)   # 正反馈封顶
    assert silence_suspicion(0.9, 3600) > silence_suspicion(0.2, 3600)


def test_compute_silence_drop_grows_with_suspicion():
    calm = compute(affect=AFFECT, situation={"presence": "active"},
                   now=NOON, since_user_chat_seconds=7 * 3600)
    suspicious = compute(affect=AFFECT, situation={"presence": "active"},
                         now=NOON, since_user_chat_seconds=7 * 3600, suspicion=0.8)
    assert calm["mood"] == "sulky"
    assert suspicious["valence"] < calm["valence"]
    assert "沉默加速" in {item["source"] for item in suspicious["sources"]}
