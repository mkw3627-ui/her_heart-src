# -*- coding: utf-8 -*-
"""H14 心思流·通道单测：选择规则 / 请求落点 / 只读执行 / 游标回灌。

覆盖 PLAN H14：

1. ``thoughts.select``：按主导片段阶段挑请求（longing / 怀疑 / ruminating），
   每拍最多 2 条；合成片段 / 未到阶段 / 没主导片段 → 不挑；
2. ``step [S10]``：请求写进 ``heart["thought_requests"]`` 与心帧、带拍时间；
   上一拍结果回灌只写 inner，不改选择；
3. 宿主执行器：recall.chat / timeline / diary / replay / imagine / self.check
   全是只读；imagine / self.check 不做 IO；失败软降级；
4. 游标：结果存 ``perception_cursor.json`` 的 ``heart_thoughts``（上限 8），
   下一拍作为 ``payload["heart_thoughts"]`` 回灌，消费后清空；请求取走即清；
5. 引擎报错时游标结果保留，下一拍再来。

全部只在内存里跑，不连宿主、不写真实数据目录、不放歌。
"""
from __future__ import annotations

import copy
import os
import random
import sys
import threading
import types
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for _p in (_PLUGIN, _ENGINE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine.heart import schema  # noqa: E402
from engine.heart import step as step_mod  # noqa: E402
from engine.heart import thoughts  # noqa: E402

T0 = 1800000000.0


def _ep(emotion="anger", phase="ruminating", intensity=0.7, **overrides):
    item = {
        "id": "ep1", "emotion": emotion, "cause": "他答应的事没做到",
        "target": "owner", "kind": "emotional", "intensity": intensity,
        "peak": intensity, "phase": phase, "born_at": T0 - 600.0,
        "last_fed_at": T0 - 600.0, "phase_since": T0 - 600.0,
        "half_life_s": 86400.0, "synthetic": False, "evidence": [],
    }
    item.update(overrides)
    return item


def _heart(*episodes):
    return schema.normalize_heart({
        "episodes": list(episodes), "last_step_at": T0 - 60.0})


def _frame(episode):
    return {"dominant": {"episode_id": episode["id"],
                         "emotion": episode["emotion"],
                         "phase": episode["phase"],
                         "intensity": episode["intensity"]}}


def _kinds(requests):
    return [item["kind"] for item in requests]


# ── 1. 选择规则 ──────────────────────────────────────────────────────
def test_select_longing_prefers_chat_and_one_more():
    ep = _ep(emotion="longing", phase="holding")
    heart = _heart(ep)
    requests = thoughts.select(heart, _frame(ep), {}, random.Random(1))
    assert 1 <= len(requests) <= 2
    assert requests[0]["kind"] == "recall.chat"
    assert set(_kinds(requests)) <= {"recall.chat", "recall.diary", "imagine"}
    assert all(item["episode_id"] == "ep1" for item in requests)
    assert all(item["query"] for item in requests)


def test_select_ruminating_anger_uses_replay_when_there_are_original_words():
    ep = _ep(emotion="anger", phase="ruminating", evidence=["你昨晚说在加班"])
    heart = _heart(ep)
    seen = set()
    for seed in range(6):
        requests = thoughts.select(heart, _frame(ep), {}, random.Random(seed))
        assert len(requests) <= 2
        assert requests[0]["kind"] == "recall.chat"
        seen |= set(_kinds(requests))
    assert seen <= {"recall.chat", "replay", "self.check", "recall.timeline"}
    # 有原话可重想时，replay 才会出现在候选里。
    assert "replay" in seen


def test_select_doubt_reads_timeline_first():
    ep = _ep(emotion="jealousy", phase="holding", target="other")
    heart = _heart(ep)
    requests = thoughts.select(heart, _frame(ep), {}, random.Random(2))
    assert requests[0]["kind"] == "recall.timeline"
    assert set(_kinds(requests)) <= {"recall.timeline", "recall.chat", "replay"}


def test_select_skips_synthetic_inactive_and_missing_episodes():
    synthetic = _ep(emotion="anger", phase="ruminating", synthetic=True)
    assert thoughts.select(_heart(synthetic), _frame(synthetic),
                           {}, random.Random(0)) == []
    softening = _ep(emotion="anger", phase="softening")
    assert thoughts.select(_heart(softening), _frame(softening),
                           {}, random.Random(0)) == []
    assert thoughts.select(_heart(), {"dominant": None}, {}, random.Random(0)) == []


def test_select_never_returns_more_than_two_and_no_duplicates():
    ep = _ep(emotion="longing", phase="ruminating")
    heart = _heart(ep)
    for seed in range(20):
        requests = thoughts.select(heart, _frame(ep), {}, random.Random(seed))
        kinds = _kinds(requests)
        assert len(kinds) <= 2
        assert len(kinds) == len(set(kinds))


# ── 2. step [S10] ────────────────────────────────────────────────────
def test_step_writes_requests_and_reads_back_results():
    ep = _ep(emotion="longing", phase="holding")
    heart = _heart(ep)
    new_state, frame = step_mod.heart_step(heart, {
        "config": {}, "user_texts": [], "probe": {}, "thought_results": []}, now=T0)
    requests = frame["thought_requests"]
    assert 1 <= len(requests) <= 2
    assert all(item["created_at"] == round(T0, 3) for item in requests)
    assert new_state["thought_requests"] == requests
    assert any("心思请求：" in line for line in frame["inner"])

    results = [{"req_id": requests[0]["id"], "kind": requests[0]["kind"],
                "ok": True, "items": [{"text": "翻到一句", "ts": T0,
                                       "source": "chat"}],
                "verdict": "neutral", "error": ""}]
    _new2, frame2 = step_mod.heart_step(new_state, {
        "config": {}, "user_texts": [], "probe": {},
        "thought_results": results}, now=T0 + 60.0)
    assert any("心思回灌：上一拍 1 条结果" in line for line in frame2["inner"])
    assert any("拿到 1 条" in line for line in frame2["inner"])


def test_step_requests_are_replaced_not_accumulated():
    ep = _ep(emotion="longing", phase="holding")
    state = _heart(ep)
    for tick in range(4):
        state, frame = step_mod.heart_step(state, {
            "config": {}, "user_texts": [], "probe": {},
            "thought_results": []}, now=T0 + tick * 60.0)
        assert len(frame["thought_requests"]) <= 2
        assert len(state["thought_requests"]) <= 2


# ── 3. 宿主执行器（只读） ─────────────────────────────────────────────
def _plugin_class():
    from test_heart_host_wiring import _plugin_class as loader

    return loader()


def _host(tmp_path):
    obj = object.__new__(_plugin_class())
    obj._lock = threading.RLock()
    obj._cursor = {}
    obj._data_dir = Path(tmp_path)
    calls = {"chat": 0, "memory": 0, "entry": 0}
    obj._persona_name = lambda: "示例角色"

    def recent_messages(persona):
        calls["chat"] += 1
        return "fp", [
            {"type": "human", "data": {
                "content": "今天好累",
                "metadata": {"chat_original_source": {
                    "recordId": "r1", "originalTime": 1800000000000}}}},
        ]

    obj._main_client = lambda: types.SimpleNamespace(
        recent_messages=recent_messages)

    def query(text, limit=6, budget_ms=1500):
        calls["memory"] += 1
        return {"ok": True, "results": [{"text": "记忆：他说过会早点回来",
                                         "ts": T0}], "error": ""}

    obj._memory_client = lambda persona: types.SimpleNamespace(query=query)

    def call_entry(entry_id, args=None, timeout=2.0):
        calls["entry"] += 1
        assert entry_id == "forever_companion:get_diary"
        return {"items": [{"entry": "日记：今天有点想他", "ts": T0}]}

    obj._call_entry = call_entry
    return obj, calls


def _req(kind, query="他昨晚说在加班"):
    return {"id": "th:%s:ep1" % kind, "kind": kind, "query": query,
            "episode_id": "ep1", "created_at": T0, "synthetic": False}


def test_executor_all_kinds_are_read_only(tmp_path):
    obj, calls = _host(tmp_path)
    (Path(tmp_path) / "activity_stream.jsonl").write_text(
        '{"schema": "her_heart.activity_stream.v1", "id": "a1", "ts": 1800000000,'
        ' "app": "QQ", "title": "和阿哲的聊天", "media": "", "idle_s": 1}\n',
        encoding="utf-8")
    requests = [_req("recall.chat"), _req("recall.timeline"),
                _req("recall.diary"), _req("replay"),
                _req("imagine"), _req("self.check")]
    results = obj._execute_heart_thoughts(requests)
    assert len(results) == 6
    assert all(item["ok"] for item in results)
    by_kind = {item["kind"]: item for item in results}
    assert {row["source"] for row in by_kind["recall.chat"]["items"]} == {
        "chat", "memory"}
    assert by_kind["recall.timeline"]["items"][0]["source"] == "timeline"
    assert by_kind["recall.diary"]["items"][0]["source"] == "diary"
    assert by_kind["replay"]["items"][0]["labels"]["event_type"]
    assert by_kind["imagine"]["items"][0]["source"] == "imagine"
    assert by_kind["self.check"]["items"][0]["source"] == "self.check"
    before = dict(calls)
    # imagine / self.check 不做任何 IO。
    obj._execute_heart_thoughts([_req("imagine"), _req("self.check")])
    assert calls == before


def test_executor_failure_is_soft(tmp_path):
    obj, _calls = _host(tmp_path)

    def boom(*_a, **_k):
        raise RuntimeError("host down")

    obj._main_client = boom
    obj._memory_client = boom
    (Path(tmp_path) / "activity_stream.jsonl").write_text("", encoding="utf-8")
    got = obj._execute_heart_thoughts([_req("recall.chat")])
    assert got[0]["ok"] is False
    assert got[0]["error"]
    unknown = obj._execute_heart_thoughts([{"id": "x", "kind": "write.something"}])
    assert unknown[0]["ok"] is False


# ── 4. 游标回灌（_tick_locked 接线） ──────────────────────────────────
def _wire_tick(obj, heart_state, requests, results):
    captured = {}

    def fake_perceptions(*_a, **_k):
        obs = {"perceptions": {"events": [], "mood": None, "errors": []},
               "mood": {}, "memory": {}, "errors": [], "causal": {}}
        return {"user_active": True, "events": []}, obs

    def fake_engine(state, payload):
        captured["payload"] = copy.deepcopy(payload)
        new_state = copy.deepcopy(state)
        new_state.setdefault("heart", {})["thought_requests"] = copy.deepcopy(requests)
        return {"actions": [], "state": new_state,
                "heart_frame": {"inner": [], "thought_requests": copy.deepcopy(requests)}}

    obj._perceptions = fake_perceptions
    obj._permission_snapshot = lambda: {}
    obj._derive_reply_candidate = lambda *_a, **_k: None
    obj._engine_tick = fake_engine
    obj._deliver = lambda *_a, **_k: ([], [], {})
    obj._execute_local = lambda *_a, **_k: ([], [])
    obj._execute_heart_thoughts = lambda reqs: copy.deepcopy(results)
    obj._settle_info = lambda state, *_a, **_k: state
    obj._save_state = lambda *_a, **_k: None
    obj._save_cursor = lambda *_a, **_k: None
    obj._append_log = lambda *_a, **_k: None
    obj._record_growth = lambda *_a, **_k: {}
    obj._write_inner_record = lambda *_a, **_k: None
    obj._state = heart_state
    return captured


def _bare_tick_host(tmp_path):
    obj = object.__new__(_plugin_class())
    obj._lock = threading.RLock()
    obj._cursor = {}
    obj._cycles = 0
    obj._state = {}
    obj._last_perceptions = {}
    obj._last_mood = {}
    obj._last_memory = {}
    obj._last_causal = {}
    obj._last_delivery = []
    obj._last_outlet_detail = []
    obj._last_perception_errors = []
    obj._last_heart = {}
    obj._last_tick = {}
    obj._engine_error = ""
    obj._data_dir = Path(tmp_path)
    return obj


def test_tick_injects_consumes_and_clears_thought_results(tmp_path):
    obj = _bare_tick_host(tmp_path)
    old = {"req_id": "old", "kind": "recall.chat", "ok": True,
           "items": [], "verdict": "neutral", "error": ""}
    new = {"req_id": "new", "kind": "recall.diary", "ok": True,
           "items": [], "verdict": "neutral", "error": ""}
    req = _req("recall.diary")
    obj._cursor = {"heart_thoughts": [old], "pending_outcomes": []}
    captured = _wire_tick(obj, {"heart": {"episodes": []}}, [req], [new])
    got = obj._tick_locked({}, "periodic")
    assert got["ok"] is True
    # 上一拍结果作为这一拍输入；这一拍请求被取走执行且清空。
    assert captured["payload"]["heart_thoughts"] == [old]
    assert obj._cursor["heart_thoughts"] == [new]
    assert obj._state["heart"]["thought_requests"] == []
    assert any("心思执行：1 条请求 → 1 条结果" in line
               for line in got["heart_frame"]["inner"])


def test_tick_caps_cursor_to_eight(tmp_path):
    obj = _bare_tick_host(tmp_path)
    req = _req("imagine")
    results = [{"req_id": "r%d" % i, "kind": "imagine", "ok": True,
                "items": [], "verdict": "neutral", "error": ""}
               for i in range(10)]
    obj._cursor = {}
    _wire_tick(obj, {"heart": {"episodes": []}}, [req], results)
    obj._tick_locked({}, "periodic")
    assert len(obj._cursor["heart_thoughts"]) == 8
    assert [item["req_id"] for item in obj._cursor["heart_thoughts"]] == [
        "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9"]


def test_engine_error_keeps_thought_results(tmp_path):
    obj = _bare_tick_host(tmp_path)
    old = {"req_id": "old", "kind": "recall.chat", "ok": True,
           "items": [], "verdict": "neutral", "error": ""}
    obj._cursor = {"heart_thoughts": [old]}
    _wire_tick(obj, {"heart": {"episodes": []}}, [], [])

    def boom(*_a, **_k):
        raise RuntimeError("engine not ready")

    obj._engine_tick = boom
    got = obj._tick_locked({}, "periodic")
    assert got["ok"] is False
    assert obj._cursor["heart_thoughts"] == [old]
