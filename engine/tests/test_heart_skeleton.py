# -*- coding: utf-8 -*-
"""心流层骨架（H01）单测：schema / signals / step / choice 接线。"""
from __future__ import annotations

import copy
import json
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for p in (_PLUGIN, _ENGINE):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine import choice, heart as heart_mod  # noqa: E402

STATE_KEYS = {
    "schema", "v", "episodes", "arc", "beats", "thought_requests", "behavior_ledger",
    "last_behavior", "care_held", "care_break_at", "last_step_at",
}
FRAME_KEYS = {
    "schema", "dominant", "blend", "traits", "tier", "behavior", "shape",
    "suppress_initiative", "companion_hint", "evidence", "residue_requests",
    "specs", "thought_requests", "inner",
}


def perc(**overrides):
    base = {"user_active": True, "user_busy": False, "quiet_hours": False,
            "mood": None, "events": []}
    base.update(overrides)
    return base


def ev(event_type, text="", ts=1000.0, **extra):
    item = {"type": event_type, "text": text, "ts": ts}
    item.update(extra)
    return item


# ── 1. normalize_heart 形状 / 脏 episode 丢弃 ──────────────────────────
def test_normalize_heart_shape_and_dirty_episode():
    heart = heart_mod.normalize_heart(None)
    assert set(heart) == STATE_KEYS
    assert heart["schema"] == "her_heart.heart.v1"
    assert heart["v"] == 1
    assert heart["episodes"] == []
    assert heart["arc"]["tension"] == 0.0
    assert heart["last_behavior"] == {}
    assert heart["last_step_at"] == 0.0
    # 非法 emotion / 非法 phase → 整条丢弃
    dirty = heart_mod.normalize_heart({"episodes": [{"emotion": "bogus"}]})
    assert dirty["episodes"] == []
    assert heart_mod.normalize_heart({"episodes": [{"emotion": "anger"}]})["episodes"] == []
    assert heart_mod.normalize_heart({"episodes": "not-a-list"})["episodes"] == []


# ── 2. 7 条合法 episode → 6 条，按 intensity 降序 ──────────────────────
def test_episodes_capped_and_sorted():
    raw = [{"id": "e%d" % i, "emotion": "anger", "phase": "flare",
            "intensity": i / 10.0} for i in range(7)]
    episodes = heart_mod.normalize_heart({"episodes": raw})["episodes"]
    assert len(episodes) == 6
    values = [ep["intensity"] for ep in episodes]
    assert values == sorted(values, reverse=True)
    assert values[0] == pytest.approx(0.6)


# ── 3. rng_for：同 parts 同序列，不同 parts 不同 ────────────────────────
def test_rng_for_is_deterministic():
    a = heart_mod.rng_for("a", 1)
    b = heart_mod.rng_for("a", 1)
    c = heart_mod.rng_for("a", 2)
    assert a.random() == b.random()
    assert heart_mod.rng_for("a", 1).random() != c.random()


# ── 4. empty_frame 形状 ────────────────────────────────────────────────
def test_empty_frame_shape():
    frame = heart_mod.empty_frame()
    assert set(frame) == FRAME_KEYS
    assert frame["tier"] == "real"
    assert frame["suppress_initiative"] is False
    assert frame["inner"] == []


# ── 5. build_signals：四个「给后续片的接口」都能读到 ────────────────────
def test_build_signals_reads_future_interfaces():
    raw = {
        "heart_config": {"clingy": 0.6},
        "heart_thoughts": [{"req_id": "t1", "kind": "recall.chat", "ok": True}],
        "heart_beat_due": True,
        "heart_probe": {"active": True, "purge": False},
    }
    percepts = {"events": [ev("user_message", "对不起", origin="smoke")],
                "mood": (-0.2, 0.4)}
    sig = heart_mod.build_signals(percepts, raw, {}, 1000.0)
    assert sig["config"] == {"clingy": 0.6}
    assert sig["thought_results"][0]["req_id"] == "t1"
    assert sig["beat_due"] is True
    assert sig["probe"] == {"active": True, "purge": False}
    assert sig["synthetic_only"] is True
    # mood 只认原始 payload（旧约定 0..1 / 有符号两种写法），本用例没给 → None
    assert sig["mood"] is None


def test_build_signals_markers_optional():
    percepts = {"events": [ev("user_message", "对不起", origin="user_text")]}
    with_markers = heart_mod.build_signals(
        percepts, {}, {}, 1000.0,
        markers={"anger": ("对不起",), "other": (), "loyal": ()})
    assert with_markers["anger_point_hit"] is True
    assert with_markers["synthetic_only"] is False
    # 不传 markers：不抛异常，也不判生气点
    plain = heart_mod.build_signals(percepts, {}, {}, 1000.0)
    assert plain["anger_point_hit"] is False


def test_choice_passes_anger_markers_into_heart():
    out = choice.choice_tick(
        None, perc(events=[ev("user_message", "对不起", origin="user_text")]),
        now=1000.0)
    assert "signals: anger_point_hit=True" in out["heart_frame"]["inner"]


# ── 5b. mood 统一成有符号刻度 ───────────────────────────────────────────
def test_mood_uses_signed_valence():
    # 宿主给了 valence_signed：直接采用
    sig = heart_mod.build_signals(
        {}, {"mood": {"valence": 0.5, "valence_signed": 0.0, "arousal": 0.6}}, {}, 1.0)
    assert sig["mood"] == [0.0, 0.6]
    # 只有老约定 0..1：中性 0.5 → 0.0，高兴 0.9 → 0.8
    neutral = heart_mod.build_signals(
        {}, {"mood": {"valence": 0.5, "arousal": 0.5}}, {}, 1.0)
    assert neutral["mood"][0] == pytest.approx(0.0)
    happy = heart_mod.build_signals(
        {}, {"mood": {"valence": 0.9, "arousal": 0.8}}, {}, 1.0)
    assert happy["mood"][0] == pytest.approx(0.8)
    # 没有心情 → None
    assert heart_mod.build_signals({}, {}, {}, 1.0)["mood"] is None
    assert heart_mod.build_signals({}, {"mood": None}, {}, 1.0)["mood"] is None


# ── 5c. situation_category：真实快照 → build_card → 心层 ────────────────
REAL_SNAPSHOT = {
    "at": 1794000000.0,
    "parts": {"screen": {"ok": True, "windows": [
        {"app": "Code.exe", "title": "main.py - Visual Studio Code", "foreground": True},
    ]}},
    "errors": [],
}


def test_situation_category_from_real_snapshot():
    out = choice.choice_tick(
        None, {"at_computer": True, "events": [], "situation": REAL_SNAPSHOT},
        now=1000.0)
    assert "signals: situation_category=work" in out["heart_frame"]["inner"]


def test_situation_category_reads_card_or_injected_card():
    direct = heart_mod.build_signals({}, {}, {}, 1.0,
                                     situation_card={"app_category": "study"})
    assert direct["situation_category"] == "study"
    injected = heart_mod.build_signals(
        {"situation": {"app_category": "leisure"}}, {}, {}, 1.0)
    assert injected["situation_category"] == "leisure"


# ── 6. choice_tick 返回 heart_frame，heart 状态能存能取 ─────────────────
def test_choice_tick_persists_heart_state():
    out = choice.choice_tick(None, perc(), now=1000.0)
    assert "heart_frame" in out
    assert out["state"]["heart"]["last_step_at"] == 1000.0
    second = choice.choice_tick(out["state"], perc(), now=1060.0)
    assert "heart" in second["state"]
    assert second["state"]["heart"]["last_step_at"] == 1060.0


# ── 7. 旧行为逐字不变：三个 test_choice 用例的输入 ──────────────────────
OLD_CASES = [
    ({"tier": "mid"},
     perc(events=[ev("user_return"), ev("praise", "唱得真好"), ev("idle", "安静")]),
     1000.0),
    ({"tier": "mid", "whitelist": []},
     perc(events=[ev("payment_request"), ev("delete_request")]),
     1000.0),
    ({"tier": "mid"},
     perc(events=[ev("praise"), ev("idle")],
          mood={"valence": 0.9, "arousal": 0.8}),
     1000.0),
]


@pytest.mark.parametrize("state,perceptions,now", OLD_CASES)
def test_old_actions_unchanged(state, perceptions, now, monkeypatch):
    with_heart = choice.choice_tick(copy.deepcopy(state),
                                    copy.deepcopy(perceptions), now=now)
    monkeypatch.setattr(choice, "heart_mod", None)
    without_heart = choice.choice_tick(copy.deepcopy(state),
                                       copy.deepcopy(perceptions), now=now)

    def legacy(actions):
        # H07 起心层会在旧动作之后追加自己的候选（带 heart 来源标签）。这里的
        # 「逐字不变」只针对旧引擎产出的动作，心层自己那几条单独核对来源。
        return [action for action in actions
                if not isinstance(action.get("heart"), dict)]

    assert json.dumps(legacy(with_heart["actions"]), sort_keys=True,
                      ensure_ascii=False) == \
        json.dumps(legacy(without_heart["actions"]), sort_keys=True,
                   ensure_ascii=False)
    # 心层追加的每一条都必须带 episode_id / synthetic（H02 复审义务）。
    for action in with_heart["actions"]:
        tag = action.get("heart")
        if isinstance(tag, dict):
            assert tag.get("episode_id")
            assert isinstance(tag.get("synthetic"), bool)


# ── 8. 心层异常绝不拖垮选择主流程 ──────────────────────────────────────
def test_heart_failure_is_contained(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(heart_mod, "heart_step", boom)
    out = choice.choice_tick(None, perc(events=[ev("praise")]), now=1000.0)
    assert isinstance(out["actions"], list)
    assert any("心层异常" in line for line in out["heart_frame"]["inner"])


# ── 9. heart_step 不改入参 ─────────────────────────────────────────────
def test_heart_step_does_not_mutate_inputs():
    heart = {"episodes": [{"id": "e1", "emotion": "joy", "phase": "spark",
                           "intensity": 0.4}], "last_step_at": 1.0}
    signals = {"anger_point_hit": True, "user_texts": [{"text": "对不起"}]}
    heart_before = copy.deepcopy(heart)
    signals_before = copy.deepcopy(signals)
    new_heart, frame = heart_mod.heart_step(heart, signals, now=1000.0)
    assert heart == heart_before
    assert signals == signals_before
    assert new_heart is not heart
    assert frame["inner"]
