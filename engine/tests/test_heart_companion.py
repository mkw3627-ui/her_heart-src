# -*- coding: utf-8 -*-
"""H13 永远的陪伴联动单测：约束 / 工具建议 / arc 回暖 / 出口提示行。

覆盖 PLAN 5 H13：

1. ``CONSTRAINTS``：sea_fog / ebb_tide → suppress_initiative；shallow_reef →
   形态上限 mono/short；storm_surge → 允许 outpour；seek_harbor → 偏求安抚；
2. ``HINTS``：flare→storm_surge、冷处理→ebb_tide、holding→shallow_reef、
   hurt→seek_harbor、softening→ripple、结束→rising_tide、joy→暖色工具；
3. ``step [S9]`` 把建议写进 ``frame["companion_hint"]`` 与候选 heart；
   ``outlet.intent_note`` 渲染成【可选的心情工具】一行；
4. ebb_tide 时 ``suppress_initiative`` 立起来，说话类动作不执行；
5. shallow_reef 把长形态降到 short，并作废已排的后续拍；
6. 陪伴 valence 连续两拍上升 + 弧线还开着 → 动量下降（只动 momentum）；
7. 信号接线：payload 的 companion_action / valence 历史进 signals；
8. ``_companion_valence_history`` 只留三个样本、同一拍不重复记。

全部只在内存里跑纯函数 / ``heart_step`` / ``choice_tick``，不连宿主、不放歌。
"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for _p in (_PLUGIN, _ENGINE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine import choice, outlet  # noqa: E402
from engine.heart import companion  # noqa: E402
from engine.heart import schema  # noqa: E402
from engine.heart import signals as signals_mod  # noqa: E402
from engine.heart import step as step_mod  # noqa: E402

T0 = 1800000000.0


def _ep(emotion="anger", phase="flare", intensity=0.8, **overrides):
    item = {
        "id": "ep1", "emotion": emotion, "cause": "他答应的事没做到",
        "target": "owner", "kind": "emotional", "intensity": intensity,
        "peak": intensity, "phase": phase, "born_at": T0 - 600.0,
        "last_fed_at": T0 - 600.0, "phase_since": T0 - 600.0,
        "half_life_s": 86400.0, "synthetic": False,
    }
    item.update(overrides)
    return item


def _heart(*episodes, arc_state=None):
    data = {"episodes": list(episodes), "last_step_at": T0 - 60.0}
    if arc_state is not None:
        data["arc"] = arc_state
    return schema.normalize_heart(data)


# ── 1. 约束表 ────────────────────────────────────────────────────────
def test_constraints_table():
    assert "suppress_initiative" in companion.constraints_for("sea_fog")
    assert "suppress_initiative" in companion.constraints_for("ebb_tide")
    assert "shape_cap" in companion.constraints_for("shallow_reef")
    assert "allow_outpour" in companion.constraints_for("storm_surge")
    assert "prefer_comfort" in companion.constraints_for("seek_harbor")
    assert companion.constraints_for("ripple") == ()
    assert companion.constraints_for("unknown") == ()
    assert companion.SHAPE_CAP == ("mono", "short")


# ── 2. 工具建议表 ────────────────────────────────────────────────────
def test_hints_table():
    assert companion.hint_for("flare", "anger.question") == "storm_surge"
    assert companion.hint_for("holding", "anger.cold_treatment") == "ebb_tide"
    assert companion.hint_for("ruminating", "anger.cold_treatment") == "ebb_tide"
    assert companion.hint_for("holding", "anger.quiet_ruminate") == "shallow_reef"
    assert companion.hint_for("softening", "anger.soften") == "ripple"
    assert companion.hint_for("aftertaste", "anger.aftertaste") == "rising_tide"
    assert companion.hint_for("flare", "hurt.short", emotion="hurt") == "seek_harbor"
    assert companion.hint_for("flare", "joy.share", emotion="joy") == "spring_tide"
    assert companion.hint_for("holding", "joy.plan", emotion="joy") == "warm_current"
    assert companion.hint_for("", "") == ""


# ── 3. [S9] 建议进 frame / 候选，出口渲染 ─────────────────────────────
def test_step_sets_companion_hint_and_attaches_to_specs():
    # phase_since=now：本拍不自然转移，主导片段稳稳停在 flare。
    heart = _heart(_ep(emotion="anger", phase="flare", intensity=0.9,
                       phase_since=T0))
    new, frame = step_mod.heart_step(
        heart, {"config": {}, "user_active": True, "at_computer": True,
                "companion_action": "shallow_reef"}, now=T0)
    assert frame["companion_hint"] == "storm_surge"
    assert any("陪伴建议" in line for line in frame["inner"])
    for spec in frame["specs"]:
        assert spec["heart"]["companion_hint"] == "storm_surge"


def test_intent_note_renders_tool_line():
    heart = {"shape": {"id": "short", "beats": 1, "instruction": "一句话说完"},
             "companion_hint": "ripple"}
    note = outlet.intent_note("speak.heart", "", asking=False, heart=heart)
    assert "【可选的心情工具】ripple" in note
    assert "不要替她直接改情绪" in note
    # 没有提示时旧输出逐字不变（行为描述 + 形态行之外不多东西）。
    bare = outlet.intent_note(
        "speak.heart", "", asking=False,
        heart={"shape": {"id": "short", "beats": 1, "instruction": "一句话说完"}})
    assert "【可选的心情工具】" not in bare


# ── 4. ebb_tide：不主动开口 ──────────────────────────────────────────
def test_ebb_tide_suppresses_speech_candidates():
    heart = _heart(_ep(emotion="anger", phase="flare", intensity=0.9))
    new, frame = step_mod.heart_step(
        heart, {"config": {}, "user_active": True, "at_computer": True,
                "companion_action": "ebb_tide"}, now=T0)
    assert frame["suppress_initiative"] is True
    assert any("不主动开口" in line for line in frame["inner"])
    # 没有「不主动开口」约束时，同一形态不会平白立沉默标记。
    _new2, frame2 = step_mod.heart_step(
        _heart(_ep(emotion="anger", phase="flare", intensity=0.9)),
        {"config": {}, "user_active": True, "at_computer": True}, now=T0)
    # 有区分度的断言：陪伴的沉默文案不出现；即使立了标记，也只能来自真实
    # 沉默行为（behavior.family == "silence"），不能是陪伴约束带出来的。
    assert not any("不主动开口" in line for line in frame2["inner"])
    if frame2["suppress_initiative"]:
        assert (frame2.get("behavior") or {}).get("family") == "silence"


def test_ebb_tide_holds_speech_action_in_choice():
    now = 5000000.0
    state = {
        "tick": 1, "affection": 0.8,
        "heart": {"episodes": [_ep(phase="flare", born_at=now - 600.0,
                                   last_fed_at=now - 600.0, phase_since=now)],
                  "arc": {"tension": 0.2, "momentum": 0.1, "opened_at": now - 600.0},
                  "last_step_at": now - 60.0},
    }
    perc = {"user_active": True, "user_busy": False, "quiet_hours": False,
            "mood": (0.0, 0.5), "events": [], "at_computer": True,
            "gap_seconds": 10.0}
    # 同一份状态不加约束时确实会开口（speak.heart），加 ebb_tide 后全停。
    base = choice.choice_tick(state, perc, now=now)
    assert [a.get("action") for a in base["actions"]
            if a.get("action") in outlet.SPEAK_ACTIONS], base["actions"]
    perc = dict(perc, companion_action="ebb_tide")
    out = choice.choice_tick(state, perc, now=now)
    assert out["heart_frame"]["suppress_initiative"] is True
    assert not [a for a in out["actions"]
                if a.get("action") in outlet.SPEAK_ACTIONS]


# ── 5. shallow_reef：形态上限 ────────────────────────────────────────
def test_shallow_reef_caps_shape_and_voids_queued_beats():
    frame = {
        "dominant": {"phase": "holding", "emotion": "anger"},
        "behavior": {"id": "anger.old_grievances"},
        "shape": {"id": "outpour", "beats": 1, "instruction": "说很多"},
        "specs": [{"heart": {"shape": {"id": "outpour", "beats": 1,
                                       "instruction": "说很多"}}}],
    }
    heart = {"beats": [{"shape_id": "outpour", "episode_id": "ep1"}],
             "arc": {"tension": 0.3, "momentum": 0.1, "opened_at": T0 - 60.0}}
    inner = companion.apply(heart, frame, {"companion_action": "shallow_reef"}, T0)
    assert frame["shape"]["id"] == "short"
    assert frame["specs"][0]["heart"]["shape"]["id"] == "short"
    assert heart["beats"] == []
    assert any("降到 short" in line for line in inner)


def test_mono_or_short_shape_is_left_alone():
    frame = {"dominant": {"phase": "holding"},
             "behavior": {"id": "anger.quiet_ruminate"},
             "shape": {"id": "mono", "beats": 1, "instruction": "极短"},
             "specs": []}
    heart = {}
    companion.apply(heart, frame, {"companion_action": "shallow_reef"}, T0)
    assert frame["shape"]["id"] == "mono"


# ── 6. storm_surge / seek_harbor ─────────────────────────────────────
def test_storm_surge_allows_outpour_without_capping():
    frame = {"dominant": {"phase": "flare"},
             "behavior": {"id": "anger.question"},
             "shape": {"id": "outpour", "beats": 1, "instruction": "说很多"},
             "specs": []}
    inner = companion.apply({}, frame, {"companion_action": "storm_surge"}, T0)
    assert frame["shape"]["id"] == "outpour"
    assert any("允许 outpour" in line for line in inner)


def test_seek_harbor_prefers_comfort_behavior():
    pool = [({"id": "anger.question"}, 1.0), ({"id": "hurt.seek_comfort"}, 0.4)]
    chosen = companion.prefer_comfort({"id": "anger.question"}, pool)
    assert chosen["id"] == "hurt.seek_comfort"
    # 池子里没有求安抚候选 → 保持原样，不硬造行为。
    keep = companion.prefer_comfort({"id": "anger.question"},
                                    [({"id": "anger.question"}, 1.0)])
    assert keep["id"] == "anger.question"


# ── 7. 陪伴回暖 → 弧线动量下降 ──────────────────────────────────────
def test_arc_feedback_lowers_momentum_when_warming_in_conflict():
    heart = {"arc": {"tension": 0.5, "momentum": 0.4, "pride": 0.5,
                     "need": 0.5, "opened_at": T0 - 600.0}}
    inner = companion.apply(
        heart, {"dominant": {}, "behavior": {}, "specs": []},
        {"companion_valence_history": [-0.4, -0.2, 0.1]}, T0)
    assert heart["arc"]["momentum"] == 0.3
    assert heart["arc"]["tension"] == 0.5
    assert any("陪伴回暖" in line for line in inner)


def test_arc_feedback_requires_two_rises_and_open_arc():
    # 只有两段（不足连续两拍）
    heart = {"arc": {"tension": 0.5, "momentum": 0.4, "opened_at": T0 - 600.0}}
    companion.apply(heart, {}, {"companion_valence_history": [-0.2, 0.1]}, T0)
    assert heart["arc"]["momentum"] == 0.4
    # 没有上升
    heart2 = {"arc": {"tension": 0.5, "momentum": 0.4, "opened_at": T0 - 600.0}}
    companion.apply(heart2, {}, {"companion_valence_history": [0.3, 0.1, 0.0]}, T0)
    assert heart2["arc"]["momentum"] == 0.4
    # 弧线没开（opened_at=0）→ 不喂
    heart3 = {"arc": {"tension": 0.0, "momentum": -0.2, "opened_at": 0.0}}
    companion.apply(heart3, {}, {"companion_valence_history": [-0.4, -0.2, 0.1]}, T0)
    assert heart3["arc"]["momentum"] == -0.2


# ── 8. signals / payload 接线 ───────────────────────────────────────
def test_signals_reads_companion_payload():
    raw = {"companion_action": "ebb_tide",
           "companion_valence_history": [-0.5, -0.2, 0.0]}
    sig = signals_mod.build_signals({}, raw, {}, T0)
    assert sig["companion_action"] == "ebb_tide"
    assert sig["companion_valence_history"] == [-0.5, -0.2, 0.0]
    # 缺省 / 脏值：不约束、历史为空（NaN / bool 直接忽略）。
    sig2 = signals_mod.build_signals(
        {}, {"companion_valence_history": [True, float("nan"), 0.2]}, {}, T0)
    assert sig2["companion_action"] == ""
    assert sig2["companion_valence_history"] == [0.2]


def test_companion_valence_history_keeps_three_samples():
    from test_heart_host_wiring import _plugin_class
    cls = _plugin_class()
    obj = object.__new__(cls)
    history = obj._companion_valence_history(
        {"valence": -0.1}, 100.0)
    assert history == [-0.1]
    # 同一拍（一秒内）不重复记
    assert obj._companion_valence_history({"valence": 0.2}, 100.4) == [-0.1]
    assert obj._companion_valence_history({"valence": 0.2}, 160.0) == [-0.1, 0.2]
    assert obj._companion_valence_history({"valence": 0.3}, 220.0) == [-0.1, 0.2, 0.3]
    assert obj._companion_valence_history({"valence": 0.4}, 280.0) == [0.2, 0.3, 0.4]
