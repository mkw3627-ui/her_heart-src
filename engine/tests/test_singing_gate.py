# -*- coding: utf-8 -*-
"""唱歌加锁 + 反复唱歌修复 · 验证单测（对应 SINGING_FIX_SPEC.md §4.1 七用例）。

覆盖变更 A（mood_bright 边沿触发）与变更 B（music.practice 恢复先问）。
全部用固定 now 值，不依赖真实时间；不注入宿主事件、不出声、不放歌、不唱歌。
"""

import os
import sys

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from choice import _gate, choice_tick  # noqa: E402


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


def actions_of(result):
    return [action["action"] for action in result["actions"]]


def types_of(result):
    return [action["type"] for action in result["actions"]]


def practice_actions(result):
    return [a for a in result["actions"] if a["action"] == "music.practice"]


# ── 1) 边沿触发：0.40→0.70 只生成一次 music.practice；0.70→0.70 不重复 ──
def test_edge_trigger_generates_only_once_per_bright_episode():
    first = choice_tick({"tier": "mid"}, perc(mood={"valence": 0.40, "arousal": 0.60}), now=1000.0)
    assert practice_actions(first) == []
    assert first["state"]["mood_bright"] is False

    second = choice_tick(first["state"], perc(mood={"valence": 0.70, "arousal": 0.60}), now=1001.0)
    assert len(practice_actions(second)) == 1            # 从低跨高：想唱一次
    assert practice_actions(second)[0]["type"] == "ask"  # 而且先问，不直接唱
    assert second["state"]["mood_bright"] is True

    third = choice_tick(second["state"], perc(mood={"valence": 0.70, "arousal": 0.60}), now=1002.0)
    assert practice_actions(third) == []                 # 一直亮着：不再重复想唱


# ── 2) 边沿复位：0.70→0.40→0.70 又生成一次 ──
def test_edge_trigger_resets_after_dimming():
    first = choice_tick({"tier": "mid"}, perc(mood={"valence": 0.70, "arousal": 0.60}), now=1000.0)
    assert len(practice_actions(first)) == 1
    assert first["state"]["mood_bright"] is True

    dim = choice_tick(first["state"], perc(mood={"valence": 0.40, "arousal": 0.60}), now=1100.0)
    assert practice_actions(dim) == []
    assert dim["state"]["mood_bright"] is False         # 掉下去：边沿状态复位

    # 时间落在退避(60s)已过、问句过期(600s)未到的窗口内，重问不被打断。
    bright_again = choice_tick(dim["state"], perc(mood={"valence": 0.70, "arousal": 0.60}), now=1200.0)
    assert len(practice_actions(bright_again)) == 1      # 再次从低跨高：又想唱一次
    assert bright_again["state"]["mood_bright"] is True


# ── 3) 唱歌加锁：music.practice 的 _gate 返回 ask（不再 do），任何档位都是 ──
def test_music_practice_gate_returns_ask():
    for tier in ("low", "mid", "high"):
        kind, _reason = _gate("music.practice", tier, [], 0, approved=False)
        assert kind == "ask"


# ── 4) 放歌不变：music.play 仍默认 do（低档仍只记 log）──
def test_music_play_gate_unchanged():
    assert _gate("music.play", "mid", [], 0, approved=False)[0] == "do"
    assert _gate("music.play", "high", [], 0, approved=False)[0] == "do"
    assert _gate("music.play", "low", [], 0, approved=False)[0] == "log"


# ── 5) approved 解锁：approved["music.practice"]（origin=user_text）→ do ──
def test_music_practice_approved_by_user_text_unlocks_do():
    out = choice_tick(
        {"tier": "mid",
         "approved": {"music.practice": {"ts": 1500.0, "origin": "user_text", "evidence": "好"}}},
        perc(mood={"valence": 0.70, "arousal": 0.60}),
        now=2000.0,
    )
    assert practice_actions(out) and practice_actions(out)[0]["type"] == "do"


# ── 6) 合成同意不解锁：approved origin 非 user_text → 仍 ask ──
def test_music_practice_synthetic_approval_still_asks():
    out = choice_tick(
        {"tier": "mid",
         "approved": {"music.practice": {"ts": 1500.0, "origin": "synthetic", "evidence": "好"}}},
        perc(mood={"valence": 0.70, "arousal": 0.60}),
        now=2000.0,
    )
    assert practice_actions(out) and practice_actions(out)[0]["type"] == "ask"


# ── 7) 问满 2 次终态：asks_closed 后不再 ask ──
def test_music_practice_closed_terminal_no_more_ask():
    out = choice_tick(
        {"tier": "mid",
         "asks_closed": {"music.practice": {"at": 1000.0, "count": 2, "reason": "max_asks"}}},
        perc(mood={"valence": 0.70, "arousal": 0.60}),
        now=2000.0,
    )
    assert practice_actions(out) == []
