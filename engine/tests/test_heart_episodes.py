# -*- coding: utf-8 -*-
"""H04 情绪片段单测：生成 / 喂养 / 去重 / 半衰期 / 衰减 / 残留 / choice 接线。

覆盖 PLAN 第 5 节 H04：
1. ``APPRAISAL_RULES`` 结构合法，情绪都在 schema 枚举里；
2. ``half_life``：记仇度、感情类、下限三条规则；
3. ``appraise``：证据对不上 → anger + hurt；悔意 / 否定标签 → hurt/sadness；
   等待 → longing；打招呼 / 夸奖 / 关心 → joy；
4. 片段 id 非空且唯一；半衰期 ≥ 60 秒；方向 / 类别合法；
5. 同一句重复投递（同 event ts）只喂一次（结构去重）；不同 ts 才加强；
6. 状态型信号按时间桶去重，不会每拍无限加强；
7. 上限 6 条，超了挤掉最弱的一段；
8. ``decay``：按真实间隔衰减、跌破结束线移除、余温产出 residue；
9. synthetic 片段不产出 residue，purge 能清掉；
10. ``choice_tick`` 把 residue_requests 写成 doubts 条目（source=heart_residue）；
11. 真实 / 合成片段不合并：两种到达顺序下来源标记都不变，真实片段照常产出余温
    （H04 返工，AUDIT_H04 §3-a）。
"""
from __future__ import annotations

import copy
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for _p in (_PLUGIN, _ENGINE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine import choice  # noqa: E402
from engine.heart import episodes as episodes_mod  # noqa: E402
from engine.heart import heart_step  # noqa: E402
from engine.heart import build_signals  # noqa: E402
from engine.heart import schema  # noqa: E402


def perc(**overrides):
    base = {"user_active": True, "user_busy": False, "quiet_hours": False,
            "mood": None, "events": []}
    base.update(overrides)
    return base


def ev(event_type, text="", ts=1000.0, **extra):
    item = {"type": event_type, "text": text, "ts": ts, "origin": "user_text"}
    item.update(extra)
    return item


def text_item(text, *, ts=1000.0, event_type="user_message", labels=(), synthetic=False):
    return {"text": text, "ts": ts, "event_type": event_type,
            "labels": [{"label": name, "intensity": intensity}
                       for name, intensity in labels],
            "origin": "user_text", "synthetic": synthetic}


def sig(**overrides):
    base = {"user_texts": [], "now": 1000.0, "at_computer": True,
            "gap_seconds": 0.0, "config": {}}
    base.update(overrides)
    return base


# ── 1. 规则表结构 ─────────────────────────────────────────────────────
def test_appraisal_rules_shape():
    assert episodes_mod.APPRAISAL_RULES
    for rule, rows in episodes_mod.APPRAISAL_RULES.items():
        assert rows, rule
        for emotion, cause, target, kind, base, evidence in rows:
            assert emotion in schema.EMOTIONS, (rule, emotion)
            assert isinstance(cause, str) and cause.strip(), rule
            assert target in schema.TARGETS, (rule, target)
            assert kind in schema.KINDS, (rule, kind)
            assert 0.0 < float(base) <= 1.0, (rule, base)
            assert isinstance(evidence, str) and evidence.strip(), rule


# ── 2. half_life ──────────────────────────────────────────────────────
def test_half_life_rules():
    low = episodes_mod.half_life("anger", {"grudge": 0.0}, "other")
    high = episodes_mod.half_life("anger", {"grudge": 1.0}, "other")
    assert high > low
    emotional = episodes_mod.half_life("anger", {"grudge": 0.5}, "emotional")
    other = episodes_mod.half_life("anger", {"grudge": 0.5}, "other")
    assert emotional > other
    # 再陌生 / 再短命的情绪也有下限
    assert episodes_mod.half_life("joy", {"grudge": 0.0}, "other") >= schema.MIN_HALF_LIFE_S
    assert episodes_mod.half_life("bogus", None, None) >= schema.MIN_HALF_LIFE_S


# ── 3. appraise 生成 ──────────────────────────────────────────────────
def test_appraise_evidence_mismatch_creates_anger_and_hurt():
    heart = schema.normalize_heart(None)
    inner = episodes_mod.appraise(
        heart, sig(evidence_match="mismatch"), {"grudge": 0.5}, 1000.0)
    emotions = sorted(ep["emotion"] for ep in heart["episodes"])
    assert emotions == ["anger", "hurt"]
    assert all(ep["kind"] == "emotional" for ep in heart["episodes"])
    assert all(ep["phase"] == "spark" for ep in heart["episodes"])
    assert all(ep["born_at"] == 1000.0 for ep in heart["episodes"])
    assert all(ep["half_life_s"] >= schema.MIN_HALF_LIFE_S for ep in heart["episodes"])
    assert all(ep["synthetic"] is False for ep in heart["episodes"])
    assert any("新起一段anger" in line for line in inner)


def test_appraise_event_rules():
    heart = schema.normalize_heart(None)
    signals = sig(user_texts=[
        text_item("难听死了", ts=1000.0, event_type="critique"),
        text_item("你好烦", ts=1001.0, labels=(("annoyance", 0.65),)),
        text_item("我回来了", ts=1002.0, event_type="user_greet"),
        text_item("唱得真好", ts=1003.0, event_type="praise"),
        text_item("你要多喝水", ts=1004.0, event_type="care"),
    ])
    episodes_mod.appraise(heart, signals, {}, 1010.0)
    emotions = {ep["emotion"] for ep in heart["episodes"]}
    assert {"hurt", "sadness", "joy"} <= emotions
    causes = " ".join(ep["cause"] for ep in heart["episodes"])
    assert "难受" in causes and "回来了" in causes and "夸我" in causes


def test_appraise_state_rules():
    heart = schema.normalize_heart(None)
    signals = sig(pending_ask={"action": "music.play", "minutes_waiting": 3.0},
                  gap_seconds=episodes_mod.LONG_GAP_S + 1, at_computer=True,
                  loyal_hit=True)
    episodes_mod.appraise(heart, signals, {}, 5000.0)
    emotions = sorted(ep["emotion"] for ep in heart["episodes"])
    assert emotions.count("longing") == 2  # 等回应 + 好久没理我（不同起因）
    assert "joy" in emotions
    topics = " ".join(ep["cause"] for ep in heart["episodes"])
    assert "music.play" in topics


def test_appraise_ids_unique_and_non_empty():
    heart = schema.normalize_heart(None)
    signals = sig(evidence_match="mismatch",
                  other_mention="小美",
                  user_texts=[text_item("难听死了", ts=1000.0, event_type="critique")])
    episodes_mod.appraise(heart, signals, {}, 1000.0)
    ids = [ep["id"] for ep in heart["episodes"]]
    assert len(ids) == len(heart["episodes"]) >= 4
    assert all(ids)
    assert len(set(ids)) == len(ids)


# ── 4. 喂养 / 去重 ────────────────────────────────────────────────────
def test_same_event_ts_feeds_once():
    heart = schema.normalize_heart(None)
    item = text_item("难听死了", ts=2000.0, event_type="critique")
    episodes_mod.appraise(heart, sig(user_texts=[item]), {}, 2000.0)
    first = heart["episodes"][0]["intensity"]
    evidence_before = list(heart["episodes"][0]["evidence"])
    # 同一条消息被下一个 tick 重复投递：不加强度、不追加证据
    episodes_mod.appraise(heart, sig(user_texts=[dict(item)]), {}, 2060.0)
    assert heart["episodes"][0]["intensity"] == first
    assert heart["episodes"][0]["evidence"] == evidence_before
    # 新一句（新 ts）才加强，并且还是同一段情绪（同 emotion + cause）
    episodes_mod.appraise(
        heart, sig(user_texts=[text_item("真难听", ts=2120.0, event_type="critique")]), {}, 2120.0)
    assert len(heart["episodes"]) == 1
    assert heart["episodes"][0]["intensity"] > first


def test_state_signal_feeds_once_per_bucket():
    heart = schema.normalize_heart(None)
    signals = sig(pending_ask={"action": "speak.ask", "minutes_waiting": 1.0})
    episodes_mod.appraise(heart, signals, {}, 10_000.0)
    first = heart["episodes"][0]["intensity"]
    for offset in (10, 20, 30):  # 同一个 600 秒桶里反复出现
        episodes_mod.appraise(heart, signals, {}, 10_000.0 + offset)
    assert heart["episodes"][0]["intensity"] == first
    # 进了下一个桶才再喂一次
    episodes_mod.appraise(heart, signals, {}, 10_000.0 + 700.0)
    assert heart["episodes"][0]["intensity"] > first


def test_synthetic_then_real_keeps_real_episode_and_residue():
    """合成先、真实后：两段各归各，真实那段不被标成合成，照常产出余温。"""
    heart = schema.normalize_heart(None)
    synthetic = text_item("难听死了", ts=1000.0, event_type="critique", synthetic=True)
    real = text_item("难听死了", ts=1100.0, event_type="critique")
    episodes_mod.appraise(heart, sig(user_texts=[synthetic]), {}, 1000.0)
    episodes_mod.appraise(heart, sig(user_texts=[real]), {}, 1100.0)
    assert len(heart["episodes"]) == 2
    by_source = {bool(ep["synthetic"]): ep for ep in heart["episodes"]}
    assert set(by_source) == {True, False}
    real_ep = by_source[False]
    # 合成的那条没有把真实片段喂大，也没有改它的来源标记
    assert real_ep["intensity"] == pytest.approx(0.45)
    assert real_ep["evidence"] == ["chat@1100.000|chat:难听死了"]
    # 衰减结束后只有真实那段写余温；合成那段直接丢
    heart["last_step_at"] = 1100.0
    requests = episodes_mod.decay(heart, 1100.0 + 40 * 24 * 3600.0)
    assert heart["episodes"] == []
    assert [request["episode_id"] for request in requests] == [real_ep["id"]]
    assert requests[0]["topic"] == "他说的话让我难受"
    assert requests[0]["degree_step"] > 0


def test_real_then_synthetic_never_marks_real_as_synthetic():
    """真实先、合成后：合成证据另起一段，真实片段始终 synthetic=False 且留余温。"""
    heart = schema.normalize_heart(None)
    real = text_item("难听死了", ts=1000.0, event_type="critique")
    synthetic = text_item("难听死了", ts=1100.0, event_type="critique", synthetic=True)
    episodes_mod.appraise(heart, sig(user_texts=[real]), {}, 1000.0)
    episodes_mod.appraise(heart, sig(user_texts=[synthetic]), {}, 1100.0)
    assert len(heart["episodes"]) == 2
    real_eps = [ep for ep in heart["episodes"] if not ep["synthetic"]]
    assert len(real_eps) == 1
    real_ep = real_eps[0]
    assert real_ep["intensity"] == pytest.approx(0.45)
    assert all(ep["synthetic"] is True for ep in heart["episodes"] if ep is not real_ep)
    heart["last_step_at"] = 1100.0
    requests = episodes_mod.decay(heart, 1100.0 + 40 * 24 * 3600.0)
    assert [request["episode_id"] for request in requests] == [real_ep["id"]]


def test_appraise_caps_at_six_and_drops_weakest():
    heart = schema.normalize_heart(None)
    for i, emotion in enumerate(("joy", "sadness", "longing", "worry", "jealousy", "hurt")):
        episodes_mod.appraise(
            heart,
            sig(user_texts=[text_item("消息 %d" % i, ts=1000.0 + i,
                                      event_type="critique" if emotion == "hurt" else "praise")]),
            {}, 1000.0 + i)
    # 上面不同夸奖会归并成同一段，直接塞满 6 条再测上限
    heart["episodes"] = [{
        "id": "seed_%d" % i, "emotion": "worry", "cause": "旧事 %d" % i,
        "target": "owner", "kind": "other", "evidence": [], "intensity": 0.1 * (i + 1),
        "peak": 0.1 * (i + 1), "phase": "spark", "born_at": 900.0,
        "last_fed_at": 900.0, "phase_since": 900.0, "half_life_s": 3600.0,
        "residue": 0.1, "synthetic": False,
    } for i in range(schema.MAX_EPISODES)]
    episodes_mod.appraise(heart, sig(evidence_match="mismatch"), {}, 2000.0)
    assert len(heart["episodes"]) <= schema.MAX_EPISODES
    causes = [ep["id"] for ep in heart["episodes"]]
    assert "seed_0" not in causes  # 最弱的一段被挤掉


# ── 5. 衰减 / 残留 ────────────────────────────────────────────────────
def _seed_anger(intensity=0.6, synthetic=False):
    heart = schema.normalize_heart(None)
    heart["episodes"] = [{
        "id": "ep_x", "emotion": "anger", "cause": "他说的和看到的对不上",
        "target": "owner", "kind": "emotional",
        "evidence": ["signal@x|timeline"], "intensity": intensity, "peak": 0.8,
        "phase": "spark", "born_at": 1000.0, "last_fed_at": 1000.0,
        "phase_since": 1000.0, "half_life_s": 3600.0, "residue": 0.2,
        "synthetic": synthetic,
    }]
    heart["last_step_at"] = 1000.0
    return heart


def test_decay_reduces_by_interval():
    heart = _seed_anger(0.8)
    requests = episodes_mod.decay(heart, 1000.0 + 3600.0)  # 恰好一个半衰期
    assert requests == []
    assert heart["episodes"][0]["intensity"] == pytest.approx(0.4, abs=1e-3)


def test_decay_removes_and_emits_residue():
    heart = _seed_anger(0.06)
    requests = episodes_mod.decay(heart, 1000.0 + 24 * 3600.0)
    assert heart["episodes"] == []
    assert len(requests) == 1
    request = requests[0]
    assert request["kind"] == "emotional"
    assert request["topic"] == "他说的和看到的对不上"
    assert request["degree_step"] == pytest.approx(0.2)
    assert request["episode_id"] == "ep_x"


def test_decay_synthetic_never_leaves_residue():
    heart = _seed_anger(0.06, synthetic=True)
    requests = episodes_mod.decay(heart, 1000.0 + 24 * 3600.0)
    assert heart["episodes"] == []
    assert requests == []


def test_decay_joy_leaves_no_residue():
    heart = _seed_anger(0.06)
    heart["episodes"][0]["emotion"] = "joy"
    requests = episodes_mod.decay(heart, 1000.0 + 24 * 3600.0)
    assert requests == []


def test_decay_skips_newborn_and_freshly_fed():
    heart = _seed_anger(0.6)
    heart["episodes"][0]["born_at"] = 2000.0  # 本拍新生
    heart["episodes"][0]["last_fed_at"] = 1000.0
    episodes_mod.decay(heart, 2000.0)
    assert heart["episodes"][0]["intensity"] == 0.6


# ── 6. step / choice 接线 ─────────────────────────────────────────────
def test_heart_step_sets_dominant_and_blend():
    signals = build_signals(
        {"events": [ev("critique", "难听死了", ts=1000.0)]}, {}, {}, 1000.0)
    heart, frame = heart_step(None, signals, now=1000.0)
    assert frame["dominant"]["emotion"] == "hurt"
    assert frame["dominant"]["episode_id"] == heart["episodes"][0]["id"]
    assert [item["emotion"] for item in frame["blend"]] == ["hurt"]


def test_choice_tick_applies_residue_to_doubts():
    first = choice.choice_tick(
        None, perc(events=[ev("critique", "难听死了", ts=1000.0)]), now=1000.0)
    state = first["state"]
    assert state["heart"]["episodes"]
    # 很久以后再一拍：片段自然淡完，余温写进 doubts
    second = choice.choice_tick(state, perc(), now=1000.0 + 40 * 24 * 3600.0)
    doubts = second["state"]["doubts"]
    residue = [item for item in doubts if "难受" in str(item.get("topic") or "")]
    assert residue, doubts
    assert residue[0]["kind"] == "emotional"
    assert residue[0]["degree"] > 0
    # suspicion 是 doubts 的聚合值，必须跟着动
    assert second["state"]["suspicion"] == pytest.approx(
        choice.doubts_mod.aggregate(doubts))


def test_choice_tick_synthetic_episode_marked_and_purged():
    out = choice.choice_tick(
        None,
        {"heart_probe": {"active": True, "purge": False,
                         "user_texts": [{"text": "难听死了", "ts": 500.0}]},
         "events": []},
        now=1000.0)
    # 探针条目 event_type=probe，没有规则命中 → 不生成片段（不猜测）
    assert out["state"]["heart"]["episodes"] == []
    # 直接构造合成片段：purge 必须清掉
    state = out["state"]
    state["heart"]["episodes"] = [_seed_anger(0.6, synthetic=True)["episodes"][0]]
    purged = choice.choice_tick(
        state, {"heart_probe": {"active": True, "purge": True}}, now=1060.0)
    assert purged["state"]["heart"]["episodes"] == []
