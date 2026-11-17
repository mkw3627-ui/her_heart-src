# -*- coding: utf-8 -*-
"""H10 话语形态·多拍单测：形态规则 / 拍队列 / 到点补拍 / 插话作废 / 来源复查 / 出口例外。

覆盖 PLAN 5 H10：
1. 形态表新增 burst（2~4 拍）/ retract（2 拍）/ afterthought（1 拍延后），
   ``beat_plan`` 只吃传入的 ``rng``，同种子同结果；
2. 第一拍照常出，其余拍写进 ``heart["beats"]``，``due_at`` 由形态规则给出；
3. ``afterthought`` 这一拍先不说，唯一那一拍排进队列；
4. 主人一插话，剩余拍全部作废（写 inner）；
5. 每一拍发出前按 ``beat.synthetic`` / ``beat.episode_id`` 再查一次来源，
   合成 / 来源片段已不在 → 不外显（H02 复审义务）；
6. ``choice`` 在 ``heart_beat_due`` 时只发一拍（``speak.heart`` 带 beat 信息）；
7. 出口计划带 ``heart``；宿主 ``_deliver`` 的结构例外只看
   同形态下一拍 + 聊天里多了她的发言 + 主人没插话；别的形态 / 主人插话不放行；
8. ``MAX_VOICE_PER_TICK`` 仍是 1（每拍最多一句）。

全部用例只在内存里跑 ``heart_step`` / ``choice_tick`` / ``_deliver``，
不连宿主、不放歌、不发消息。
"""
from __future__ import annotations

import os
import random
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for p in (_PLUGIN, _ENGINE):
    if p not in sys.path:
        sys.path.insert(0, p)

import choice_runtime  # noqa: E402
from engine import choice, outlet  # noqa: E402
from engine import heart as heart_mod  # noqa: E402
from engine.heart import repertoire, shape  # noqa: E402
from engine.heart import step as step_mod  # noqa: E402

from test_heart_host_wiring import _bare_host, _plugin_class  # noqa: E402

BEHAVIOR = dict(repertoire.BEHAVIORS["joy.share"])


def _heart(ep_id="ep1", synthetic=False):
    return {
        "episodes": [{
            "id": ep_id, "emotion": "joy", "phase": "flare",
            "intensity": 0.7, "peak": 0.7, "born_at": 900.0,
            "last_fed_at": 900.0, "phase_since": 900.0,
            "half_life_s": 86400.0, "synthetic": synthetic,
        }],
        "last_step_at": 900.0,
    }


def _signals(**extra):
    base = {"config": {}, "user_active": True, "at_computer": True,
            "mood": [0.2, 0.6]}
    base.update(extra)
    return base


def _force(monkeypatch, shape_id, *, total, defer_first=False, gaps=(5.0, 12.0)):
    """固定形态与拍数；行为谱固定成 joy.share（speak 家族）。"""
    entry = dict(shape.SHAPES[shape_id])
    entry["beats"] = total
    first_index = 1 if defer_first else 2
    rows = [{"index": index, "due_in": gap,
             "instruction": "第 %d 拍" % index}
            for index, gap in zip(range(first_index, total + 1), gaps)]
    entry["plan"] = {"total": total, "defer_first": defer_first, "beats": rows}
    monkeypatch.setattr(step_mod.shape_mod, "select_with_notes",
                        lambda *args, **kwargs: (dict(entry), []))
    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: dict(BEHAVIOR))


def _beat(index=2, *, episode_id="ep1", synthetic=False, due_at=1000.0,
          shape_id="burst", total=3):
    return {
        "id": "%s:%s:%d" % (shape_id, episode_id, index),
        "shape_id": shape_id,
        "index": index,
        "total": total,
        "instruction": "补第 %d 拍" % index,
        "episode_id": episode_id,
        "synthetic": synthetic,
        "outward": True,
        "behavior": dict(BEHAVIOR),
        "strength": 0.8,
        "reason": "话还没说完",
        "created_at": due_at - 5.0,
        "due_at": due_at,
    }


# ── 1. 形态规则：拍数 / 延后 / 确定性 ────────────────────────────────
def test_multi_beat_shape_families_are_well_formed():
    assert shape.SHAPES["retract"]["beats"] == 2
    assert shape.SHAPES["afterthought"]["schedule"]["defer_first"] is True
    burst = shape.SHAPES["burst"]["schedule"]
    assert (burst["min_beats"], burst["max_beats"]) == (2, 4)
    # burst 需要 outpour 档位：gentle 拿不到。
    assert "outpour" in shape.SHAPES["burst"]["needs"]
    for shape_id in ("burst", "retract", "afterthought"):
        plan = shape.beat_plan(shape.SHAPES[shape_id], random.Random(7))
        assert plan["total"] >= 1
        for row in plan["beats"]:
            assert row["due_in"] > 0
            assert str(row["instruction"]).strip()


def test_beat_plan_is_deterministic_and_ordered():
    first = shape.beat_plan(shape.SHAPES["burst"], random.Random(11))
    second = shape.beat_plan(shape.SHAPES["burst"], random.Random(11))
    assert first == second
    assert 2 <= first["total"] <= 4
    assert [row["index"] for row in first["beats"]] == list(
        range(2, first["total"] + 1))
    due = [row["due_in"] for row in first["beats"]]
    assert due == sorted(due)
    after = shape.beat_plan(shape.SHAPES["afterthought"], random.Random(3))
    assert after["defer_first"] is True
    assert [row["index"] for row in after["beats"]] == [1]


# ── 2. step：第一拍现在说，其余拍排队 ────────────────────────────────
def test_burst_first_beat_now_rest_queued(monkeypatch):
    _force(monkeypatch, "burst", total=3, gaps=(5.0, 12.0))
    heart, frame = heart_mod.heart_step(_heart(), _signals(), now=1000.0)
    assert len(frame["specs"]) == 1
    spec = frame["specs"][0]
    assert spec["action"] == "speak.heart"
    assert spec["heart"]["shape"]["beats"] == 3
    assert frame["shape"]["id"] == "burst"
    beats = heart["beats"]
    assert [beat["index"] for beat in beats] == [2, 3]
    assert [beat["due_at"] for beat in beats] == [1005.0, 1012.0]
    assert all(beat["episode_id"] == "ep1" for beat in beats)
    assert all(beat["synthetic"] is False for beat in beats)


def test_retract_queues_one_take_back_beat(monkeypatch):
    _force(monkeypatch, "retract", total=2, gaps=(10.0,))
    heart, frame = heart_mod.heart_step(_heart(), _signals(), now=1000.0)
    assert frame["shape"]["id"] == "retract"
    assert len(heart["beats"]) == 1
    assert heart["beats"][0]["index"] == 2
    assert "收回" in shape.beat_instruction("retract", 2)


def test_afterthought_defers_single_beat(monkeypatch):
    _force(monkeypatch, "afterthought", total=1, defer_first=True, gaps=(60.0,))
    heart, frame = heart_mod.heart_step(_heart(), _signals(), now=1000.0)
    assert frame["shape"]["id"] == "afterthought"
    assert frame["specs"] == []          # 这一拍先不说
    assert len(heart["beats"]) == 1
    assert heart["beats"][0]["index"] == 1
    assert heart["beats"][0]["due_at"] == 1060.0
    assert any("延后" in line for line in frame["inner"])


# ── 3. 主人插话：剩余拍全部作废 ──────────────────────────────────────
def test_owner_interjection_voids_remaining_beats():
    heart = _heart()
    heart["beats"] = [_beat(2), _beat(3)]
    heart, frame = heart_mod.heart_step(
        heart,
        _signals(user_texts=[{"text": "你在干嘛", "origin": "user_text",
                              "synthetic": False, "ts": 1001.0}]),
        now=1001.0)
    assert heart["beats"] == []
    assert any("作废" in line for line in frame["inner"])


def test_synthetic_utterance_does_not_void_beats():
    """探针 / 合成发言不算「主人插话」，不能借它清掉真实的拍。"""
    heart = _heart()
    heart["beats"] = [_beat(2), _beat(3)]
    heart, _frame = heart_mod.heart_step(
        heart,
        _signals(user_texts=[{"text": "对不起", "origin": "probe",
                              "synthetic": True, "ts": 1001.0}]),
        now=1001.0)
    assert len(heart["beats"]) == 2


# ── 4. 每拍发出前的来源复查（H02 复审义务）───────────────────────────
def test_due_synthetic_beat_is_never_spoken(monkeypatch):
    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: None)
    heart = _heart()
    heart["beats"] = [_beat(2, synthetic=True, due_at=1000.0)]
    heart, frame = heart_mod.heart_step(
        heart, _signals(beat_due=True), now=1005.0)
    assert frame["specs"] == []
    assert heart["beats"] == []
    assert any("合成" in line for line in frame["inner"])


def test_due_beat_with_gone_episode_voids_that_episode(monkeypatch):
    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: None)
    heart = _heart()
    heart["beats"] = [
        _beat(2, episode_id="gone", due_at=1000.0),
        _beat(3, episode_id="gone", due_at=1012.0),
        _beat(2, episode_id="ep1", due_at=1012.0),
    ]
    heart, frame = heart_mod.heart_step(
        heart, _signals(beat_due=True), now=1005.0)
    assert frame["specs"] == []
    assert [beat["episode_id"] for beat in heart["beats"]] == ["ep1"]
    assert any("来源片段已不在心里" in line for line in frame["inner"])


def test_due_beat_is_emitted_once_with_beat_tag(monkeypatch):
    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: None)
    heart = _heart()
    heart["beats"] = [_beat(2, due_at=1000.0), _beat(3, due_at=1012.0)]
    heart, frame = heart_mod.heart_step(
        heart, _signals(beat_due=True), now=1005.0)
    assert len(frame["specs"]) == 1
    tag = frame["specs"][0]["heart"]
    assert tag["beat"]["index"] == 2 and tag["beat"]["total"] == 3
    assert tag["beat"]["shape_id"] == "burst"
    assert [beat["index"] for beat in heart["beats"]] == [3]
    assert frame["beat"]["index"] == 2


# ── 5. choice：beat_due 只发一拍 ─────────────────────────────────────
def _choice_state(beats):
    return {"tier": "mid", "heart": dict(_heart(), beats=beats)}


def _speech_names(result):
    return [str(a.get("action") or "") for a in result.get("actions") or []
            if str(a.get("action") or "").startswith("speak.")]


def _beat_actions(result):
    return [a for a in result.get("actions") or []
            if isinstance(a.get("heart"), dict)
            and isinstance(a["heart"].get("beat"), dict)]


def _beat_intents(state):
    return [it for it in state.get("intents") or []
            if isinstance(it.get("heart"), dict)
            and isinstance(it["heart"].get("beat"), dict)]


def test_choice_beat_due_emits_exactly_one_beat(monkeypatch):
    result = choice.choice_tick(
        _choice_state([_beat(2, due_at=1000.0), _beat(3, due_at=1012.0)]),
        {"events": [], "at_computer": True, "user_active": True,
         "heart_beat_due": True},
        now=1005.0)
    assert _speech_names(result) == ["speak.heart"]
    emitted = [a for a in result["actions"] if a["action"] == "speak.heart"]
    assert emitted[0]["heart"]["beat"]["index"] == 2
    assert _beat_intents(result["state"]) == []
    assert outlet.MAX_VOICE_PER_TICK == 1


def test_choice_synthetic_beat_never_becomes_outward():
    result = choice.choice_tick(
        _choice_state([_beat(2, synthetic=True, due_at=1000.0)]),
        {"events": [], "at_computer": True, "user_active": True,
         "heart_beat_due": True},
        now=1005.0)
    assert _speech_names(result) == []


# ── 5b. H10fix：一拍只活在取出它的那一轮 ─────────────────────────────
def test_beat_blocked_by_quiet_tick_is_voided_same_tick():
    """补拍轮只有活跃信号（没有主人原话）：被安静拍挡住 → 当轮作废，不跨轮。"""
    result = choice.choice_tick(
        _choice_state([_beat(2, due_at=1000.0)]),
        {"events": [{"type": "user_return", "ts": 1003.0}],
         "at_computer": True, "user_active": True, "heart_beat_due": True},
        now=1005.0)
    assert _beat_actions(result) == []
    assert _speech_names(result) == []
    assert _beat_intents(result["state"]) == []
    assert result["state"]["heart"]["beats"] == []
    assert result["state"]["last_hold"]["reason_code"] == "heart.beat|not_sent_voided"
    assert any("就地作废" in line for line in result["heart_frame"]["inner"])

    # 主人随后真的插话的普通拍：不会再冒出上一句的后续。
    after = choice.choice_tick(
        result["state"],
        {"events": [{"type": "user_greet", "text": "我回来了",
                     "origin": "user_text", "ts": 1010.0}],
         "at_computer": True, "user_active": True},
        now=1012.0)
    assert _beat_actions(after) == []
    assert _beat_intents(after["state"]) == []


def test_beat_blocked_by_owner_working_is_voided_same_tick():
    """主人说过在上班：补拍被「不闲聊」挡住 → 当轮作废，不跨轮。"""
    state = _choice_state([_beat(2, due_at=1000.0)])
    state["owner"] = {"state": "working", "evidence": "在上班", "ts": 990.0}
    result = choice.choice_tick(
        state,
        {"events": [], "at_computer": True, "user_active": True,
         "heart_beat_due": True},
        now=1005.0)
    assert _beat_actions(result) == []
    assert _speech_names(result) == []
    assert _beat_intents(result["state"]) == []
    assert result["state"]["last_hold"]["reason_code"] == "heart.beat|not_sent_voided"


def test_stale_beat_intent_is_never_emitted_on_normal_tick(monkeypatch):
    """普通拍（不是补拍轮）即使状态里有残留的 beat 意图，也不执行、并作废。"""
    monkeypatch.setattr(step_mod.repertoire_mod, "pick",
                        lambda *args, **kwargs: None)
    state = _choice_state([])
    state["intents"] = [{
        "id": "stale-beat", "action": "speak.heart", "source": "heart:ep1",
        "strength": 0.9, "score": 0.9, "reason": "上一句的后续",
        "status": "committed", "created_at": 990.0, "updated_at": 990.0,
        "defer_count": 0,
        "heart": {"behavior": dict(BEHAVIOR), "episode_id": "ep1",
                  "synthetic": False, "outward": True,
                  "shape": {"id": "burst", "beats": 3, "instruction": "补一句"},
                  "beat": {"shape_id": "burst", "index": 2, "total": 3,
                           "episode_id": "ep1", "synthetic": False}},
    }]
    result = choice.choice_tick(
        state,
        {"events": [{"type": "user_greet", "text": "早呀",
                     "origin": "user_text", "ts": 1005.0}],
         "at_computer": True, "user_active": True},
        now=1005.0)
    assert _beat_actions(result) == []
    assert _beat_intents(result["state"]) == []
    assert result["state"]["last_hold"]["reason_code"] == "heart.beat|stale_beat_voided"
    assert any("直接作废" in line for line in result["heart_frame"]["inner"])


def test_heart_source_state_rechecks_beat_tag():
    current = {"heart": _heart()}
    real = {"action": "speak.heart",
            "heart": {"episode_id": "ep1", "synthetic": False,
                      "beat": {"episode_id": "ep1", "synthetic": False}}}
    assert choice._heart_source_state(real, current) == ""
    fake = {"action": "speak.heart",
            "heart": {"episode_id": "ep1", "synthetic": False,
                      "beat": {"episode_id": "ep1", "synthetic": True}}}
    assert choice._heart_source_state(fake, current) == "synthetic"
    gone = {"action": "speak.heart",
            "heart": {"episode_id": "ep9", "synthetic": False,
                      "beat": {"episode_id": "ep9", "synthetic": False}}}
    assert choice._heart_source_state(gone, current) == "episode_gone"
    mismatch = {"action": "speak.heart",
                "heart": {"episode_id": "ep1", "synthetic": False,
                          "beat": {"episode_id": "ep2", "synthetic": False}}}
    assert choice._heart_source_state(mismatch, current) == "beat_episode_mismatch"


# ── 6. 出口：计划带 heart；结构例外 ─────────────────────────────────
def _voice_action(beat=None, shape_id="burst"):
    heart = {
        "behavior": dict(BEHAVIOR),
        "episode_id": "ep1", "synthetic": False, "outward": True,
        "shape": {"id": shape_id, "beats": 3, "instruction": "第 %s 拍"
                  % (beat or {}).get("index", 1)},
    }
    if beat is not None:
        heart["beat"] = beat
    return {"type": "do", "action": "speak.heart", "reason": "测试",
            "heart": heart}


def test_outlet_plan_carries_heart_beat():
    beat = {"shape_id": "burst", "index": 2, "total": 3,
            "episode_id": "ep1", "synthetic": False}
    plans = outlet.build_pushes([_voice_action(beat)])
    assert plans[0]["kind"] == "do_voice"
    assert plans[0]["heart"]["beat"]["index"] == 2


def test_is_beat_continuation_structural_rules():
    prev = {"shape_id": "burst", "index": 1, "episode_id": "ep1",
            "synthetic": False}
    nxt = dict(prev, index=2)
    assert choice_runtime.is_beat_continuation(nxt, prev) is True
    assert choice_runtime.is_beat_continuation(dict(nxt, shape_id="retract"),
                                               prev) is False
    assert choice_runtime.is_beat_continuation(dict(nxt, episode_id="ep2"),
                                               prev) is False
    assert choice_runtime.is_beat_continuation(dict(nxt, index=3), prev) is False
    assert choice_runtime.is_beat_continuation(dict(nxt, synthetic=True),
                                               prev) is False
    assert choice_runtime.is_beat_continuation(nxt, {}) is False


def test_host_beat_pump_only_wakes_for_due_beats():
    obj = _deliver_host()
    now = time.time()
    obj._state = {"heart": {"beats": [{"due_at": now + 60.0}]}}
    assert obj._heart_beat_due() is False
    obj._state = {"heart": {"beats": [{"due_at": now - 1.0}]}}
    assert obj._heart_beat_due() is True
    obj._state = {"heart": {"beats": [{"due_at": 0}]}}   # 0 = 没排期
    assert obj._heart_beat_due() is False
    obj._state = {"heart": {"beats": "dirty"}}
    assert obj._heart_beat_due() is False
    obj._state = {}
    assert obj._heart_beat_due() is False


def _deliver_host():
    obj = _bare_host(_plugin_class())
    obj._persona_name = lambda: "示例角色"
    obj._push = lambda **kwargs: {"submitted": True}
    obj._save_cursor = lambda: None
    obj._last_mood = {}
    return obj


def _deliver_perceptions(fingerprint, *, chat_changed=False, last_type="human",
                         new_human=False):
    return {"chat_fingerprint": fingerprint, "chat_changed": chat_changed,
            "last_msg_type": last_type, "new_human": new_human,
            "user_active": True}


def test_deliver_allows_same_shape_next_beat_only():
    obj = _deliver_host()
    first = {"shape_id": "burst", "index": 1, "total": 3,
             "episode_id": "ep1", "synthetic": False}
    receipts, _detail, meta = obj._deliver(
        [_voice_action(first)], perceptions=_deliver_perceptions("fp-1"))
    assert receipts and receipts[0]["ok"] is True
    # 对话热着只是软降权（D1），照常放行；关键是记下了这一拍的标签。
    assert meta["gate"]["reason"] == "conversation_active"
    assert meta["gate"]["allow"] is True
    assert obj._cursor["speech_gate"]["last_beat"]["index"] == 1

    # 她真的接着说了一句（聊天里多了她的一条发言），同一形态的下一拍 → 放行。
    second = dict(first, index=2)
    receipts, _detail, meta = obj._deliver(
        [_voice_action(second)],
        perceptions=_deliver_perceptions("fp-2", chat_changed=True,
                                         last_type="ai"))
    assert receipts and receipts[0]["ok"] is True
    assert meta["gate"]["reason"] == "beat_continuation"
    assert meta["gate"]["allow"] is True


def test_deliver_blocks_beat_of_other_shape():
    obj = _deliver_host()
    first = {"shape_id": "burst", "index": 1, "total": 3,
             "episode_id": "ep1", "synthetic": False}
    obj._deliver([_voice_action(first)],
                 perceptions=_deliver_perceptions("fp-1"))
    other = {"shape_id": "retract", "index": 2, "total": 2,
             "episode_id": "ep1", "synthetic": False}
    receipts, _detail, meta = obj._deliver(
        [_voice_action(other, shape_id="retract")],
        perceptions=_deliver_perceptions("fp-2", chat_changed=True,
                                         last_type="ai"))
    assert receipts == []
    assert meta["gate"]["reason"] == "awaiting_reply"
    assert obj._cursor["speech_gate"]["deferred"][0]["action"] == "speak.heart"


def test_deliver_does_not_allow_beat_when_owner_spoke():
    obj = _deliver_host()
    first = {"shape_id": "burst", "index": 1, "total": 3,
             "episode_id": "ep1", "synthetic": False}
    obj._deliver([_voice_action(first)],
                 perceptions=_deliver_perceptions("fp-1"))
    second = dict(first, index=2)
    receipts, _detail, meta = obj._deliver(
        [_voice_action(second)],
        perceptions=_deliver_perceptions("fp-2", chat_changed=True,
                                         last_type="human", new_human=True))
    # 主人刚说话：门口只当「回答主人」这一拍，不当成拍续；结构例外不生效。
    assert meta["gate"]["reason"] == "just_after_user"
    assert receipts  # 主人物可以正常回主人，但这不是补拍的例外
    assert meta["gate"]["reason"] != "beat_continuation"
