# -*- coding: utf-8 -*-
"""H08 行为效果学习单测：回复提取 / 判 ok·bad / 账本 / 权重因子 / 合成隔离。

覆盖 PLAN 5 H08：
1. ``reply_after_behavior`` 只认 ``last_behavior`` 之后的**第一条真实发言**
   （``origin=user_text``，探针 / 冒烟 / 注入 / 合成一律跳过）；
2. ``judge_last_behavior`` 按 L4 正负 + 回复速度写 ``behavior_ledger``，``judged=True``，
   同一条行为只判一次；
3. ``pick`` 的权重乘 ``sqrt((ok+1)/(bad+1))``（封顶 2），概率可复现；
4. 合成发言绝不改账本（延续 H02/H04/H05/H06/H07 的合成隔离）；
5. ``heart_step`` 在 [S6] 先判效果再抽行为，同行为继续被抽中时继承 judged。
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

from engine import heart as heart_mod  # noqa: E402
from engine.heart import repertoire, signals as signals_mod  # noqa: E402
from engine.heart import step as step_mod  # noqa: E402
from engine.heart.schema import normalize_heart  # noqa: E402


def _text(text, ts, *, labels=(), origin="user_text", synthetic=False):
    item = {"text": text, "ts": ts, "origin": origin,
            "synthetic": bool(synthetic), "labels": list(labels)}
    return item


def _event(text, ts, *, labels=(), origin="user_text", synthetic=False):
    event = {"type": "user_message", "text": text, "ts": ts, "origin": origin}
    if synthetic:
        event["synthetic"] = True
    if labels:
        event["judge"] = {"l4": {"labels": list(labels)}}
    return event


def _heart(last=None, ledger=None):
    return {
        "episodes": [{
            "id": "ep1", "emotion": "joy", "phase": "flare",
            "intensity": 0.7, "peak": 0.7, "born_at": 900.0,
            "last_fed_at": 900.0, "phase_since": 900.0,
            "half_life_s": 1200.0, "synthetic": False,
        }],
        "behavior_ledger": dict(ledger or {}),
        "last_behavior": dict(last or {}),
        "last_step_at": 900.0,
    }


def _signals(heart, events=(), now=1000.0):
    percepts = {"events": list(events), "at_computer": True, "user_active": True}
    return signals_mod.build_signals(percepts, {}, {"heart": heart}, now)


def _frame():
    return {"dominant": {"episode_id": "ep1", "emotion": "joy", "phase": "flare",
                         "intensity": 0.7},
            "tier": "real", "evidence": [], "traits": {}}


# ── 1. reply_after_behavior ──────────────────────────────────────────
def test_reply_after_behavior_takes_first_real_text_after_behavior():
    texts = [
        _text("合成的试探", 110.0, labels=[{"label": "anger", "intensity": 0.9}],
              origin="probe", synthetic=True),
        _text("行为之前的旧话", 90.0,
              labels=[{"label": "annoyance", "intensity": 0.9}]),
        _text("你烦不烦", 130.0,
              labels=[{"label": "annoyance", "intensity": 0.8}]),
        _text("后面的话", 140.0),
    ]
    reply = signals_mod.reply_after_behavior(
        texts, {"id": "anger.question", "at": 120.0})
    assert reply is not None
    assert reply["text"] == "你烦不烦"
    assert reply["delay_s"] == 10.0
    assert reply["polarity"] == -0.8


def test_reply_after_behavior_ignores_synthetic_and_missing_behavior():
    assert signals_mod.reply_after_behavior([], {"id": "joy.share", "at": 1.0}) is None
    assert signals_mod.reply_after_behavior(
        [_text("你烦不烦", 5.0)], {}) is None
    assert signals_mod.reply_after_behavior(
        [_text("你烦不烦", 5.0, origin="smoke")], {"id": "joy.share", "at": 1.0}) is None
    assert signals_mod.reply_after_behavior(
        [_text("你烦不烦", 5.0, synthetic=True)],
        {"id": "joy.share", "at": 1.0}) is None
    # 行为之后只有合成发言 → 仍然没有可判的真实回复。
    assert signals_mod.reply_after_behavior(
        [_text("合成", 5.0, origin="probe", synthetic=True)],
        {"id": "joy.share", "at": 1.0}) is None


def test_reply_after_behavior_polarity_and_missing_ts():
    positive = signals_mod.reply_after_behavior(
        [_text("谢谢你", 12.0, labels=[{"label": "gratitude", "intensity": 0.7}])],
        {"id": "joy.share", "at": 10.0})
    assert positive["polarity"] == 0.7
    assert positive["delay_s"] == 2.0

    neutral = signals_mod.reply_after_behavior(
        [_text("嗯", 15.0)], {"id": "joy.share", "at": 10.0})
    assert neutral["polarity"] == 0.0
    assert neutral["delay_s"] == 5.0

    # 两边缺 ts：不猜速度（delay_s=None），但仍是「本拍新到」的发言。
    no_ts = signals_mod.reply_after_behavior(
        [_text("嗯", 0.0)], {"id": "joy.share", "at": 10.0})
    assert no_ts["delay_s"] is None


# ── 2. judge_last_behavior ───────────────────────────────────────────
def test_judge_writes_bad_and_marks_judged_once():
    heart = _heart(last={"id": "joy.share", "at": 900.0, "judged": False})
    sig = {"reply_after_behavior": {"polarity": -0.8, "delay_s": 5.0}}
    result = repertoire.judge_last_behavior(heart, sig, now=1000.0)
    assert result["verdict"] == "bad"
    assert heart["behavior_ledger"]["joy.share"] == {
        "ok": 0, "bad": 1, "last_at": 1000.0}
    assert heart["last_behavior"]["judged"] is True
    # 同一条行为只记一次账。
    assert repertoire.judge_last_behavior(heart, sig, now=1010.0) is None
    assert heart["behavior_ledger"]["joy.share"]["bad"] == 1


def test_judge_positive_reply_is_ok():
    heart = _heart(last={"id": "joy.share", "at": 900.0})
    result = repertoire.judge_last_behavior(
        heart, {"reply_after_behavior": {"polarity": 0.6, "delay_s": 300.0}},
        now=1000.0)
    assert result["verdict"] == "ok"
    assert heart["behavior_ledger"]["joy.share"]["ok"] == 1
    assert heart["behavior_ledger"]["joy.share"]["bad"] == 0


def test_judge_neutral_reply_uses_reply_speed():
    fast = _heart(last={"id": "a", "at": 900.0})
    assert repertoire.judge_last_behavior(
        fast, {"reply_after_behavior": {"polarity": 0.0, "delay_s": 10.0}},
        now=1000.0)["verdict"] == "ok"
    slow = _heart(last={"id": "b", "at": 900.0})
    assert repertoire.judge_last_behavior(
        slow, {"reply_after_behavior": {"polarity": 0.0, "delay_s": 600.0}},
        now=1000.0)["verdict"] == "bad"
    # 没有情绪色彩、也不知道回得多快：不判（绝不用猜的）。
    unknown = _heart(last={"id": "c", "at": 900.0})
    assert repertoire.judge_last_behavior(
        unknown, {"reply_after_behavior": {"polarity": 0.0, "delay_s": None}},
        now=1000.0) is None
    assert unknown["behavior_ledger"] == {}


def test_judge_requires_reply_signal():
    heart = _heart(last={"id": "joy.share", "at": 900.0})
    assert repertoire.judge_last_behavior(heart, {}, now=1000.0) is None
    assert heart["behavior_ledger"] == {}
    assert heart["last_behavior"].get("judged") is not True


# ── 3. 账本因子 / 概率 ───────────────────────────────────────────────
def test_ledger_factor_formula_and_upper_cap():
    assert repertoire.ledger_factor({}, "joy.share") == 1.0
    heart = _heart(ledger={
        "bad1": {"ok": 0, "bad": 1},
        "bad3": {"ok": 0, "bad": 3},
        "ok3": {"ok": 3, "bad": 0},
        "big": {"ok": 50, "bad": 0},
    })
    assert abs(repertoire.ledger_factor(heart, "bad1") - 2 ** -0.5) < 1e-9
    assert abs(repertoire.ledger_factor(heart, "bad3") - 0.5) < 1e-9
    assert abs(repertoire.ledger_factor(heart, "ok3") - 2.0) < 1e-9
    assert repertoire.ledger_factor(heart, "big") == 2.0
    assert repertoire.ledger_factor(heart, "never") == 1.0


def test_probability_drops_after_bad_ledger():
    signals = {"mood": [0.0, 0.5], "user_active": True, "at_computer": True,
               "owner_state": "awake"}
    frame = _frame()
    baseline = repertoire.probability({}, frame, signals, {}, "joy.share")
    punished = repertoire.probability(
        _heart(ledger={"joy.share": {"ok": 0, "bad": 2}}),
        frame, signals, {}, "joy.share")
    assert punished < baseline, (punished, baseline)
    rewarded = repertoire.probability(
        _heart(ledger={"joy.share": {"ok": 2, "bad": 0}}),
        frame, signals, {}, "joy.share")
    assert rewarded > baseline


def test_pick_is_deterministic_with_ledger():
    heart = _heart(ledger={"joy.share": {"ok": 1, "bad": 2}})
    signals = {"mood": [0.0, 0.5], "user_active": True, "at_computer": True}
    first = repertoire.pick(heart, _frame(), signals, {}, random.Random(11))
    second = repertoire.pick(heart, _frame(), signals, {}, random.Random(11))
    assert first["id"] == second["id"]


# ── 4. 合成隔离 ──────────────────────────────────────────────────────
def test_synthetic_reply_never_reaches_ledger():
    heart = _heart(last={"id": "joy.share", "at": 900.0})
    events = [_event("你烦不烦", 1000.0,
                     labels=[{"label": "annoyance", "intensity": 0.9}],
                     origin="probe", synthetic=True)]
    sig = _signals(heart, events, now=1000.0)
    assert sig["reply_after_behavior"] is None
    assert repertoire.judge_last_behavior(heart, sig, now=1000.0) is None
    assert heart["behavior_ledger"] == {}


def test_override_origin_never_reaches_ledger():
    """/choose 注入的合成事件（宿主改成 origin=override）不算主人原话。"""
    heart = _heart(last={"id": "joy.share", "at": 900.0})
    events = [_event("你烦不烦", 1000.0,
                     labels=[{"label": "annoyance", "intensity": 0.9}],
                     origin="override")]
    sig = _signals(heart, events, now=1000.0)
    assert sig["reply_after_behavior"] is None
    assert repertoire.judge_last_behavior(heart, sig, now=1000.0) is None
    assert heart["behavior_ledger"] == {}


def test_synthetic_behavior_is_never_judged():
    """合成来源的行为主人没看见（[S11] 不出声），真人的回复不能给它记账。"""
    heart = _heart(last={"id": "joy.share", "at": 900.0, "synthetic": True})
    result = repertoire.judge_last_behavior(
        heart, {"reply_after_behavior": {"polarity": -0.9, "delay_s": 5.0}},
        now=1000.0)
    assert result is None
    assert heart["behavior_ledger"] == {}
    assert heart["last_behavior"].get("judged") is not True


# ── 5. heart_step [S6] 接线 ──────────────────────────────────────────
def test_heart_step_judges_then_picks_and_logs():
    heart = _heart(last={"id": "joy.share", "at": 900.0, "judged": False})
    events = [_event("你烦不烦", 960.0,
                     labels=[{"label": "annoyance", "intensity": 0.8}])]
    sig = _signals(heart, events, now=1000.0)
    heart, frame = heart_mod.heart_step(heart, sig, now=1000.0)
    assert heart["behavior_ledger"]["joy.share"]["bad"] == 1
    assert any("行为效果" in line for line in frame["inner"])
    # 新抽中的行为是新的实例（除非它恰好又是同一条，才会继承 judged）。
    last = heart["last_behavior"]
    same = (last["id"] == "joy.share" and last["episode_id"] == "ep1")
    assert last["judged"] is same
    assert isinstance(frame["behavior"].get("p"), float)
    assert 0.0 < frame["behavior"]["p"] <= 1.0


def test_heart_step_synthetic_tick_does_not_touch_ledger():
    heart = _heart(last={"id": "joy.share", "at": 900.0})
    events = [_event("你烦不烦", 960.0,
                     labels=[{"label": "annoyance", "intensity": 0.8}],
                     origin="probe", synthetic=True)]
    sig = _signals(heart, events, now=1000.0)
    heart, frame = heart_mod.heart_step(heart, sig, now=1000.0)
    assert heart["behavior_ledger"] == {}
    assert heart["last_behavior"].get("judged") in (False, None)
    assert not any("行为效果" in line for line in frame["inner"])


def test_step_carries_judged_when_same_behavior_repeats(monkeypatch):
    heart = _heart(last={"id": "joy.share", "episode_id": "ep1", "judged": True})
    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: dict(
                            repertoire.BEHAVIORS["joy.share"]))
    heart, frame = heart_mod.heart_step(
        heart, {"config": {}, "user_active": True, "at_computer": True,
                "mood": [0.2, 0.5]}, now=1000.0)
    assert heart["last_behavior"]["id"] == "joy.share"
    assert heart["last_behavior"]["judged"] is True
    # 换了行为就是新的一次，重新等主人回复。
    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: dict(
                            repertoire.BEHAVIORS["joy.do_for_him"]))
    heart, frame = heart_mod.heart_step(
        heart, {"config": {}, "user_active": True, "at_computer": True,
                "mood": [0.2, 0.5]}, now=1060.0)
    assert heart["last_behavior"]["id"] == "joy.do_for_him"
    assert heart["last_behavior"]["judged"] is False


def test_choice_tick_updates_ledger_from_real_reply():
    """整条宿主链路：choice_tick → build_signals → heart_step [S6] → 账本 +1。"""
    from engine import choice

    state = {"heart": _heart(last={"id": "joy.share", "at": 900.0,
                                   "judged": False})}
    percepts = {"events": [_event("你烦不烦", 960.0,
                                  labels=[{"label": "annoyance",
                                           "intensity": 0.8}])],
                "at_computer": True, "user_active": True}
    result = choice.choice_tick(state, percepts, now=1000.0)
    assert result["state"]["heart"]["behavior_ledger"]["joy.share"]["bad"] == 1
    assert any("行为效果" in line
               for line in result["heart_frame"].get("inner") or [])


def test_schema_keeps_ledger_and_judged():
    heart = normalize_heart({
        "behavior_ledger": {"joy.share": {"ok": 2, "bad": 1, "last_at": 5.0},
                            "dirty": "nope"},
        "last_behavior": {"id": "joy.share", "judged": True},
    })
    assert heart["behavior_ledger"] == {
        "joy.share": {"ok": 2, "bad": 1, "last_at": 5.0}}
    assert heart["last_behavior"]["judged"] is True
