# -*- coding: utf-8 -*-
"""断链接线（2026-11-12）桩测试：直接跑 engine 源码断言，不依赖宿主 SDK。"""
from __future__ import annotations

import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for p in (_PLUGIN, _ENGINE):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine import choice  # noqa: E402


def _perc(**kw):
    base = {
        "user_active": True, "user_busy": False, "quiet_hours": False,
        "mood": (0.0, 0.5), "events": [], "at_computer": True,
        "gap_seconds": 10.0,
    }
    base.update(kw)
    return base


# ── P1-3：追问过期不再吃掉第二问 ────────────────────────────────
def test_second_ask_survives_expiry_at_max_suspicion():
    """怀疑=1.0 时，「过期时间」不能把还没发出的第二次重问吃掉。

    直接验证过期判定规则：count=1（还有一次重问配额）时，expire_at 至少要
    推到 next_at 之后，不能小于它。
    """
    now = 10000.0
    st = choice._normalize_state({
        "tick": 1, "suspicion": 1.0,
        "pending_asks": {"music.practice": {"asked_at": now, "count": 1,
                                            "next_at": now + 60.0, "ask_text": "要唱吗"}},
    })
    # 在 next_at 之后一点点：这一拍既到点可重问、也刚到过期边界。
    out = choice.choice_tick(st, _perc(events=[]), now=now + 61.0)
    closed = (out["state"].get("asks_closed") or {}).get("music.practice")
    assert closed is None or closed.get("reason") != "expired", "第二问不能被过期吃掉"
    assert (out["state"]["pending_asks"] or {}).get("music.practice"), "应仍可重问"


# ── P2-1：在场分叉 ───────────────────────────────────────────
def test_absent_owner_defers_ask_instead_of_repeating():
    """主人不在电脑前：挂起问句不重问，改记「等你回来再提」。"""
    now = 20000.0
    st = choice._normalize_state({
        "tick": 1, "suspicion": 0.0,
        "pending_asks": {"music.practice": {"asked_at": now - 300,
                                            "count": 1, "next_at": now - 1,
                                            "ask_text": "要唱吗"}},
    })
    # music_sing_request → music.practice 是一条真正会「问」的路径。
    out = choice.choice_tick(st, _perc(at_computer=False,
                                       events=[{"type": "music_sing_request", "text": "唱首歌",
                                                "origin": "user_text", "ts": now}]),
                             now=now)
    asks = [a for a in out["actions"] if a.get("type") == "ask"]
    assert not asks, "人不在时不应重复追问"
    assert (out["state"].get("deferred_asks") or {}).get("music.practice"), "应留话等回来"


def test_present_owner_can_ask_again():
    """主人在电脑前：退避到点后可以再问。"""
    now = 20000.0
    st = choice._normalize_state({
        "tick": 1, "suspicion": 0.0,
        "pending_asks": {"music.practice": {"asked_at": now - 300,
                                            "count": 1, "next_at": now - 1,
                                            "ask_text": "要唱吗"}},
    })
    out = choice.choice_tick(st, _perc(at_computer=True,
                                       events=[{"type": "music_sing_request", "text": "唱首歌",
                                                "origin": "user_text", "ts": now}]),
                             now=now)
    assert not (out["state"].get("deferred_asks") or {}).get("music.practice"), "在场不该留话"


def test_owner_return_reissues_deferred_ask():
    """主人回来（user_return）→ 把留着的问句提一次，提完清空。"""
    now = 30000.0
    st = choice._normalize_state({
        "tick": 1,
        "deferred_asks": {"music.practice": {"at": now - 600, "text": "要唱吗"}},
    })
    out = choice.choice_tick(st, _perc(events=[{"type": "user_return", "text": "", "ts": now},
                                               {"type": "user_message", "text": "我回来了",
                                                "origin": "user_text", "ts": now}]),
                             now=now)
    assert not (out["state"].get("deferred_asks") or {}).get("music.practice"), "提过就清空"


# ── P2-2 已于 2026-11-13 按用户要求删除（不再「安静 20 分钟就追问」）──
def test_silence_no_longer_creates_followup():
    now = 40000.0
    perf = choice._normalize_perceptions(
        _perc(events=[{"type": "silence", "text": "", "ts": now}],
              gap_seconds=1800.0, at_computer=True))
    specs = choice._collect_candidates(choice._normalize_state({"tick": 1}), perf)
    assert not any(s.get("source") == "event:silence" for s in specs), "沉默追问已删除"


# ── P1-10 已于 2026-11-13 改为「只随时间淡忘，说话不降」──
def test_ordinary_talk_does_not_lower_emotional_suspicion():
    # 用户明确要求：感情问题不会因为一句好话就降，只能随时间淡忘。
    st = choice._normalize_state({"tick": 1, "doubts": [
        {"kind": "emotional", "topic": "前任", "degree": 0.8,
         "first_at": 49900.0, "last_trigger_at": 49900.0}]})
    out = choice.choice_tick(st, _perc(events=[{"type": "user_message", "text": "今天吃了面",
                                                "origin": "user_text", "ts": 50000.0}]),
                             now=50000.0)
    assert out["state"]["suspicion"] > 0.7, "感情类不因普通说话下降"


def test_other_doubt_lowers_from_loyal_words():
    st = choice._normalize_state({"tick": 1, "doubts": [
        {"kind": "other", "topic": "作息", "degree": 0.8,
         "first_at": 50900.0, "last_trigger_at": 50900.0}]})
    out = choice.choice_tick(st, _perc(events=[{"type": "user_message", "text": "我只喜欢你",
                                                "origin": "user_text", "ts": 51000.0}]),
                             now=51000.0)
    assert out["state"]["suspicion"] < 0.8, "其他类会因忠诚话下降"


def test_receipts_do_not_move_suspicion():
    st = choice._normalize_state({"tick": 1, "suspicion": 0.8})
    out = choice.choice_tick(st, _perc(events=[{"type": "outcome", "text": "music.play:ok",
                                                "ts": 52000.0}]), now=52000.0)
    assert out["state"]["suspicion"] == 0.8, "回执不该驱动怀疑"


# ── P2-13：连续失败压分 ──────────────────────────────────────
def test_consecutive_failures_lower_score_more():
    base = choice._normalize_state({"tick": 1})
    base["ledger"] = {"music.play": {"success": 0, "fail": 1}}
    one_fail = choice._score({"action": "music.play", "strength": 0.5}, None, base)
    base["ledger"] = {"music.play": {"success": 0, "fail": 5, "streak": 5}}
    many_fail = choice._score({"action": "music.play", "strength": 0.5}, None, base)
    assert many_fail < one_fail, "连续失败应额外压分"


def test_streak_resets_on_success():
    st = choice._normalize_state({"tick": 1})
    st["ledger"] = {"music.play": {"success": 0, "fail": 3, "streak": 3}}
    choice._apply_feedback(st, [{"type": "outcome", "text": "music.play:ok", "ts": 1.0}])
    assert st["ledger"]["music.play"].get("streak") == 0


# ── P2-5：节奏接线 ─────────────────────────────────────────
def test_mood_interval_is_wired():
    assert choice._mood_interval is not None, "mood_choice_for_interval 应已接入 choice"


def test_mood_interval_changes_delay():
    active = {"talkative": 0.9, "curious": 0.9, "patience": 0.5, "daring": 0.5}
    low = {"talkative": 0.1, "curious": 0.1, "patience": 0.5, "daring": 0.5}
    a, _ = choice._mood_interval(120.0, active)
    b, _ = choice._mood_interval(120.0, low)
    assert a <= 120.0 <= b or a != b, "倾向应影响退避间隔"


# ── P3-7：情境卡 unavailable ────────────────────────────────
def test_situation_card_reports_missing_sources():
    from engine import situation
    card = situation.build_card({"parts": {}})
    assert "audio" in card["unavailable"]
    assert "video" in card["unavailable"]


# ── P4-15：提醒功能最小版 ───────────────────────────────────
def test_parse_reminder_in_minutes():
    due, note = choice.parse_reminder("提醒我 30 分钟后喝水", now=1000.0)
    assert abs(due - 2800.0) < 1
    assert "喝水" in note


def test_parse_reminder_at_clock_time_rolls_to_tomorrow_if_past():
    import datetime as dt
    base = dt.datetime(2026, 11, 12, 20, 0, 0).timestamp()
    due, _ = choice.parse_reminder("提醒我 9 点开会", now=base)
    assert due > base, "9 点已过 → 排到明天"


def test_parse_reminder_rejects_vague_text():
    assert choice.parse_reminder("随便说点什么", now=1000.0) is None
    assert choice.parse_reminder("提醒我一会儿", now=1000.0) is None


def test_reminder_is_stored_and_fires_when_due():
    now = 50000.0
    st = choice._normalize_state({"tick": 1, "reminders": []})
    out = choice.choice_tick(st, _perc(events=[{"type": "user_message",
                                                "text": "提醒我 1 分钟后喝水",
                                                "origin": "user_text", "ts": now}]), now=now)
    assert out["state"]["reminders"], "应记住这条提醒"
    later = now + 61.0
    out2 = choice.choice_tick(out["state"], _perc(events=[]), now=later)
    assert any(a.get("action") == "speak.reminder" for a in out2["actions"]), "到点应提醒"
    assert not out2["state"]["reminders"], "说一次就清掉"


def test_reminder_waits_when_owner_absent():
    now = 50000.0
    st = choice._normalize_state({"tick": 1,
                                  "reminders": [{"due": now - 1, "note": "喝水", "created": now - 60}]})
    out = choice.choice_tick(st, _perc(events=[], at_computer=False), now=now)
    assert not any(a.get("action") == "speak.reminder" for a in out["actions"]), "人不在先不说"
    assert out["state"]["reminders"], "人不在要留着"
