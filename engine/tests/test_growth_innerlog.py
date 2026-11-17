# -*- coding: utf-8 -*-
"""内心日志与成长账本的衔接：growth 摘要必须进 inner_log，缺省为空。"""

import os
import sys

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

import innerlog  # noqa: E402


def build(**overrides):
    kwargs = dict(
        now=1000.0,
        cycle=9,
        trigger="periodic",
        persona="示例角色",
        perceptions={},
        mood={},
        memory={},
        state={"intents": []},
        actions=[{"type": "do", "action": "speak.greet", "message": None, "reason": "打招呼"}],
        delivered=[],
        outlet_detail=[],
        state_before={},
    )
    kwargs.update(overrides)
    return innerlog.make_record(**kwargs)


def test_growth_summary_is_written_into_inner_record():
    growth = {
        "experiences": [{"id": "abc", "action": "speak.greet", "outcome": "deferred"}],
        "decision": "d1",
        "tendencies": [],
        "errors": [],
    }
    assert build(growth=growth)["growth"] == growth


def test_growth_defaults_to_empty_dict():
    assert build()["growth"] == {}
    assert build(growth="not-a-dict")["growth"] == {}
