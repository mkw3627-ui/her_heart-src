# -*- coding: utf-8 -*-
"""怀疑记忆化 + 追问阶梯 + 好感度（2026-11-13）单测。"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for p in (_PLUGIN, _ENGINE):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine import choice, doubts, followup_ladder as ladder  # noqa: E402

DAY = 86400.0


def _perc(**kw):
    base = {"user_active": True, "user_busy": False, "quiet_hours": False,
            "mood": (0.0, 0.5), "events": [], "at_computer": True, "gap_seconds": 10.0}
    base.update(kw)
    return base


# ── 怀疑记忆条目 ─────────────────────────────────────────────
def test_same_topic_merges_not_new_item():
    now = 1000.0
    d = doubts.add_trigger([], kind="emotional", topic="前任", degree_step=0.3, now=now)
    d = doubts.add_trigger(d, kind="emotional", topic="前任", degree_step=0.3, now=now + 5)
    assert len(d) == 1
    assert abs(d[0]["degree"] - 0.6) < 1e-6
    assert d[0]["triggers"] == 2


def test_emotional_doubt_lasts_months():
    now = 1000.0
    d = doubts.add_trigger([], kind="emotional", topic="前任", degree_step=1.0, now=now)
    assert doubts.aggregate(doubts.decay_doubts(d, now + 25 * DAY)) > 0.9
    assert doubts.aggregate(doubts.decay_doubts(d, now + 400 * DAY)) == 0.0


def test_other_doubt_forgets_within_week():
    now = 1000.0
    d = doubts.add_trigger([], kind="other", topic="作息", degree_step=1.0, now=now)
    assert doubts.aggregate(doubts.decay_doubts(d, now + 1.5 * DAY)) < 0.6
    assert doubts.decay_doubts(d, now + 8 * DAY) == []


def test_talking_does_not_lower_emotional_doubt():
    now = 1000000.0
    st = choice._normalize_state({"tick": 1, "doubts": [
        {"kind": "emotional", "topic": "前任", "degree": 0.7,
         "first_at": now - 60, "last_trigger_at": now - 60}]})
    out = choice.choice_tick(st, _perc(events=[{"type": "user_message", "text": "今天天气不错",
                                                "origin": "user_text", "ts": now}]), now=now)
    assert out["state"]["suspicion"] > 0.65, "感情类说话不降"


def test_legacy_scalar_migrates_to_seed_doubt():
    st = choice._normalize_state({"suspicion": 0.55})
    assert len(st["doubts"]) == 1
    assert abs(st["doubts"][0]["degree"] - 0.55) < 1e-6


def test_evidence_frequency_grows_with_degree():
    low = [{"kind": "other", "topic": "x", "degree": 0.1, "first_at": 1, "last_trigger_at": 1}]
    high = [{"kind": "other", "topic": "x", "degree": 0.9, "first_at": 1, "last_trigger_at": 1}]
    assert doubts.evidence_frequency_factor(high) > doubts.evidence_frequency_factor(low)


# ── 追问阶梯 ─────────────────────────────────────────────────
def test_ladder_intervals():
    assert [ladder.ladder_interval_minutes(i) for i in range(5)] == [10.0, 20.0, 30.0, 40.0, 40.0]


def test_stage_follows_arc_tension_not_count():
    """H11：情绪阶段不再由追问次数查表，改由冲突弧线的张力给出。"""
    from engine.heart import arc

    assert arc.stage_name({"tension": 0.0}) == ladder.STAGE_PATIENCE
    assert arc.stage_name({"tension": 0.2}) == ladder.STAGE_IMPATIENT
    assert arc.stage_name({"tension": 0.4}) == ladder.STAGE_ANGRY
    assert arc.stage_name({"tension": 0.6}) == ladder.STAGE_WRONGED
    assert arc.stage_name({"tension": 0.8}) == ladder.STAGE_SILENT
    # 同样是问到第 6 次，只要弧线是平的，阶段就还是 patience：
    # 阶段看的是这段冲突有多紧，不是问了几遍。
    assert arc.stage_name({"tension": 0.0}) == ladder.STAGE_PATIENCE


def test_scene_branches():
    assert ladder.scene_branch(ladder.SCENE_IMPORTANT_WORK)["action"] == "skip"
    assert ladder.scene_branch(ladder.SCENE_AMUSEMENT)["speak"] is True
    assert ladder.scene_branch(ladder.SCENE_WORK_VIDEO)["speak"] is False
    assert ladder.scene_branch(ladder.SCENE_ON_PHONE)["action"] == "ask_once"
    assert ladder.scene_branch(ladder.SCENE_IDLE)["action"] == "defer"
    # 判不出来 → fail-safe 不打扰
    assert ladder.scene_branch("garbage")["action"] == "skip"


def test_affection_levels():
    assert ladder.affection_level(0.9) == "normal"
    assert ladder.affection_level(0.2) == "cold"
    assert ladder.affection_level(0.05) == "silent"


# ── 好感度掉落 ───────────────────────────────────────────────
def test_affection_drops_on_amusement_after_3_followups():
    now = 2000000.0
    st = choice._normalize_state({"tick": 1, "affection": 0.75, "pending_asks": {
        "music.practice": {"asked_at": now, "count": 4, "follow_up_count": 3,
                           "next_at": now + 60}}})
    out = choice.choice_tick(st, _perc(events=[], at_computer=True,
                                       screen_scene=ladder.SCENE_AMUSEMENT), now=now + 400)
    assert out["state"]["affection"] < 0.75


def test_affection_not_dropped_for_important_work():
    now = 3000000.0
    st = choice._normalize_state({"tick": 1, "affection": 0.75, "pending_asks": {
        "music.practice": {"asked_at": now, "count": 4, "follow_up_count": 3,
                           "next_at": now + 60}}})
    out = choice.choice_tick(st, _perc(events=[], at_computer=True,
                                       screen_scene=ladder.SCENE_IMPORTANT_WORK), now=now + 4000)
    assert out["state"]["affection"] >= 0.75, "重要工作不扣好感"


def test_affection_drops_on_phone():
    now = 4000000.0
    st = choice._normalize_state({"tick": 1, "affection": 0.75, "pending_asks": {
        "music.practice": {"asked_at": now, "count": 2, "follow_up_count": 1,
                           "next_at": now + 60}}})
    out = choice.choice_tick(st, _perc(events=[], at_computer=True,
                                       screen_scene=ladder.SCENE_ON_PHONE), now=now + 1300)
    assert out["state"]["affection"] < 0.75


# ── 不理你（H11：改由冲突弧线判定）────────────────────────────────────
def _high_arc_state(now, synthetic=False):
    """张力高 + 主导 anger 片段停在 holding（本拍不再转移）。"""
    return choice._normalize_state({
        "tick": 1,
        "affection": 0.05,
        "heart": {
            "arc": {"tension": 0.9, "momentum": 0.5, "pride": 0.6,
                    "need": 0.5, "opened_at": now - 600},
            "episodes": [{
                "id": "ep_anger", "emotion": "anger", "cause": "他骗我",
                "target": "owner", "kind": "emotional",
                "intensity": 0.8, "peak": 0.8, "phase": "holding",
                "born_at": now - 600, "last_fed_at": now - 600,
                "phase_since": now, "half_life_s": 86400.0,
                "synthetic": bool(synthetic),
            }],
            "last_step_at": now - 60,
        },
    })


def test_enters_silent_when_arc_high_and_silence_behavior(monkeypatch):
    now = 5000000.0
    from engine.heart import repertoire, step as step_mod

    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: dict(
                            repertoire.BEHAVIORS["anger.cold_treatment"]))
    st = _high_arc_state(now)
    out = choice.choice_tick(st, _perc(events=[]), now=now)
    assert out["state"]["silent_until_hit"] is True
    inner = out["heart_frame"]["inner"]
    assert any("冲突弧线" in line and "先不理他" in line for line in inner)


def test_synthetic_episode_does_not_enter_silent(monkeypatch):
    """H11fix：测试来源的情绪再强也不推进「不理你」（H09fix 来源红线）。"""
    now = 5200000.0
    from engine.heart import episodes as episodes_mod, repertoire, step as step_mod

    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: dict(
                            repertoire.BEHAVIORS["anger.cold_treatment"]))
    st = _high_arc_state(now, synthetic=True)
    out = choice.choice_tick(st, _perc(events=[]), now=now)
    assert out["state"]["silent_until_hit"] is False
    inner = out["heart_frame"]["inner"]
    assert any("测试来源的沉默，不进入不理你" in line
               and episodes_mod.SYNTHETIC_MARK in line for line in inner)
    assert not any("先不理他" in line for line in inner)


def test_high_arc_without_silence_behavior_does_not_enter(monkeypatch):
    """同一条高张力弧线：这一拍她还想说话（speak 家族）→ 不进入不理你。"""
    now = 5100000.0
    from engine.heart import repertoire, step as step_mod

    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: dict(
                            repertoire.BEHAVIORS["anger.question"]))
    st = _high_arc_state(now)
    out = choice.choice_tick(st, _perc(events=[]), now=now)
    assert out["state"]["silent_until_hit"] is False


def test_anger_point_hit_revives_from_silent():
    now = 6000000.0
    st = choice._normalize_state({"tick": 1, "affection": 0.05, "silent_until_hit": True,
                                  "pending_asks": {"music.practice": {
                                      "asked_at": now, "count": 6, "follow_up_count": 5,
                                      "next_at": now + 60, "topic": "为什么一直不理我"}}})
    out = choice.choice_tick(st, _perc(events=[{"type": "user_message", "text": "对不起，我错了",
                                                "origin": "user_text", "ts": now}]), now=now)
    assert out["state"]["silent_until_hit"] is False
    assert out["state"]["affection"] > 0.05


def test_silent_suppresses_speech_but_keeps_reminder():
    from engine.outlet import build_pushes
    actions = [{"type": "do", "action": "speak.greet", "reason": "想打招呼"},
               {"type": "do", "action": "speak.reminder", "reason": "提醒到点"}]
    plans = build_pushes(actions, silent=True)
    names = [p.get("action") for p in plans]
    assert "speak.greet" not in names
    assert "speak.reminder" in names
