# -*- coding: utf-8 -*-
"""choice_tick 的四倾向接入守卫。

- 旧 perceptions（只有 valence/arousal）行为完全不变；
- 倾向为中性 0.5 时不改变任何分数；
- 倾向只做细微调制（±0.08），不能盖过实时事件。
"""

import json
import os
import sys

import pytest

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from choice import _normalize_state, _score, choice_tick  # noqa: E402


def perc(**overrides):
    base = {
        "user_active": True,
        "user_busy": False,
        "quiet_hours": False,
        "mood": None,
        "events": [],
    }
    base.update(overrides)
    return base


def ev(event_type, text="", ts=1000.0):
    return {"type": event_type, "text": text, "ts": ts}


def test_old_mood_without_tendencies_is_unchanged():
    state = _normalize_state(None)
    intent = {"action": "music.practice", "strength": 0.6}
    old = _score(intent, (0.5, 0.5), state, None)
    neutral = _score(intent, (0.5, 0.5), state, None,
                     {"talkative": 0.5, "curious": 0.5, "patience": 0.5, "daring": 0.5})
    assert old == neutral


def test_tendency_boost_is_small_and_directional():
    state = _normalize_state(None)
    intent = {"action": "music.practice", "strength": 0.6}
    low = _score(intent, (0.5, 0.5), state, None, {"curious": 0.0})
    mid = _score(intent, (0.5, 0.5), state, None, {"curious": 0.5})
    high = _score(intent, (0.5, 0.5), state, None, {"curious": 1.0})
    assert low < mid < high
    assert high - low == pytest.approx(0.16, abs=1e-6)
    assert abs(high - mid) <= 0.08 + 1e-9


def test_full_tick_accepts_tendencies_without_changing_actions():
    events = [ev("praise")]
    plain = choice_tick({"tier": "mid"}, perc(events=events, mood={"valence": 0.9, "arousal": 0.8}),
                        now=1000.0)
    enriched = choice_tick(
        {"tier": "mid"},
        perc(events=events, mood={
            "valence": 0.9,
            "arousal": 0.8,
            "tendencies": {"talkative": 0.5, "curious": 0.5, "patience": 0.5, "daring": 0.5},
        }),
        now=1000.0,
    )
    assert json.dumps(plain["actions"], sort_keys=True, ensure_ascii=False) == json.dumps(
        enriched["actions"], sort_keys=True, ensure_ascii=False)
    assert plain["state"] == enriched["state"]


def test_garbage_tendencies_are_ignored():
    events = [ev("praise")]
    result = choice_tick(
        {"tier": "mid"},
        perc(events=events, mood={"valence": 0.2, "arousal": 0.4, "tendencies": "nonsense"}),
        now=1000.0,
    )
    assert result["actions"]
