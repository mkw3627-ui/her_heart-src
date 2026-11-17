# -*- coding: utf-8 -*-
"""quiet_tick 只压回应型动作，不误伤素材驱动的评价 / 探问（P0 回归）。

2026-11-11 闸门体检（GATE_REVIEW_claudecode）问题 1：
`choice.py` 执行门原来是 ``if quiet_tick and not _is_info(action): continue``，
主人安静放视频 / 听歌、一句话没说时 ``quiet_tick=True``，连
``speak.comment.video`` / ``speak.comment.music`` 这类**素材驱动**的发言也
被静默跳过 —— 而这正是「主人不说话时她自己决定要不要评价」的核心场景。

修法：执行门改用 ``_is_material_speak(action)``，动作集合直接来自
``situation.ACTION_BY_KIND``（与 outlet 的 ``SPEAK_ACTIONS`` 去掉
``speak.greet`` 一致），只放行评价 / 探问，回应型（打招呼 / 放歌）照旧压住。
全部用固定 now，不依赖真实时间。
"""

import os
import sys

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

import choice  # noqa: E402
import outlet  # noqa: E402
from choice import choice_tick  # noqa: E402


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


def ev(event_type, text="", ts=1000.0):
    return {"type": event_type, "text": text, "ts": ts}


def signal_only():
    """只有活跃信号：主人这一拍一个字都没说 → quiet_tick=True。"""
    return [ev("user_return")]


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
                "hotspots": [{"at": 0.0, "count": 301}],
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
            "context": {"bpm": 125.0, "key": "C# 小调（推测）",
                        "lyrics": ["看看星光，看月亮"]},
        },
    }}


def screen_only_snapshot():
    return {"parts": {
        "presence": {"ok": True, "state": "absent", "fresh": True},
        "screen": {"ok": True, "fresh": True, "windows": [
            {"app": "Bilibili", "title": "哔哩哔哩 - 首页"},
        ]},
    }}


def actions_of(result):
    return [item["action"] for item in result["actions"]]


# ── ① quiet_tick + 素材驱动发言 → 放行 ──

def test_quiet_tick_allows_video_comment():
    """主人安静看视频：她仍能主动评价（原来被 quiet_tick 静默跳过）。"""
    out = choice_tick(
        {"tier": "mid"},
        perc(events=signal_only(), situation=video_snapshot()),
        now=1000.0,
    )
    assert "speak.comment.video" in actions_of(out)
    assert out["actions"][0]["type"] == "do"


def test_quiet_tick_allows_music_comment():
    out = choice_tick(
        {"tier": "mid"},
        perc(events=signal_only(), situation=audio_snapshot()),
        now=1000.0,
    )
    assert "speak.comment.music" in actions_of(out)


def test_quiet_tick_allows_context_ask():
    out = choice_tick(
        {"tier": "mid"},
        perc(events=signal_only(), situation=screen_only_snapshot()),
        now=1000.0,
    )
    assert "speak.ask.context" in actions_of(out)


# ── ② quiet_tick + 回应型动作 → 仍被拦 ──

def test_quiet_tick_still_blocks_greet():
    # 记忆先验把 speak.greet 推过承诺阈值（0.38 + 0.30 = 0.68）。
    out = choice_tick(
        {"tier": "mid"},
        perc(events=signal_only(), memory={"priors": {"speak.greet": 0.5}}),
        now=1000.0,
    )
    assert "speak.greet" not in actions_of(out)
    assert out["actions"] == []
    # 审计口径不变：安静拍仍记 signal_only_no_action。
    assert (out["state"].get("last_hold") or {}).get("reason_code") \
        == "event.user_return|signal_only_no_action"


def test_quiet_tick_still_blocks_music_play():
    out = choice_tick(
        {"tier": "mid"},
        perc(events=signal_only(), memory={"priors": {"music.play": 0.5}}),
        now=1000.0,
    )
    assert "music.play" not in actions_of(out)
    assert out["actions"] == []


def test_quiet_tick_skips_responsive_but_keeps_material_speech():
    """同一拍既有打招呼/放歌的念头、又有视频深素材：只放行评价。"""
    out = choice_tick(
        {"tier": "mid"},
        perc(
            events=signal_only(),
            situation=video_snapshot(),
            memory={"priors": {"speak.greet": 0.5, "music.play": 0.5}},
        ),
        now=1000.0,
    )
    assert actions_of(out) == ["speak.comment.video"]


# ── ③ quiet_tick=False 路径无回归 ──

def test_loud_tick_video_comment_unchanged():
    out = choice_tick(
        {"tier": "mid"},
        perc(events=[ev("user_greet", "在吗")], situation=video_snapshot()),
        now=1000.0,
    )
    assert "speak.comment.video" in actions_of(out)
    # 主人开口的这一拍不是 quiet_tick，不记 signal_only 静默。
    assert (out["state"].get("last_hold") or {}) == {}


# ── 分类口径：与 outlet.SPEAK_ACTIONS 对齐，别在闸门里抄一份字符串表 ──

def test_material_speak_actions_align_with_outlet():
    # speak.derive 是「顺着主人上一句衍生」，靠对话触发，不是感知素材；和 greet 一样排除。
    # speak.reminder 是「到点提醒」，靠时间触发，也不是感知素材（2026-11-12 断链 P4-15 新增）。
    # speak.heart 是心层按情绪片段挑的「心里的话」（H07），触发源是 heart 片段而不是
    # situation 素材，同样不算素材型发言。
    assert choice.SITUATION_SPEAK_ACTIONS == outlet.SPEAK_ACTIONS - {
        "speak.greet", "speak.derive", "speak.reminder", "speak.heart"}


def test_material_speak_classifier_excludes_responsive_actions():
    assert choice._is_material_speak("speak.comment.video") is True
    assert choice._is_material_speak("speak.comment.music") is True
    assert choice._is_material_speak("speak.ask.context") is True
    assert choice._is_material_speak("speak.greet") is False
    assert choice._is_material_speak("music.play") is False
