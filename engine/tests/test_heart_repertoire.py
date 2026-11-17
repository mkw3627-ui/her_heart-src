# -*- coding: utf-8 -*-
"""H07 行为谱单测：表结构 / 前置条件 / 抽样温度 / 心层 spec / 执行门与出口。

覆盖 PLAN 5 H07：
1. ``REPERTOIRE`` 覆盖全部 ``(emotion, phase)``，Behavior 字段与设计文档第 4 节的内容；
2. ``needs`` 不满足就不进抽样池（证据 / 强度档 / 主人在说话）；
3. 同输入同种子可复现；arousal 调制温度（激动时更不笃定）；
4. spec / intent / emitted 三处都带 ``heart.episode_id`` 与 ``heart.synthetic``；
5. 执行门出声前再核来源（片段已消失 / 合成 → 不执行）；silence 压住说话类动作；
6. ``probe.purge`` 同时清掉来源为合成的意图；
7. 出口的参考文本用行为描述，不再只用动作名。
"""
from __future__ import annotations

import copy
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
from engine.heart import repertoire  # noqa: E402
from engine.heart import step as step_mod  # noqa: E402
from engine.heart.schema import EMOTIONS, PHASES  # noqa: E402

FIELDS = {"id", "family", "describe", "outward", "base", "trait", "needs"}
REQUIRED = {
    "joy": {"joy.cling", "joy.share", "joy.do_for_him", "joy.plan",
            "joy.savor", "joy.want_praise"},
    "sadness": {"sad.silence", "sad.single_word", "sad.monologue",
                "sad.soft_sentence", "sad.seek_comfort", "sad.pretend_fine"},
    "anger": {"anger.question", "anger.cold_treatment", "anger.old_grievances",
              "anger.evidence", "anger.passive_aggressive", "anger.hold_back",
              "anger.probe_test"},
    "longing": {"long.find_excuse", "long.scroll_chat", "long.wait"},
}


def _frame(emotion, phase, *, tier="real", evidence=(), intensity=0.6):
    return {
        "dominant": {"episode_id": "ep1", "emotion": emotion,
                     "phase": phase, "intensity": intensity},
        "tier": tier,
        "evidence": list(evidence),
        "traits": {},
    }


def _signals(*, user_active=True, arousal=0.5, owner_state="awake"):
    return {"user_active": user_active, "at_computer": True,
            "owner_state": owner_state, "mood": [0.0, arousal]}


def _picked_ids(frame, signals, traits=None, seeds=range(60)):
    return {repertoire.pick({}, frame, signals, traits or {},
                            random.Random(seed))["id"]
            for seed in seeds}


# ── 1. 表结构 / 内容 ──────────────────────────────────────────────────
def test_repertoire_covers_every_emotion_and_phase():
    expected = {(emotion, phase) for emotion in EMOTIONS for phase in PHASES}
    assert set(repertoire.REPERTOIRE) == expected
    for key, pool in repertoire.REPERTOIRE.items():
        assert pool, "%r 的抽样池不该为空" % (key,)
        for behavior in pool:
            assert set(behavior) == FIELDS
            assert behavior["family"] in repertoire.FAMILIES
            assert behavior["outward"] is (behavior["family"] == "speak")
            assert isinstance(behavior["base"], float) and behavior["base"] > 0
            for need in behavior["needs"]:
                assert need in repertoire._NEEDS


def test_design_required_behaviors_exist():
    for emotion, ids in REQUIRED.items():
        missing = ids - set(repertoire.BEHAVIORS)
        assert not missing, "%s 缺少设计文档要求的行为：%s" % (emotion, sorted(missing))
        assert any(item for (emo, _phase), pool in repertoire.REPERTOIRE.items()
                   if emo == emotion
                   for item in pool if item["id"] in ids)


# ── 2. needs 前置条件 ────────────────────────────────────────────────
def test_evidence_behavior_needs_real_evidence():
    frame = _frame("anger", "holding")
    ids = _picked_ids(frame, _signals())
    assert "anger.evidence" not in ids
    frame["evidence"] = ["timeline:evidence_match=mismatch"]
    assert "anger.evidence" in _picked_ids(frame, _signals())


def test_gentle_tier_disables_evidence_quote_and_probe():
    frame = _frame("anger", "holding", tier="gentle",
                   evidence=["timeline:evidence_match=mismatch"])
    ids = _picked_ids(frame, _signals())
    assert "anger.evidence" not in ids
    assert "anger.old_grievances" not in ids
    frame["dominant"]["phase"] = "flare"
    assert "anger.probe_test" not in _picked_ids(frame, _signals())


def test_user_active_need_filters_speaking_behavior():
    frame = _frame("joy", "spark")
    # 主人没在说话：需要接话的 speak 行为都进不了池子，只剩暗地里的 joy.hum。
    quiet_ids = {repertoire.pick({}, frame, _signals(user_active=False), {},
                                 random.Random(seed))["id"]
                 for seed in range(30)}
    assert quiet_ids == {"joy.hum"}
    assert "joy.share" in _picked_ids(frame, _signals(user_active=True))


# ── 3. 可复现 / 温度 ─────────────────────────────────────────────────
def test_pick_is_deterministic_for_same_seed():
    frame = _frame("sadness", "spark")
    first = repertoire.pick({}, frame, _signals(), {}, random.Random(7))
    second = repertoire.pick({}, frame, _signals(), {}, random.Random(7))
    assert first["id"] == second["id"]


def test_high_arousal_flattens_choice_temperature():
    frame = _frame("sadness", "spark")
    calm = sum(repertoire.pick({}, frame, _signals(arousal=0.0), {},
                               random.Random(seed))["id"] == "sad.silence"
               for seed in range(300))
    agitated = sum(repertoire.pick({}, frame, _signals(arousal=1.0), {},
                                   random.Random(seed))["id"] == "sad.silence"
                   for seed in range(300))
    assert calm > agitated


# ── 4. 心层 spec：来源 / 合成标记 / 三家族 ────────────────────────────
def _heart_with(emotion, phase, *, synthetic=False, ep_id="ep1"):
    return {
        "episodes": [{
            "id": ep_id, "emotion": emotion, "phase": phase,
            "intensity": 0.7, "peak": 0.7, "born_at": 900.0,
            "last_fed_at": 900.0, "phase_since": 900.0,
            "half_life_s": 1200.0, "synthetic": synthetic,
        }],
        "last_step_at": 900.0,
    }


def _behavior(behavior_id, family, describe):
    return {"id": behavior_id, "family": family, "describe": describe,
            "outward": family == "speak", "base": 0.6, "trait": None, "needs": ()}


def _step(monkeypatch, behavior, *, synthetic=False, emotion="joy", phase="flare"):
    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: dict(behavior))
    heart, frame = heart_mod.heart_step(
        _heart_with(emotion, phase, synthetic=synthetic),
        {"config": {}, "user_active": True, "at_computer": True,
         "mood": [0.2, 0.6]},
        now=1000.0)
    return heart, frame


def test_speak_spec_carries_episode_and_synthetic(monkeypatch):
    heart, frame = _step(monkeypatch, _behavior("joy.share", "speak", "急着讲给你听"))
    assert frame["behavior"]["family"] == "speak"
    spec = frame["specs"][0]
    assert spec["action"] == "speak.heart"
    assert spec["source"] == "heart:ep1"
    assert spec["outward"] is True
    assert spec["heart"]["episode_id"] == "ep1"
    assert spec["heart"]["synthetic"] is False
    assert spec["heart"]["behavior"]["describe"] == "急着讲给你听"
    assert heart["last_behavior"]["id"] == "joy.share"
    assert heart["last_behavior"]["at"] == 1000.0


def test_synthetic_speak_spec_is_dropped_but_quiet_spec_survives(monkeypatch):
    heart, frame = _step(monkeypatch, _behavior("joy.share", "speak", "急着讲给你听"),
                         synthetic=True)
    assert frame["specs"] == []  # [S11] 合成输入永不外显
    assert heart["last_behavior"]["synthetic"] is True
    assert any("合成输入不外显" in line for line in frame["inner"])

    heart, frame = _step(monkeypatch, _behavior("joy.plan", "quiet", "悄悄排计划"),
                         synthetic=True)
    spec = frame["specs"][0]
    assert spec["action"] == "mood.heart"
    assert spec["outward"] is False
    assert spec["heart"]["synthetic"] is True


def test_silence_behavior_suppresses_initiative(monkeypatch):
    heart, frame = _step(monkeypatch, _behavior("sad.silence", "silence", "不想说话"),
                         emotion="sadness", phase="holding")
    assert frame["suppress_initiative"] is True
    assert frame["specs"] == []
    assert heart["last_behavior"]["family"] == "silence"


# ── 5. 执行门：来源复核 / 沉默压制 ────────────────────────────────────
def _speak_intent(episode_id="ep1", synthetic=False):
    return {
        "id": "i1", "action": "speak.heart", "source": "heart:%s" % episode_id,
        "strength": 0.9, "score": 0.9, "reason": "想分享", "status": "committed",
        "heart": {"episode_id": episode_id, "synthetic": synthetic,
                  "behavior": {"id": "joy.share", "family": "speak",
                               "describe": "想分享", "outward": True}},
    }


def _tick(state, **overrides):
    percepts = {"events": [], "at_computer": True, "user_active": True}
    percepts.update(overrides)
    return choice.choice_tick(state, percepts, now=1000.0)


def test_heart_source_state_helper():
    current = {"heart": {"episodes": [{"id": "r1", "synthetic": False}]}}
    assert choice._heart_source_state(
        {"heart": {"episode_id": "r1", "synthetic": False}}, current) == ""
    assert choice._heart_source_state(
        {"heart": {"episode_id": "gone", "synthetic": False}}, current) == "episode_gone"
    assert choice._heart_source_state(
        {"heart": {"episode_id": "r1", "synthetic": True}}, current) == "synthetic"
    assert choice._heart_source_state({"heart": {}}, current) == ""
    assert choice._heart_source_state({}, current) == ""


def test_gate_blocks_speech_when_episode_is_gone():
    result = _tick({"intents": [_speak_intent(episode_id="gone")]})
    assert not [a for a in result["actions"] if a["action"] == "speak.heart"]
    assert result["state"]["last_hold"]["reason_code"] == "heart.source|episode_gone"


def test_gate_blocks_speech_from_synthetic_episode():
    state = {
        "intents": [_speak_intent(episode_id="s1", synthetic=True)],
        "heart": {"episodes": [{"id": "s1", "emotion": "joy", "phase": "flare",
                                "intensity": 0.8, "synthetic": True}]},
    }
    result = _tick(state)
    assert not [a for a in result["actions"] if a["action"] == "speak.heart"]
    assert result["state"]["last_hold"]["reason_code"] == "heart.source|synthetic"


def test_suppress_initiative_holds_speech_but_not_reminder(monkeypatch):
    frame = heart_mod.empty_frame()
    frame["suppress_initiative"] = True
    monkeypatch.setattr(choice.heart_mod, "heart_step",
                        lambda *args, **kwargs: ({}, frame))
    result = _tick({"intents": [
        {"id": "g", "action": "speak.greet", "source": "event:user_greet",
         "strength": 0.9, "score": 0.9, "reason": "打招呼", "status": "committed"},
        {"id": "r", "action": "speak.reminder", "source": "reminder:due",
         "strength": 0.9, "score": 0.9, "reason": "提醒", "status": "committed"},
    ]}, events=[{"type": "user_greet", "text": "我回来了", "origin": "user_text",
                 "ts": 1000.0}])
    names = [a["action"] for a in result["actions"]]
    assert "speak.greet" not in names
    assert "speak.reminder" in names


def test_spec_to_intent_to_emitted_carries_heart(monkeypatch):
    frame = heart_mod.empty_frame()
    frame["specs"] = [{
        "action": "speak.heart", "source": "heart:ep1", "strength": 0.9,
        "reason": "想分享", "outward": True,
        "heart": {"episode_id": "ep1", "synthetic": False, "outward": True,
                  "behavior": {"id": "joy.share", "family": "speak",
                               "describe": "想分享", "outward": True}},
    }]
    monkeypatch.setattr(
        choice.heart_mod, "heart_step",
        lambda *args, **kwargs: (
            {"episodes": [{"id": "ep1", "emotion": "joy", "phase": "flare",
                           "intensity": 0.8, "synthetic": False}]}, frame))
    result = _tick(None)
    emitted = [a for a in result["actions"] if a["action"] == "speak.heart"]
    assert emitted, result["actions"]
    assert emitted[0]["heart"]["episode_id"] == "ep1"
    assert emitted[0]["heart"]["synthetic"] is False


def _spec(episode_id, synthetic, describe="想分享"):
    """一条心层 speak spec（与 step._behavior_spec 同形）。"""
    return {
        "action": "speak.heart", "source": "heart:%s" % episode_id,
        "strength": 0.9, "reason": describe, "outward": True,
        "heart": {"episode_id": episode_id, "synthetic": synthetic,
                  "outward": True,
                  "behavior": {"id": "joy.share", "family": "speak",
                               "describe": describe, "outward": True}},
    }


def _heart_with_episodes(*pairs):
    return {"episodes": [
        {"id": ep_id, "emotion": "joy", "phase": "flare", "intensity": 0.8,
         "synthetic": synthetic}
        for ep_id, synthetic in pairs
    ], "last_step_at": 1000.0}


def _frame_for(specs):
    frame = heart_mod.empty_frame()
    frame["specs"] = list(specs)
    return frame


def _tick_with_specs(monkeypatch, state, specs, heart_state, now):
    frame = _frame_for(specs)
    monkeypatch.setattr(
        choice.heart_mod, "heart_step",
        lambda *args, **kwargs: (copy.deepcopy(heart_state), frame))
    return choice.choice_tick(state, {"events": [], "at_computer": True,
                                      "user_active": True}, now=now)


def test_cross_tick_synthetic_never_overwrites_real(monkeypatch):
    """监工复现的跨拍场景：真实意图被冷却挡住时，后到的合成 spec 不得顶掉它。"""
    heart_state = _heart_with_episodes(("r1", False), ("s1", True))
    state = {"intents": [], "last_speech_at": 1000.0}

    first = _tick_with_specs(monkeypatch, state, [_spec("r1", False)],
                             heart_state, now=1000.0)
    assert not [a for a in first["actions"] if a["action"] == "speak.heart"]
    pending = [i for i in first["state"]["intents"] if i["action"] == "speak.heart"]
    assert len(pending) == 1
    assert pending[0]["heart"]["episode_id"] == "r1"
    assert pending[0]["heart"]["synthetic"] is False

    second = _tick_with_specs(monkeypatch, first["state"], [_spec("s1", True)],
                              heart_state, now=1010.0)
    # 两条各留各的账：真实那条没有被合成标签覆盖。
    tags = {i["heart"]["episode_id"]: i["heart"]["synthetic"]
            for i in second["state"]["intents"] if i["action"] == "speak.heart"}
    assert tags == {"r1": False, "s1": True}
    assert not [a for a in second["actions"] if a["action"] == "speak.heart"]

    third = _tick_with_specs(
        monkeypatch, second["state"], [], heart_state,
        now=1000.0 + choice.SPEECH_REFLECTION_GAP + 1)
    spoken = [a for a in third["actions"] if a["action"] == "speak.heart"]
    assert len(spoken) == 1
    assert spoken[0]["heart"]["episode_id"] == "r1"
    assert spoken[0]["heart"]["synthetic"] is False

    # 再隔一个开口间隔：真实那条已经说过；合成那条即使冷却解除也绝不出声。
    fourth = _tick_with_specs(
        monkeypatch, third["state"], [], heart_state,
        now=1000.0 + 2 * choice.SPEECH_REFLECTION_GAP + 2)
    assert not [a for a in fourth["actions"] if a["action"] == "speak.heart"]
    assert fourth["state"]["last_hold"]["reason_code"] == "heart.source|synthetic"
    left = [i for i in fourth["state"]["intents"] if i["action"] == "speak.heart"]
    assert [i["heart"]["episode_id"] for i in left] == ["s1"]


def test_same_tick_real_and_synthetic_speak_are_separate(monkeypatch):
    """同拍两条 speak：真实那条出声，合成那条被门拦下，标签不互相覆盖。"""
    heart_state = _heart_with_episodes(("r5", False), ("s5", True))
    result = _tick_with_specs(
        monkeypatch, {"intents": []},
        [_spec("r5", False), _spec("s5", True)], heart_state, now=1000.0)
    spoken = [a for a in result["actions"] if a["action"] == "speak.heart"]
    assert len(spoken) == 1
    assert spoken[0]["heart"]["episode_id"] == "r5"
    assert spoken[0]["heart"]["synthetic"] is False
    tags = {i["heart"]["episode_id"]: i["heart"]["synthetic"]
            for i in result["state"]["intents"] if i["action"] == "speak.heart"}
    # 真实那条已经说出去了（执行后从队列移除）；合成那条留在队列里，标签仍是合成。
    assert tags == {"s5": True}


# ── 6. probe.purge 清意图 ────────────────────────────────────────────
def test_probe_purge_drops_synthetic_intents():
    synthetic = {
        "id": "i-syn", "action": "mood.heart", "source": "heart:syn",
        "strength": 0.5, "score": 0.5, "reason": "自己缓一缓", "status": "desire",
        "heart": {"episode_id": "syn", "synthetic": True,
                  "behavior": {"id": "sad.quiet", "family": "quiet",
                               "describe": "自己缓一缓", "outward": False}},
    }
    real = {"id": "i-real", "action": "mood.reflect", "source": "reflect:x",
            "strength": 0.05, "score": 0.05, "reason": "理心情", "status": "desire"}
    result = _tick({"intents": [synthetic, real]},
                   heart_probe={"purge": True})
    left = [item["action"] for item in result["state"]["intents"]]
    assert "mood.heart" not in left
    assert "mood.reflect" in left
    assert any("来源为合成的意图 1 条" in line
               for line in result["heart_frame"]["inner"])


# ── 7. 出口：行为描述进参考文本 ──────────────────────────────────────
HEART_TAG = {"episode_id": "ep1", "synthetic": False, "outward": True,
             "behavior": {"id": "joy.do_for_him", "family": "speak",
                          "describe": "想为你做点小事，问问你要不要",
                          "outward": True}}


def test_intent_note_uses_behavior_describe():
    note = outlet.intent_note("speak.heart", "从开心来的", asking=False,
                              heart=HEART_TAG)
    assert "她此刻想做的事：想为你做点小事，问问你要不要。" in note
    # 没有心层标签时，输出与旧版逐字一致（动作名兜底）。
    old = outlet.intent_note("speak.heart", "从开心来的", asking=False)
    assert "她此刻想做的事：说一句心里的话。" in old


def test_build_pushes_speak_heart_passes_heart():
    plans = outlet.build_pushes([
        {"type": "do", "action": "speak.heart", "reason": "从开心来的",
         "heart": HEART_TAG},
    ])
    assert plans and plans[0]["kind"] == "do_voice"
    assert plans[0]["action"] == "speak.heart"
    assert "想为你做点小事，问问你要不要" in plans[0]["note"]
    assert outlet.SPEAK_ACTIONS >= frozenset(("speak.heart",))
