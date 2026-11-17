# -*- coding: utf-8 -*-
"""打招呼节奏（2026-11-13 真实事故回归）：不能每轮都开口。

事故：11-12 18:00 起连续 310 轮 speak.greet、11-13 10:20-10:25 每分钟一条催促。
根因：SPEECH_REFLECTION_GAP=30s 与 speak 冷却 10s 都小于决策周期 60s，等于没拦。
"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for p in (_PLUGIN, _ENGINE):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine import choice  # noqa: E402


def test_speech_gap_exceeds_one_cycle():
    """开口间隔必须大于一轮决策周期，否则等于没拦。"""
    assert choice.SPEECH_REFLECTION_GAP > choice.CYCLE_SECONDS_REF


def test_speak_family_cooldown_exceeds_one_cycle():
    assert choice._cooldown("speak.greet") > choice.CYCLE_SECONDS_REF


def test_greet_does_not_fire_every_tick():
    """连续 5 轮都收到同一个打招呼事件，实际开口应远少于 5 次。"""
    now = 1_000_000.0
    st = choice._normalize_state({"tick": 1})
    said = 0
    for i in range(5):
        out = choice.choice_tick(
            st,
            {"user_active": True,
             "events": [{"type": "user_greet", "text": "你好",
                         "origin": "user_text", "ts": now}],
             "mood": (0.0, 0.5), "at_computer": True},
            now=now + i * 60)
        st = out.get("state") or st
        if any(a.get("action") == "speak.greet" for a in out.get("actions") or []):
            said += 1
    assert said <= 2, "连续 5 轮开口 %d 次，等于没拦住连环催促" % said


def test_other_family_cooldowns_exceed_one_cycle():
    for action in ("music.play", "memory.organize", "mood.reflect", "goal.plan"):
        assert choice._cooldown(action) > choice.CYCLE_SECONDS_REF, action
