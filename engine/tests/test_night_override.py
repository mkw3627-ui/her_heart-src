# -*- coding: utf-8 -*-
"""夜间担心破例（缺口 B）单测。

覆盖：普通夜间念头仍静默 / 担心过线才放行 / 每夜限一次 / 180 分钟间隔 /
非说话类动作不破例 / 非安静时段行为不变。
"""

import os
import sys
import time

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from choice import (  # noqa: E402
    NIGHT_OVERRIDE_REASON,
    _night_key,
    choice_tick,
)

# 固定本地时间 2026-11-10 02:00（测试不依赖真实时钟）。
NIGHT = time.mktime((2026, 11, 10, 2, 0, 0, 0, 0, -1))


def mood(**overrides):
    base = {
        "mood": "worried",
        "strength": 0.8,
        "attitude_to_owner": "担心你：这么晚了还没睡",
        "valence": 0.4,
        "arousal": 0.6,
        "tone_hint": "轻声、带点担心",
    }
    base.update(overrides)
    return base


def perc(quiet=True, mood_value=None, events=None):
    return {
        "user_active": True,
        "user_busy": False,
        "quiet_hours": quiet,
        "mood": mood() if mood_value is None else mood_value,
        # user_return 是纯活跃信号、不再触发任何动作；夜间的破例要有一条真实的
        # 打招呼事件（speak.greet 候选）才能验证。
        "events": events if events is not None else [
            {"type": "user_greet", "text": "还在吗", "ts": NIGHT},
        ],
    }


def actions_of(result):
    return result["actions"]


def test_night_without_worry_stays_silent():
    result = choice_tick({}, perc(mood_value=mood(mood="happy", strength=0.6,
                                                 attitude_to_owner="")), now=NIGHT)
    assert actions_of(result) == []


def test_night_worry_override_allows_one_low_disturbance_message():
    result = choice_tick({}, perc(), now=NIGHT)
    actions = actions_of(result)
    assert len(actions) == 1
    assert actions[0]["action"] == "speak.greet"
    assert actions[0]["type"] == "do"
    assert NIGHT_OVERRIDE_REASON in actions[0]["reason"]
    state = result["state"]
    assert state["night_worry_night"] == _night_key(NIGHT)
    assert abs(state["night_worry_at"] - NIGHT) < 1.0


def test_night_worry_below_threshold_stays_silent():
    result = choice_tick({}, perc(mood_value=mood(strength=0.6)), now=NIGHT)
    assert actions_of(result) == []


def test_night_worry_not_detected_by_label_only():
    # 只有 "worried" 标签、没有强度，不算过线（不靠标签猜）。
    result = choice_tick({}, perc(mood_value={"mood": "worried"}), now=NIGHT)
    assert actions_of(result) == []


def test_night_worry_limited_to_one_per_night():
    first = choice_tick({}, perc(), now=NIGHT)
    assert len(actions_of(first)) == 1
    # 同一夜再担心，也不再说第二句（即使冷却已过）。
    second = choice_tick(first["state"], perc(), now=NIGHT + 300)
    assert actions_of(second) == []


def test_night_worry_requires_180_min_gap():
    state = {
        "night_worry_at": NIGHT - 60,
        "night_worry_night": "",  # 归属另一夜，避免被「每夜一次」直接拦下
    }
    result = choice_tick(state, perc(), now=NIGHT)
    assert actions_of(result) == []


def test_night_worry_allows_again_after_gap_on_new_night():
    state = {
        "night_worry_at": NIGHT - 181 * 60,
        "night_worry_night": "2026-11-08",
    }
    result = choice_tick(state, perc(), now=NIGHT)
    assert len(actions_of(result)) == 1
    assert NIGHT_OVERRIDE_REASON in actions_of(result)[0]["reason"]


def test_night_worry_does_not_release_non_speech_actions():
    result = choice_tick(
        {},
        perc(events=[{"type": "music_request", "text": "想听你唱一首歌", "ts": NIGHT}]),
        now=NIGHT,
    )
    assert actions_of(result) == []


def test_daytime_behaviour_unchanged_when_not_quiet():
    result = choice_tick({}, perc(quiet=False, mood_value=mood()), now=NIGHT)
    actions = actions_of(result)
    assert all(NIGHT_OVERRIDE_REASON not in a["reason"] for a in actions)
    assert len(actions) == 1
