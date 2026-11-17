# -*- coding: utf-8 -*-
"""H09 话语形态·单拍单测：形态表 / 规则表 / 性格与阶段调制 / 降级 / 接线。

覆盖 PLAN 5 H09：
1. ``SHAPES`` 七种形态、四种字段、单拍；
2. 规则表覆盖全部 speak 行为，未知行为有兜底；
3. 同种子同结果；
4. ``quote / evidence`` 没有原话时降级成 ``short`` 并写 inner；
5. 强度档过滤：gentle 永不出现 ``outpour / quote / evidence``；
6. ``silent`` 真的把话咽回去（step 里去掉候选 + 立起沉默）；
7. 形态随 spec → intent → emitted 到出口，``intent_note`` 追加【此刻的样子】；
8. 合成 speak 带形态也照样被 [S11] 拦下。
"""
from __future__ import annotations

import os
import random
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for p in (_PLUGIN, _ENGINE):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine import choice, outlet  # noqa: E402
from engine import heart as heart_mod  # noqa: E402
from engine.heart import repertoire, shape  # noqa: E402
from engine.heart import step as step_mod  # noqa: E402
from engine.heart.schema import PHASES  # noqa: E402

SPEAK_IDS = sorted(name for name, item in repertoire.BEHAVIORS.items()
                   if item.get("family") == "speak")


def _frame(behavior_id="joy.share", phase="flare", *, tier="real", evidence=()):
    return {
        "dominant": {"episode_id": "ep1", "emotion": "joy",
                     "phase": phase, "intensity": 0.7},
        "tier": tier,
        "traits": {},
        "evidence": list(evidence),
    }


def _behavior(behavior_id):
    return dict(repertoire.BEHAVIORS[behavior_id])


def _pick_ids(behavior_id, phase, *, tier="real", evidence=(), seeds=range(60)):
    out = set()
    for seed in seeds:
        chosen = shape.select(_frame(behavior_id, phase, tier=tier,
                                     evidence=evidence),
                              _behavior(behavior_id), {}, tier,
                              random.Random(seed))
        out.add(chosen["id"])
    return out


# ── 1. 形态表 ─────────────────────────────────────────────────────────
_SINGLE_BEAT = {"silent", "mono", "short", "outpour", "trail", "quote",
                "evidence"}
_MULTI_BEAT = {"burst", "retract", "afterthought"}


def test_shapes_are_well_formed():
    assert set(shape.SHAPES) == _SINGLE_BEAT | _MULTI_BEAT
    for shape_id, item in shape.SHAPES.items():
        assert set(item) >= {"id", "beats", "instruction", "needs"}
        assert item["id"] == shape_id
        assert str(item["instruction"]).strip()
        assert isinstance(item["needs"], tuple)
        if shape_id in _SINGLE_BEAT:
            assert item["beats"] == 1
            assert "schedule" not in item
        else:
            # H10：多拍形态用 schedule 描述「几拍 / 隔多久」。
            assert isinstance(item["schedule"], dict)
    assert shape.SHAPES["retract"]["beats"] == 2
    burst = shape.SHAPES["burst"]["schedule"]
    assert 2 <= burst["min_beats"] <= burst["max_beats"] <= 4
    after = shape.SHAPES["afterthought"]["schedule"]
    assert after["defer_first"] is True and after["max_beats"] == 1


def test_rules_cover_every_speak_behavior():
    missing = set(SPEAK_IDS) - set(shape._BASE_RULES)
    assert not missing, "规则表缺少 speak 行为：%s" % sorted(missing)
    for behavior_id, rule in shape._BASE_RULES.items():
        assert rule, behavior_id
        assert set(rule) <= set(shape.SHAPES), behavior_id
    assert shape.rules_for("not.a.behavior", "unknown-phase") == shape._DEFAULT_RULE
    assert set(shape.rules_for("not.a.behavior", "spark")) == set(shape._DEFAULT_RULE)


def test_select_is_deterministic_for_same_seed():
    frame = _frame("anger.old_grievances", "holding", evidence=["ev1"])
    first = shape.select(frame, _behavior("anger.old_grievances"), {}, "real",
                         random.Random(11))
    second = shape.select(frame, _behavior("anger.old_grievances"), {}, "real",
                          random.Random(11))
    assert first == second


# ── 2. 原话不足 → 降级 short ─────────────────────────────────────────
def test_quote_downgrades_to_short_without_evidence():
    frame = _frame("anger.old_grievances", "holding")
    chosen, notes = shape.select_with_notes(
        frame, _behavior("anger.old_grievances"), {}, "real", random.Random(3))
    assert chosen["id"] == "short"
    assert any("没有原话，不翻旧账" in line for line in notes)

    # 有原话时引原话真的会出现。
    assert "quote" in _pick_ids("anger.old_grievances", "holding",
                                evidence=["timeline:quote=x"])


def test_evidence_shape_needs_evidence():
    frame = _frame("anger.evidence", "holding")
    chosen = shape.select(frame, _behavior("anger.evidence"), {}, "harsh",
                          random.Random(5))
    assert chosen["id"] == "short"
    assert "evidence" in _pick_ids("anger.evidence", "holding", tier="harsh",
                                   evidence=["timeline:evidence_match=mismatch"])


def test_no_evidence_never_yields_quote_or_evidence():
    for behavior_id in SPEAK_IDS:
        for phase in PHASES:
            picked = _pick_ids(behavior_id, phase, tier="harsh", seeds=range(8))
            assert not picked & {"quote", "evidence"}, (behavior_id, phase, picked)


# ── 3. 强度档过滤 ────────────────────────────────────────────────────
def test_gentle_tier_never_uses_long_speech_quote_or_evidence():
    # H10：burst 也要求 outpour 档位，gentle 一样不可能出现。
    blocked = {"outpour", "burst", "quote", "evidence"}
    for behavior_id in SPEAK_IDS:
        for phase in PHASES:
            picked = _pick_ids(behavior_id, phase, tier="gentle",
                               evidence=["timeline:quote=x"], seeds=range(8))
            assert not picked & blocked, (behavior_id, phase, picked)


def test_real_tier_can_outpour_and_harsh_can_quote():
    assert "outpour" in _pick_ids("sad.monologue", "spark", tier="real")
    assert "outpour" in _pick_ids("sad.monologue", "spark", tier="harsh")
    assert "quote" in _pick_ids("anger.old_grievances", "holding", tier="harsh",
                                evidence=["timeline:quote=x"])


# ── 4. step 接线：形态进 spec / silent 咽回去 / quiet 不参与 ───────────
def _heart_with(emotion="anger", phase="holding", *, synthetic=False, ep_id="ep1"):
    return {
        "episodes": [{
            "id": ep_id, "emotion": emotion, "phase": phase,
            "intensity": 0.7, "peak": 0.7, "born_at": 900.0,
            "last_fed_at": 900.0, "phase_since": 900.0,
            "half_life_s": 1200.0, "synthetic": synthetic,
        }],
        "last_step_at": 900.0,
    }


def _run_step(monkeypatch, behavior_id, *, synthetic=False,
              emotion="anger", phase="holding"):
    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: dict(repertoire.BEHAVIORS[behavior_id]))
    return heart_mod.heart_step(
        _heart_with(emotion, phase, synthetic=synthetic),
        {"config": {}, "user_active": True, "at_computer": True,
         "mood": [0.2, 0.6]},
        now=1000.0)


def test_speak_spec_carries_shape_instruction(monkeypatch):
    heart, frame = _run_step(monkeypatch, "anger.old_grievances")
    assert frame["behavior"]["family"] == "speak"
    assert frame["shape"]["id"] == "short"  # 没有原话 → 降级
    assert set(frame["shape"]) == {"id", "beats", "instruction"}
    spec = frame["specs"][0]
    assert spec["heart"]["shape"]["id"] == "short"
    assert spec["heart"]["shape"]["instruction"] == frame["shape"]["instruction"]
    assert any("没有原话，不翻旧账" in line for line in frame["inner"])


def test_silent_shape_removes_candidate_and_suppresses(monkeypatch):
    silent = dict(shape.SHAPES["silent"])
    monkeypatch.setattr(step_mod.shape_mod, "select_with_notes",
                        lambda *args, **kwargs: (silent, []))
    heart, frame = _run_step(monkeypatch, "joy.share", emotion="joy", phase="flare")
    assert frame["shape"]["id"] == "silent"
    assert frame["specs"] == []
    assert frame["suppress_initiative"] is True
    assert any("咽回去" in line for line in frame["inner"])
    assert heart["last_behavior"]["family"] == "speak"


def test_quiet_behavior_gets_no_shape(monkeypatch):
    heart, frame = _run_step(monkeypatch, "joy.plan", emotion="joy", phase="flare")
    assert frame["behavior"]["family"] == "quiet"
    assert frame["shape"] is None
    assert frame["specs"][0]["action"] == "mood.heart"
    assert "shape" not in frame["specs"][0]["heart"]


def test_synthetic_speak_with_shape_is_still_dropped(monkeypatch):
    heart, frame = _run_step(monkeypatch, "joy.share", synthetic=True,
                             emotion="joy", phase="flare")
    assert frame["shape"] is not None
    assert frame["specs"] == []  # [S11] 仍然按来源拦下
    assert any("合成输入不外显" in line for line in frame["inner"])


# ── 5. 出口：形态说明进参考文本 ──────────────────────────────────────
def test_intent_note_appends_shape_line():
    heart = {"behavior": {"id": "joy.share", "family": "speak",
                          "describe": "急着讲给你听", "outward": True},
             "episode_id": "ep1", "synthetic": False, "outward": True,
             "shape": {"id": "short", "beats": 1,
                       "instruction": "一句话说完，平常的语气。"}}
    note = outlet.intent_note("speak.heart", "", asking=False, heart=heart)
    assert "【此刻的样子】一句话说完，平常的语气。" in note
    assert note.index("【此刻的样子】") < note.index(
        "不要提到插件、系统、后台提示")

    plain = dict(heart)
    plain.pop("shape")
    assert "【此刻的样子】" not in outlet.intent_note(
        "speak.heart", "", asking=False, heart=plain)


def test_shape_survives_spec_to_intent_to_emitted(monkeypatch):
    frame = heart_mod.empty_frame()
    frame["shape"] = {"id": "trail", "beats": 1, "instruction": "话说到一半停住。"}
    frame["specs"] = [{
        "action": "speak.heart", "source": "heart:ep1", "strength": 0.9,
        "reason": "想分享", "outward": True,
        "heart": {"episode_id": "ep1", "synthetic": False, "outward": True,
                  "behavior": {"id": "joy.share", "family": "speak",
                               "describe": "想分享", "outward": True},
                  "shape": dict(frame["shape"])},
    }]
    monkeypatch.setattr(
        choice.heart_mod, "heart_step",
        lambda *args, **kwargs: (
            {"episodes": [{"id": "ep1", "emotion": "joy", "phase": "flare",
                           "intensity": 0.8, "synthetic": False}]}, frame))
    result = choice.choice_tick(
        {"intents": []}, {"events": [], "at_computer": True, "user_active": True},
        now=1000.0)
    emitted = [a for a in result["actions"] if a["action"] == "speak.heart"]
    assert emitted, result["actions"]
    assert emitted[0]["heart"]["shape"]["id"] == "trail"
    plans = outlet.build_pushes([dict(emitted[0], type="do")])
    assert plans and "【此刻的样子】话说到一半停住。" in plans[0]["note"]


# ── 6. H09fix：测试来源的沉默不得压掉真实回复 ─────────────────────────
def _greet_tick(monkeypatch, *, emotion, phase, synthetic, now=1000.0):
    state = {"tier": "mid",
             "heart": _heart_with(emotion, phase, synthetic=synthetic)}
    return choice.choice_tick(
        state,
        {"events": [{"type": "user_greet", "text": "早呀",
                     "origin": "user_text", "ts": now}],
         "at_computer": True, "user_active": True},
        now=now)


def _action_names(result):
    return [a.get("action") for a in result.get("actions") or []]


def test_synthetic_silence_does_not_suppress_real_greeting(monkeypatch):
    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: dict(
                            repertoire.BEHAVIORS["hurt.silence"]))
    result = _greet_tick(monkeypatch, emotion="hurt", phase="holding",
                         synthetic=True)
    frame = result["heart_frame"]
    assert frame["behavior"]["family"] == "silence"
    assert frame["behavior"]["synthetic"] is True
    assert frame["suppress_initiative"] is False
    assert "speak.greet" in _action_names(result)
    assert any("测试来源的沉默，只在心里，不压真实发言" in line
               for line in frame["inner"])
    assert any("测试输入，只在心里，不会说出口" in line
               for line in frame["inner"])
    # 行为照常记账：沉默仍在 last_behavior 里留痕。
    assert result["state"]["heart"]["last_behavior"]["id"] == "hurt.silence"


def test_real_silence_still_suppresses_real_greeting(monkeypatch):
    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: dict(
                            repertoire.BEHAVIORS["hurt.silence"]))
    result = _greet_tick(monkeypatch, emotion="hurt", phase="holding",
                         synthetic=False)
    frame = result["heart_frame"]
    assert frame["suppress_initiative"] is True
    assert "speak.greet" not in _action_names(result)
    assert not any("测试来源的沉默" in line for line in frame["inner"])


def _silent_shape(monkeypatch):
    silent = dict(shape.SHAPES["silent"])
    monkeypatch.setattr(step_mod.shape_mod, "select_with_notes",
                        lambda *args, **kwargs: (silent, []))
    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: dict(
                            repertoire.BEHAVIORS["joy.share"]))


def test_synthetic_silent_shape_does_not_suppress_real_greeting(monkeypatch):
    _silent_shape(monkeypatch)
    result = _greet_tick(monkeypatch, emotion="joy", phase="flare",
                         synthetic=True)
    frame = result["heart_frame"]
    assert frame["shape"]["id"] == "silent"
    assert frame["specs"] == []          # 咽话的候选照常移除
    assert frame["suppress_initiative"] is False
    assert "speak.greet" in _action_names(result)
    assert "speak.heart" not in _action_names(result)
    assert any("测试来源的沉默，只在心里，不压真实发言" in line
               for line in frame["inner"])


def test_real_silent_shape_still_suppresses_real_greeting(monkeypatch):
    _silent_shape(monkeypatch)
    result = _greet_tick(monkeypatch, emotion="joy", phase="flare",
                         synthetic=False)
    frame = result["heart_frame"]
    assert frame["shape"]["id"] == "silent"
    assert frame["specs"] == []
    assert frame["suppress_initiative"] is True
    assert "speak.greet" not in _action_names(result)


def test_synthetic_emotion_never_suppresses_real_greeting_over_60_ticks():
    """监工场景 C：测试来源的委屈情绪 + 真实招呼，60 拍都不许被压。"""
    for i in range(60):
        now = 1000.0 + i * 61
        state = {"tier": "mid",
                 "heart": _heart_with("hurt", "holding", synthetic=True)}
        result = choice.choice_tick(
            state,
            {"events": [{"type": "user_greet", "text": "早呀",
                         "origin": "user_text", "ts": now}],
             "at_computer": True, "user_active": True},
            now=now)
        frame = result["heart_frame"]
        if frame.get("suppress_initiative"):
            raise AssertionError("第 %d 拍测试来源情绪压掉了真实发言：%r"
                                 % (i, frame["inner"]))
        assert "speak.greet" in _action_names(result), (
            i, _action_names(result), frame["inner"])
