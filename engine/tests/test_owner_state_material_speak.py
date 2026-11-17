# -*- coding: utf-8 -*-
"""owner.sleeping / owner.working 不再拦死素材驱动的评价 / 探问（P0 遗留）。

2026-11-11 闸门复审（GATE_REVIEW2_claudecode）问题 A / B：
执行门里 sleeping 用 ``not hidden and not info``、working 用 ``_is_speech``，
把 ``speak.comment.*`` / ``speak.ask.*`` 与「打招呼 / 放歌」一起拦死。
主人说完「晚安」后状态只有 ``_wake_hit``（早安 / 醒了 / 在吗）能解除，
深夜真实放视频 / 听歌时她一句评价都说不出；「在上班」同理。

修法：两道门复用上一轮 quiet_tick 已落地的 ``_is_material_speak``：
- sleeping：只拦「非 hidden、非 info、非素材发言」的动作；
- working：``_is_speech`` 家族判断里放行素材发言。
回应型（``speak.greet`` / ``music.play``）仍然被压住，``_wake_hit`` 等
状态解除逻辑一个字节没动。全部用固定 now，不依赖真实时间。
"""

import os
import sys

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from choice import choice_tick  # noqa: E402


def ev(event_type, text="", ts=1000.0):
    return {"type": event_type, "text": text, "ts": ts}


def perc(events=None, situation=None, memory=None, **overrides):
    base = {
        "user_active": True,
        "user_busy": False,
        "quiet_hours": False,
        "mood": None,
        "events": list(events or []),
    }
    if situation is not None:
        base["situation"] = situation
    if memory is not None:
        base["memory"] = memory
    base.update(overrides)
    return base


def video_snapshot():
    return {"parts": {
        "presence": {"ok": True, "state": "absent", "fresh": True},
        "screen": {"ok": True, "fresh": True, "windows": [
            {"app": "Bilibili",
             "title": "【官方 MV】Never Gonna Give You Up - Rick Astley"},
        ]},
        "video": {
            "ok": True, "playing": True, "fresh": True,
            "title": "【官方 MV】Never Gonna Give You Up - Rick Astley",
            "current_context": {
                "hot_comments": ["坏消息：被骗了 好消息：真好听"],
                "meme_hints": ["Never Gonna Give You Up"],
            },
        },
    }}


def audio_snapshot():
    return {"parts": {
        "presence": {"ok": True, "state": "absent", "fresh": True},
        "screen": {"ok": True, "fresh": True, "windows": [
            {"app": "网易云音乐", "title": "网易云音乐"},
        ]},
        "audio": {
            "ok": True, "available": True, "fresh": True,
            "title": "星光下的梦想", "artist": "林怡婕",
            "context": {"bpm": 125.0, "lyrics": ["看看星光"]},
        },
    }}


def screen_only_snapshot():
    return {"parts": {
        "presence": {"ok": True, "state": "absent", "fresh": True},
        "screen": {"ok": True, "fresh": True, "windows": [
            {"app": "Bilibili", "title": "哔哩哔哩 - 首页"},
        ]},
    }}


def quiet_events():
    """非 quiet_tick 的后续拍：idle 带文字但不置位活跃信号。

    这样 ``_signal_only`` 返回 False（quiet_tick=False），sleeping /
    working 状态也不会被 ``_wake_hit`` 解除 —— 单独验证这两道门。
    """
    return [ev("idle", "安静")]


def state_with_owner(text, now=1000.0):
    """先用一句带原话的事件把 owner.state 设成 sleeping / working。"""
    out = choice_tick({"tier": "mid"}, perc(events=[ev("user_message", text)]), now=now)
    state = out["state"]["owner"]["state"]
    assert state in ("sleeping", "working"), state
    return out["state"]


def actions_of(result):
    return [item["action"] for item in result["actions"]]


# ── 问题 A：sleeping + 素材驱动发言 → 放行 ──

def test_sleeping_allows_video_comment():
    state = state_with_owner("晚安~")
    out = choice_tick(
        state, perc(events=quiet_events(), situation=video_snapshot()), now=1100.0)
    assert "speak.comment.video" in actions_of(out)
    assert out["state"]["owner"]["state"] == "sleeping"  # 状态没被测试改写


def test_sleeping_allows_music_comment():
    state = state_with_owner("晚安~")
    out = choice_tick(
        state, perc(events=quiet_events(), situation=audio_snapshot()), now=1100.0)
    assert "speak.comment.music" in actions_of(out)


def test_sleeping_allows_context_ask():
    state = state_with_owner("晚安~")
    out = choice_tick(
        state, perc(events=quiet_events(), situation=screen_only_snapshot()), now=1100.0)
    assert "speak.ask.context" in actions_of(out)


# ── 问题 A：sleeping + 回应型动作 → 仍拦 ──

def test_sleeping_still_blocks_greet():
    state = state_with_owner("晚安~")
    out = choice_tick(
        state,
        perc(events=quiet_events(), memory={"priors": {"speak.greet": 0.5}}),
        now=1100.0,
    )
    assert "speak.greet" not in actions_of(out)
    assert (out["state"].get("last_hold") or {}).get("reason_code") \
        == "owner.sleeping|silent"


def test_sleeping_still_blocks_music_play():
    state = state_with_owner("晚安~")
    out = choice_tick(
        state,
        perc(events=quiet_events(), memory={"priors": {"music.play": 0.5}}),
        now=1100.0,
    )
    assert "music.play" not in actions_of(out)


def test_sleeping_keeps_material_speech_but_not_greet_same_tick():
    state = state_with_owner("晚安~")
    out = choice_tick(
        state,
        perc(
            events=quiet_events(),
            situation=video_snapshot(),
            memory={"priors": {"speak.greet": 0.5}},
        ),
        now=1100.0,
    )
    assert "speak.comment.video" in actions_of(out)
    assert "speak.greet" not in actions_of(out)


# ── 问题 B：working + 素材驱动发言 → 放行 ──

def test_working_allows_video_comment():
    state = state_with_owner("在上班")
    out = choice_tick(
        state, perc(events=quiet_events(), situation=video_snapshot()), now=1100.0)
    assert "speak.comment.video" in actions_of(out)


def test_working_allows_music_comment():
    state = state_with_owner("在上班")
    out = choice_tick(
        state, perc(events=quiet_events(), situation=audio_snapshot()), now=1100.0)
    assert "speak.comment.music" in actions_of(out)


def test_working_allows_context_ask():
    state = state_with_owner("在上班")
    out = choice_tick(
        state, perc(events=quiet_events(), situation=screen_only_snapshot()), now=1100.0)
    assert "speak.ask.context" in actions_of(out)


# ── 问题 B：working + 打招呼 → 仍拦 ──

def test_working_still_blocks_greet():
    state = state_with_owner("在上班")
    out = choice_tick(
        state,
        perc(events=quiet_events(), memory={"priors": {"speak.greet": 0.5}}),
        now=1100.0,
    )
    assert "speak.greet" not in actions_of(out)
    assert (out["state"].get("last_hold") or {}).get("reason_code") \
        == "owner.working|no_small_talk"


def test_working_keeps_material_speech_but_not_greet_same_tick():
    state = state_with_owner("在上班")
    out = choice_tick(
        state,
        perc(
            events=quiet_events(),
            situation=video_snapshot(),
            memory={"priors": {"speak.greet": 0.5}},
        ),
        now=1100.0,
    )
    assert "speak.comment.video" in actions_of(out)
    assert "speak.greet" not in actions_of(out)
