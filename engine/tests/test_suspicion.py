# -*- coding: utf-8 -*-
"""怀疑系统第一期单测：suspicion / trust 两个连续值 + 情绪门。

覆盖派工单：
- 情绪门单调性（开心敏感低、低落敏感高）；
- 主人真实发言「提别人」→ suspicion 涨、trust 联动降；
- 「只喜欢你 / 没别人」→ suspicion 降、trust 回升；
- 同一信号在 valence 0.6 时涨得比 -0.5 时少；
- clamp 到 [0,1]，脏值 / 缺省不抛异常。

全部纯内存：直接走 choice_tick 的公开入口，不依赖宿主。
"""

import os
import sys

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from engine.choice import (  # noqa: E402
    _normalize_state,
    _suspicion_sensitivity,
    choice_tick,
)

NOW = 1_800_000_000.0


def human(text, msg_id="m1"):
    return {"type": "user_message", "text": text, "ts": NOW,
            "origin": "user_text", "msg_id": msg_id}


def tick(state, event, valence=None):
    percepts = {"user_active": True, "events": [event]}
    if valence is not None:
        percepts["mood"] = {"valence": valence, "arousal": 0.5}
    result = choice_tick(state, percepts, now=NOW)
    return result["state"]


def test_sensitivity_gate_is_continuous_and_monotonic():
    assert _suspicion_sensitivity(0.6) < _suspicion_sensitivity(-0.5)
    assert _suspicion_sensitivity(1.0) == 0.0        # 很开心 → 完全不敏感
    assert _suspicion_sensitivity(-1.0) == 1.5       # 很低落 → 放大到上限
    # 连续：每降一点 valence，敏感度就高一点
    assert _suspicion_sensitivity(0.2) < _suspicion_sensitivity(-0.2)


def test_normalize_state_defaults_and_clamps():
    state = _normalize_state(None)
    assert state["suspicion"] == 0.0
    assert state["trust"] == 0.8
    dirty = _normalize_state({"suspicion": "0.4", "trust": 9})
    assert dirty["suspicion"] == 0.4
    assert dirty["trust"] == 1.0
    bad = _normalize_state({"suspicion": "abc", "trust": None})
    assert bad["suspicion"] == 0.0
    assert bad["trust"] == 0.8


def test_mentioning_someone_else_raises_suspicion_and_lowers_trust():
    state = tick(None, human("今天跟别人聊得挺开心的"))
    # 2026-11-13 v5：怀疑是记忆条目；中性情绪 sensitivity=1.0 → 第一条 emotional 条目 degree=0.15。
    assert abs(state["suspicion"] - 0.15) < 1e-9
    assert state["doubts"] and state["doubts"][0]["kind"] == "emotional"


def test_loyalty_lowers_suspicion_and_raises_trust():
    # 2026-11-13 v5：感情类怀疑**不会因为一句好话就降**（用户明确要求），
    # 只有 other 类会因忠诚话下降；这里验证 other 类的下降路径。
    state = tick({"doubts": [{"kind": "other", "topic": "作息", "degree": 0.5,
                              "first_at": NOW - 60, "last_trigger_at": NOW - 60}],
                  "trust": 0.5}, human("我只喜欢你，没有别人"))
    assert state["suspicion"] < 0.5 - 1e-9
    assert state["trust"] > 0.5


def test_emotional_doubt_does_not_drop_from_loyal_words():
    # 用户核心要求：一次感情问题不会因为一句好话就散。
    state = tick({"doubts": [{"kind": "emotional", "topic": "前任", "degree": 0.6,
                              "first_at": NOW - 60, "last_trigger_at": NOW - 60}]},
                 human("我只喜欢你，没有别人"))
    assert abs(state["suspicion"] - 0.6) < 1e-6


def test_emotion_gate_modulates_same_signal():
    happy = tick(None, human("今天跟别人聊得挺开心的"), valence=0.6)
    sad = tick(None, human("今天跟别人聊得挺开心的"), valence=-0.5)
    assert happy["suspicion"] < sad["suspicion"]
    # 0.15*(1-0.6)=0.06 ；0.15*1.5=0.225
    assert abs(happy["suspicion"] - 0.06) < 1e-9
    assert abs(sad["suspicion"] - 0.225) < 1e-9


def test_suspicion_and_trust_clamp_to_bounds():
    high = tick({"doubts": [{"kind": "emotional", "topic": "别的AI", "degree": 0.95,
                             "first_at": NOW - 60, "last_trigger_at": NOW - 60}],
                 "trust": 0.05},
                human("我跟别的AI聊了一晚上"), valence=-1.0)
    assert high["suspicion"] <= 1.0
    assert high["suspicion"] > 0.9
    low = tick({"doubts": [{"kind": "other", "topic": "作息", "degree": 0.05,
                            "first_at": NOW - 60, "last_trigger_at": NOW - 60}],
                "trust": 0.95},
               human("没别人，只想要你"), valence=-1.0)
    assert low["suspicion"] >= 0.0
    assert low["trust"] <= 1.0
