# -*- coding: utf-8 -*-
"""因果来由层单测：重要性累积 / 反思触发 / 证据链 / 三因子检索 / 接入 choice 与出口。

纯标准库 + 固定时间戳：不读真实时间、不联网、不依赖插件运行时。
"""

import json
import os
import sys
from pathlib import Path

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from causal_memory import (  # noqa: E402
    CausalMemory, importance_breakdown, normalize_dict_floats, retrieve, score_importance,
)
from choice import _normalize_perceptions, _score, choice_tick  # noqa: E402
from outlet import build_pushes, intent_note  # noqa: E402

NOW = 1000.0

LEGACY_GREET = (
    "【插件内部参考：不是主人说的话，也不是台词，不要照读；"
    "这是一条后台状态提示，主人并没有开口】\n"
    "她此刻想做的事：打个招呼。\n"
    "如果此刻合适，就用你自己一贯的语气对主人开口，一句话就够；"
    "如果主人正忙或者不想说话，就保持安静。\n"
    "不要提到插件、系统、后台提示，也不要解释这段话。"
)

PRAISE = {"type": "praise", "text": "主人夸我唱歌好听"}
CRITIQUE = {"type": "critique", "text": "主人说我唱歌难听"}


def _node(node_id, text, importance, last):
    return {
        "node_id": node_id,
        "kind": "event",
        "text": text,
        "importance": importance,
        "last_accessed": last,
        "created_at": last,
        "evidence": [],
        "keywords": [],
    }


# ---- 1. 重要性累积 ----------------------------------------------------------

def test_importance_accumulates_until_threshold():
    store = CausalMemory(threshold=10.0)
    first = store.add_event(PRAISE, now=NOW)
    assert first is not None
    assert store.trigger_curr == 10.0 - score_importance("praise", PRAISE["text"])
    assert store.ele_count == 1

    store.add_event(CRITIQUE, now=NOW + 1)
    assert store.trigger_curr < 0
    assert store.ele_count == 2


def test_importance_heuristic_uses_type_and_keywords():
    # 类型基准（praise=6）+ 关键词（唱/歌/好听/夸，封顶 +3）
    assert score_importance("praise", "主人夸我唱歌好听") == 9
    # 同一句话换成低权重类型会降分
    assert score_importance("user_message", "主人夸我唱歌好听") == 6
    # 关键词封顶，不无限加分
    assert score_importance("praise", "夸夸夸唱唱唱好听好听") <= 10
    # 心境极端时 +1，但仍在 1..10（valence 是 -1..1，|v|≥0.45 才加分）
    assert score_importance("praise", "主人夸我唱歌好听", {"valence": 0.9}) == 10
    assert score_importance("praise", "主人夸我唱歌好听", {"valence": -0.5}) == 10
    # 中性 / 轻微情绪不加分
    assert score_importance("praise", "主人夸我唱歌好听", {"valence": 0.0}) == 9
    assert score_importance("praise", "主人夸我唱歌好听", {"valence": 0.2}) == 9


def test_importance_breakdown_matches_score():
    for kind, text, mood in (
        ("praise", "主人夸我唱歌好听", None),
        ("praise", "主人夸我唱歌好听", {"valence": -0.5}),
        ("user_message", "普通一句话", None),
    ):
        parts = importance_breakdown(kind, text, mood)
        assert parts["total"] == score_importance(kind, text, mood)


# ---- 2. 反思触发：过阈值才反思 ----------------------------------------------

def test_reflection_fires_only_over_threshold():
    store = CausalMemory(threshold=10.0)
    out = store.update([PRAISE], now=NOW)
    assert out["reflections"] == [] and out["trigger"]["fired"] is False

    out = store.update([CRITIQUE], now=NOW + 1)
    assert out["trigger"]["fired"] is True
    assert len(out["reflections"]) >= 1
    # 触发后计数归位，不会连续每 tick 都反思
    assert out["trigger"]["curr"] == 10.0


def test_same_event_replayed_is_deduped():
    store = CausalMemory(threshold=10.0)
    store.update([PRAISE], now=NOW)
    out = store.update([PRAISE], now=NOW + 5)
    assert out["added"] == []
    assert len(store.nodes) == 1


# ---- 3. 证据链完整 ----------------------------------------------------------

def test_reflection_has_complete_evidence_chain():
    store = CausalMemory(threshold=10.0)
    store.add_event(PRAISE, now=NOW)
    store.add_event(CRITIQUE, now=NOW + 1)
    thoughts = store.make_reflections(now=NOW + 2)
    assert thoughts

    thought = thoughts[0]
    assert thought["text"].startswith("因为")
    assert "所以" in thought["text"]
    assert thought["evidence"], "反思必须带证据节点 id"
    ids = {node["node_id"] for node in store.event_nodes()}
    assert set(thought["evidence"]).issubset(ids)

    stored = [n for n in store.nodes if n["kind"] == "thought"][0]
    assert stored["evidence"] == thought["evidence"]
    # 证据里应包含优先级最高的事件（夸唱歌这条）
    assert store.nodes[0]["node_id"] in thought["evidence"]


def test_reflection_template_points_to_practice():
    store = CausalMemory(threshold=10.0)
    store.add_event(PRAISE, now=NOW)
    store.add_event(CRITIQUE, now=NOW + 1)
    thought = store.make_reflections(now=NOW + 2)[0]
    # ★本项目自拟模板：证据文本 + 动作说法 → 「因为…，所以想练一会儿歌」
    assert thought["text"] == "因为主人夸我唱歌好听，所以想练一会儿歌"
    assert thought["action"] == "music.practice"


# ---- 4. 三因子检索（时近 × 重要 × 相关） ------------------------------------

def test_normalize_dict_floats_zero_range_fills_midpoint():
    assert normalize_dict_floats({"a": 3.0, "b": 3.0}, 0.0, 1.0) == {"a": 0.5, "b": 0.5}


def test_retrieve_orders_by_recency_when_other_factors_tie():
    old = _node("a", "无关的事", 3, NOW)
    new = _node("b", "无关的事", 3, NOW + 10)
    ranked = retrieve([old, new], "无关的事", n=2)
    assert [node["node_id"] for node in ranked] == ["b", "a"]


def test_retrieve_orders_by_importance_when_other_factors_tie():
    low = _node("a", "唱歌", 2, NOW)
    high = _node("b", "唱歌", 9, NOW)
    ranked = retrieve([low, high], "唱歌", n=2)
    assert [node["node_id"] for node in ranked] == ["b", "a"]


def test_retrieve_orders_by_relevance_when_other_factors_tie():
    off_topic = _node("a", "吃饭", 3, NOW)
    on_topic = _node("b", "唱歌", 3, NOW)
    ranked = retrieve([off_topic, on_topic], "唱歌", n=2)
    assert [node["node_id"] for node in ranked] == ["b", "a"]


# ---- 5. 因果候选进入 choice：动作出现、分数抬高 ------------------------------

def test_causal_candidate_enters_choice_with_cause_and_score():
    perceptions = {
        "user_active": True,
        "user_busy": False,
        "quiet_hours": False,
        "mood": None,
        "events": [],
        "causal": {
            "priors": {"music.practice": 0.20},
            "candidates": [{
                "action": "music.practice",
                "strength": 0.48,
                "reason": "因果反思：因为主人夸我唱歌好听，所以想练一会儿歌",
                "cause": "因为主人夸我唱歌好听，所以想练一会儿歌",
            }],
        },
    }
    result = choice_tick(None, perceptions, now=NOW)
    actions = [a for a in result["actions"] if a["action"] == "music.practice"]
    assert len(actions) == 1
    assert actions[0]["cause"] == "因为主人夸我唱歌好听，所以想练一会儿歌"
    # 0.48（候选强度）+ 0.5*0.20（先验，封顶 0.10）= 0.58
    assert "score=0.580" in actions[0]["reason"]

    without = choice_tick(None, dict(perceptions, causal=None), now=NOW)
    assert not [a for a in without["actions"] if a["action"] == "music.practice"]


def test_causal_boost_is_add_only_and_capped_at_010():
    state = {"ledger": {}, "rejects": {}, "pending_asks": {}}
    intent = {"action": "music.practice", "strength": 0.20}
    base = _score(intent, None, state)
    boosted = _score(intent, None, state, None, None, {"priors": {"music.practice": 0.20}})
    huge = _score(intent, None, state, None, None, {"priors": {"music.practice": 0.90}})
    assert round(boosted - base, 6) == 0.10
    assert round(huge - base, 6) == 0.10  # 再大也不超过 0.10
    assert _score(intent, None, state, None, None, {"priors": {}}) == base


def test_causal_candidate_does_not_break_realtime_event_priority():
    # 实时事件（praise→music.practice，0.60）与因果候选并存时，事件仍是来源；
    # 因果只加 0.10，不吞掉原有 strength。
    perceptions = {
        "user_active": True, "user_busy": False, "quiet_hours": False,
        "mood": None, "events": [PRAISE],
        "causal": {"priors": {"music.practice": 0.20}, "candidates": []},
    }
    result = choice_tick(None, perceptions, now=NOW)
    action = [a for a in result["actions"] if a["action"] == "music.practice"][0]
    assert "事件 praise 触发" in action["reason"]
    assert "score=0.700" in action["reason"]  # 0.60 + 0.10


def test_active_candidates_requires_context_overlap():
    store = CausalMemory(threshold=10.0)
    store.add_event(PRAISE, now=NOW)
    store.add_event(CRITIQUE, now=NOW + 1)
    store.make_reflections(now=NOW + 2)
    assert store.active_candidates("唱歌", now=NOW + 3)
    assert store.active_candidates("今天天气怎么样", now=NOW + 4) == []


# ---- 6. 出口：有来由才多一行，没有则逐字不变 ---------------------------------

def test_intent_note_without_cause_is_byte_identical():
    assert intent_note("speak.greet", "", asking=False) == LEGACY_GREET
    assert intent_note("speak.greet", "", asking=False, mood=None, cause="") == LEGACY_GREET


def test_intent_note_with_cause_appends_provenance_line():
    text = intent_note(
        "speak.greet", "", asking=False,
        cause="因为主人夸我唱歌好听，所以想练一会儿歌",
    )
    assert "【来由】想起：因为主人夸我唱歌好听，所以想练一会儿歌\n" in text
    assert text.startswith(LEGACY_GREET.split("她此刻想做的事")[0])
    assert text.endswith("不要提到插件、系统、后台提示，也不要解释这段话。")


def test_build_pushes_passes_cause_and_keeps_legacy_without_it():
    plans = build_pushes([{"type": "do", "action": "speak.greet"}])
    assert plans[0]["kwargs"]["parts"][0]["text"] == LEGACY_GREET

    plans = build_pushes([{
        "type": "do", "action": "speak.greet",
        "cause": "因为主人夸我唱歌好听，所以想跟你说说话",
    }])
    text = plans[0]["kwargs"]["parts"][0]["text"]
    assert "【来由】想起：因为主人夸我唱歌好听，所以想跟你说说话" in text


def test_no_causal_perceptions_leave_choice_output_unchanged():
    perceptions = {
        "user_active": True, "user_busy": False, "quiet_hours": False,
        "mood": None, "events": [PRAISE],
    }
    result = choice_tick(None, perceptions, now=NOW)
    assert all("cause" not in action for action in result["actions"])
    assert all("cause" not in intent for intent in result["state"]["intents"])
    assert _normalize_perceptions(perceptions)["causal"] == {"priors": {}, "candidates": []}


# ---- 7. 持久化只写 causal_memory.json，不碰宿主记忆 --------------------------

def test_persistence_roundtrip_writes_only_own_file(tmp_path):
    path = tmp_path / "causal_memory.json"
    store = CausalMemory.load(str(path), threshold=10.0)
    out = store.update([PRAISE, CRITIQUE], now=NOW)
    assert out["trigger"]["fired"] is True
    assert path.exists()

    reloaded = CausalMemory.load(str(path), threshold=10.0)
    assert len(reloaded.nodes) == len(store.nodes)
    assert reloaded.trigger_curr == store.trigger_curr

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["schema"] == "her_heart.causal.v1"
    assert {p.name for p in tmp_path.iterdir()} == {"causal_memory.json"}


def test_causal_module_never_touches_host_memory():
    source = Path(_ENGINE_DIR, "causal_memory.py").read_text(encoding="utf-8")
    for token in ("query_memory", "get_recent_history", "/get_persona/", "urllib", "requests"):
        assert token not in source
