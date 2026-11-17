# -*- coding: utf-8 -*-
"""关系姿态 5 连续值（第二期第一单）单测。

覆盖派工单 §5.2 指定的 5 条：
- parse_decision 解析五值（含缺省全 0 / 非数字按 0 / 超界 clamp）；
- build_prompt 含 relational_posture 指令 + relational_anchor 段；
- derive_candidate 把 posture 透传到 spec；
- build_card 的 want_to_look / look_posture 随情绪连续变化；
- build_card 不传 mood 时向后兼容（0.5 / 全 0）。

全部纯内存：模型一律 stub，不调 API、不读写宿主记忆。
"""

import json
import os
import sys

import pytest

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from engine.derive import POSTURE_KEYS, build_prompt, derive_candidate, parse_decision  # noqa: E402
from engine.situation import build_card  # noqa: E402


def snap(**parts):
    return {"at": 1000.0, "parts": parts, "errors": []}


POSTURE = {
    "self_blame": 0.2,
    "want_reconcile": 0.7,
    "avoid": 0.1,
    "confront": 0.0,
    "cling": 0.4,
}


def decision_raw(posture=None, **extra):
    obj = {"should_derive": True, "reply_hint": "问问他刚才那事"}
    obj.update(extra)
    if posture is not None:
        obj["relational_posture"] = posture
    return json.dumps(obj, ensure_ascii=False)


# ---------------- 1. parse_decision 五值 ----------------

def test_parse_decision_posture_five_values():
    got = parse_decision(decision_raw(POSTURE))
    assert got is not None
    assert got["relational_posture"] == POSTURE


def test_parse_decision_posture_defaults_non_number_and_clamp():
    # 缺 relational_posture → 五值全 0
    missing = parse_decision(decision_raw(None))
    assert missing["relational_posture"] == {key: 0.0 for key in POSTURE_KEYS}
    # 非 dict（字符串）→ 同样全 0
    assert parse_decision(decision_raw("0.5"))["relational_posture"] == {
        key: 0.0 for key in POSTURE_KEYS}
    # 非数字按 0、None 按 0、超界 clamp 到 0~1
    mixed = parse_decision(decision_raw({
        "self_blame": "abc", "want_reconcile": None, "avoid": 1.8,
        "confront": -0.4, "cling": 0.4567,
    }))["relational_posture"]
    assert mixed == {
        "self_blame": 0.0, "want_reconcile": 0.0, "avoid": 1.0,
        "confront": 0.0, "cling": 0.457,
    }


# ---------------- 2. build_prompt 指令 + anchor ----------------

def test_build_prompt_has_posture_instruction_and_anchor():
    plain = build_prompt("今天把那个功能写完了")
    for key in POSTURE_KEYS:
        assert key in plain
    assert "relational_posture" in plain
    assert "关系姿态" in plain
    assert "她最近在意的" not in plain

    anchored = build_prompt("今天把那个功能写完了", relational_anchor="刚才闹别扭还没说开")
    assert "她最近在意的（来自连续心境）：刚才闹别扭还没说开" in anchored
    # anchor 段在「请判断」之前
    assert anchored.index("她最近在意的") < anchored.index("请判断：")


# ---------------- 3. derive_candidate 透传 ----------------

def test_derive_candidate_passes_posture_through():
    seen = {}

    def model_fn(prompt):
        seen["prompt"] = prompt
        return decision_raw(POSTURE)

    spec = derive_candidate(
        text="今天把那个功能写完了", mood_hint="有点累",
        relational_anchor="她担心自己刚才说重了", model_fn=model_fn,
    )
    assert spec is not None
    assert spec["action"] == "speak.derive"
    assert spec["relational_posture"] == POSTURE
    assert "她最近在意的（来自连续心境）：她担心自己刚才说重了" in seen["prompt"]


# ---------------- 4. build_card：情绪滤镜连续变化 ----------------

def test_build_card_want_to_look_and_posture_track_mood():
    base = {"tendencies": {"curious": 0.6}}
    # 开心（valence 正）→ 观察意愿高
    happy = build_card(snap(), mood=dict(base, valence_signed=0.4))
    assert happy["want_to_look"] == pytest.approx(0.6 + 0.3 * 0.4 + 0.2, abs=1e-3)
    # 难过（valence 负）→ 明显更低
    sad = build_card(snap(), mood=dict(base, valence_signed=-0.8))
    assert sad["want_to_look"] == pytest.approx(0.6 - 0.3 * 0.8 + 0.2, abs=1e-3)
    assert sad["want_to_look"] < happy["want_to_look"]
    # 自责 → 再低（连续减法，不是分支）
    blamed = build_card(snap(), mood=dict(base, valence_signed=-0.8),
                        relational_posture={"self_blame": 0.9})
    assert blamed["want_to_look"] == pytest.approx(
        0.6 - 0.3 * 0.8 + 0.2 * (1.0 - 0.9), abs=1e-3)
    assert blamed["want_to_look"] < sad["want_to_look"]
    # mood_engine 真实产出的键是 valence（-1~1 有符号）；没有 valence_signed 时按它算
    real_shape = build_card(snap(), mood={"tendencies": {"curious": 0.5}, "valence": 0.6})
    assert real_shape["want_to_look"] == pytest.approx(0.5 + 0.3 * 0.6 + 0.2, abs=1e-3)
    # 想和解 → vulnerable 高；质问 → confront 高
    posture = build_card(snap(), mood=dict(base, valence_signed=0.0),
                         relational_posture={"want_reconcile": 0.8, "confront": 0.6})
    assert posture["look_posture"]["vulnerable"] == pytest.approx(0.8, abs=1e-3)
    assert posture["look_posture"]["confront"] == pytest.approx(0.6, abs=1e-3)
    # 自责也会抬高 vulnerable（姿态放低、想被原谅）
    soft = build_card(snap(), mood=dict(base, valence_signed=0.0),
                      relational_posture={"self_blame": 0.6})
    assert soft["look_posture"]["vulnerable"] == pytest.approx(0.3, abs=1e-3)


# ---------------- 5. build_card 向后兼容 ----------------

def test_build_card_defaults_without_mood():
    for snapshot in (snap(), {}):
        card = build_card(snapshot)
        assert card["want_to_look"] == 0.5
        assert card["look_posture"] == {"confront": 0.0, "vulnerable": 0.0}
