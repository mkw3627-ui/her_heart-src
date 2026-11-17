# -*- coding: utf-8 -*-
"""H02 宿主侧接线单测：心帧 → 内心日志 / 状态接口 / 选择接口 + 探针通道。

覆盖 PLAN 第 5 节 H02：
1. ``sanitize_perception_override`` 放行 ``heart_probe``（只有 active/purge 两个 bool
   和 user_texts，每条 ≤200 字，且**强制** synthetic=True）。
2. ``signals.build_signals`` 在 probe.active 时把探针原话并入 user_texts（全部合成）。
3. ``step.heart_step`` 的 [S0] 清理 / [S11] 合成输入永不外显两条规则。
4. ``innerlog.make_record(heart=...)`` 写出 heart 摘要；None → {}。
5. ``_tick_locked`` 把 ``result["heart_frame"]`` 落到 obs / _last_heart / 内心日志 / 返回值。
6. ``her_heart_status`` / ``her_heart_choose`` 暴露 heart 摘要与心帧。

宿主方法用最小 ``plugin.sdk.plugin`` 桩 + ``object.__new__`` 构造，不碰真实数据目录。
"""

from __future__ import annotations

import asyncio
import copy
import os
import sys
import threading
import types

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE_DIR = os.path.dirname(_HERE)
_PLUGIN_ROOT = os.path.dirname(_ENGINE_DIR)
_PLUGINS_DIR = os.path.dirname(_PLUGIN_ROOT)
for _path in (_ENGINE_DIR, _PLUGIN_ROOT, _PLUGINS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from engine import innerlog  # noqa: E402
from engine import heart as heart_mod  # noqa: E402
from engine.heart import step as heart_step_mod  # noqa: E402

import choice_runtime  # noqa: E402


# ── 宿主桩 ────────────────────────────────────────────────────────────
def _plugin_class():
    """装最小宿主 SDK 桩后导入 her_heart，只取类（不实例化真正的 __init__）。"""
    if "her_heart" in sys.modules:
        return sys.modules["her_heart"].HerHeartPlugin

    class _Base:
        def __init__(self, *_args, **_kwargs):
            pass

    def _decorator(*args, **_kwargs):
        if args and isinstance(args[0], type) and len(args) == 1:
            return args[0]
        return lambda fn: fn

    sdk_plugin = types.ModuleType("plugin.sdk.plugin")
    sdk_plugin.NekoPluginBase = _Base
    sdk_plugin.Ok = lambda value: value
    for name in ("lifecycle", "timer_interval", "message", "llm_tool",
                 "neko_plugin", "plugin_entry"):
        setattr(sdk_plugin, name, _decorator)
    names = ("plugin", "plugin.sdk", "plugin.sdk.plugin")
    saved = {name: sys.modules.get(name) for name in names}
    sys.modules.update({"plugin": types.ModuleType("plugin"),
                        "plugin.sdk": types.ModuleType("plugin.sdk"),
                        "plugin.sdk.plugin": sdk_plugin})
    try:
        import her_heart  # noqa: PLC0415 - 只在装了桩之后导入
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
    return her_heart.HerHeartPlugin


def _unwrap_ok(value):
    """入口返回 SDK 的 ``Ok`` 包装时取 ``.value``；透明桩下原样返回。"""
    return getattr(value, "value", value)


def _bare_host(cls):
    """``object.__new__`` 构造宿主对象，只补 _tick_locked 用到的字段。"""
    obj = object.__new__(cls)
    obj._lock = threading.RLock()
    obj._cycles = 0
    obj._state = {}
    obj._cursor = {}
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
    return obj


FRAME = {
    "schema": "her_heart.heart_frame.v1",
    "dominant": {"episode_id": "ep_1", "emotion": "anger", "phase": "holding",
                 "intensity": 0.6},
    "blend": [{"emotion": "anger", "phase": "holding", "intensity": 0.6}],
    "traits": {},
    "tier": "real",
    "behavior": {"id": "cold_shoulder", "family": "silence", "describe": "冷处理",
                 "outward": False, "p": 0.6, "why": "还在气头上"},
    "shape": {"id": "short", "beats": 1, "instruction": "话很短"},
    "suppress_initiative": False,
    "companion_hint": "",
    "evidence": [],
    "residue_requests": [],
    "specs": [],
    "thought_requests": [],
    "inner": ["心层就位：1 段情绪在心里", "signals: anger_point_hit=True"],
}


# ── 1. 探针通道：消毒 ─────────────────────────────────────────────────
def test_sanitize_keeps_heart_probe_and_forces_synthetic():
    out = choice_runtime.sanitize_perception_override({
        "heart_probe": {
            "active": True,
            "purge": False,
            "user_texts": [
                {"text": "对不起", "synthetic": False, "origin": "user_text"},
                {"text": "  "},
                "你烦不烦",
                {"text": "长" * 260},
                123,
            ],
            "evil": "drop-me",
        },
        "unknown_key": 1,
    })
    probe = out["heart_probe"]
    assert set(probe) == {"active", "purge", "user_texts"}
    assert probe["active"] is True and probe["purge"] is False
    texts = probe["user_texts"]
    assert [item["text"][:4] for item in texts] == ["对不起", "你烦不烦", "长长长长"]
    assert all(item["synthetic"] is True for item in texts)  # 调用方写 False 也没用
    assert all(len(item["text"]) <= 200 for item in texts)
    assert "unknown_key" not in out
    # 非 dict 的探针直接丢弃；没给探针时输出里没有这个键
    assert "heart_probe" not in choice_runtime.sanitize_perception_override(
        {"heart_probe": "bogus"})
    assert "heart_probe" not in choice_runtime.sanitize_perception_override({})


# ── 2. 探针通道：signals 并入 user_texts ──────────────────────────────
def test_signals_merge_probe_texts_as_synthetic():
    raw = {"heart_probe": {"active": True, "purge": False,
                           "user_texts": [{"text": "对不起", "ts": 11.0,
                                           "synthetic": True}]}}
    sig = heart_mod.build_signals({}, raw, {}, 1000.0)
    assert sig["probe"] == {"active": True, "purge": False}
    assert len(sig["user_texts"]) == 1
    item = sig["user_texts"][0]
    assert item["text"] == "对不起" and item["synthetic"] is True
    assert item["origin"] == "probe"
    assert sig["synthetic_only"] is True
    # 探针没开：不读 user_texts
    idle = heart_mod.build_signals(
        {}, {"heart_probe": {"active": False, "user_texts": [{"text": "对不起"}]}},
        {}, 1000.0)
    assert idle["user_texts"] == []
    assert idle["synthetic_only"] is False


def test_heart_step_marks_probe_input():
    sig = heart_mod.build_signals(
        {}, {"heart_probe": {"active": True,
                             "user_texts": [{"text": "对不起"}, {"text": "在干嘛"}]}},
        {}, 1000.0,
        markers={"anger": ("对不起",), "other": (), "loyal": ()})
    _, frame = heart_mod.heart_step(None, sig, now=1000.0)
    assert "测试探针：读入 2 句合成发言" in frame["inner"]
    assert "signals: anger_point_hit=True" in frame["inner"]


# ── 3. [S0] purge / [S11] 合成不外显 ──────────────────────────────────
def test_purge_removes_only_synthetic_items():
    state = {
        "episodes": [
            {"id": "smoke1", "emotion": "anger", "phase": "flare",
             "intensity": 0.9, "synthetic": True},
            {"id": "real1", "emotion": "joy", "phase": "spark",
             "intensity": 0.4, "synthetic": False},
        ],
        "beats": [{"shape_id": "burst", "index": 1, "synthetic": True},
                  {"shape_id": "burst", "index": 2, "synthetic": False}],
        "thought_requests": [{"id": "t1", "kind": "recall.chat", "synthetic": True},
                             {"id": "t2", "kind": "recall.chat"}],
    }
    heart, frame = heart_mod.heart_step(
        state, {"probe": {"active": False, "purge": True}}, now=1000.0)
    assert [ep["id"] for ep in heart["episodes"]] == ["real1"]
    assert len(heart["beats"]) == 1 and heart["beats"][0]["synthetic"] is False
    assert [t["id"] for t in heart["thought_requests"]] == ["t2"]
    assert any("测试输入已清理" in line for line in frame["inner"])


def test_synthetic_outward_specs_are_dropped(monkeypatch):
    def frame_with_specs():
        frame = heart_mod.empty_frame()
        frame["specs"] = [
            {"action": "speak.heart", "outward": True},
            {"action": "mood.heart", "outward": False},
            {"action": "speak.heart",
             "heart": {"behavior": {"id": "b1", "outward": True}}},
            {"action": "log.note"},
        ]
        return frame

    monkeypatch.setattr(heart_step_mod, "empty_frame", frame_with_specs)
    _, frame = heart_mod.heart_step(
        None, {"synthetic_only": True, "user_texts": []}, now=1000.0)
    assert [spec["action"] for spec in frame["specs"]] == ["mood.heart", "log.note"]
    assert any("合成输入不外显：拦下 整拍合成 2 条" in line for line in frame["inner"])

    _, kept = heart_mod.heart_step(
        None, {"synthetic_only": False, "user_texts": []}, now=1000.0)
    assert len(kept["specs"]) == 4


# ── 3b. 按来源拦截（H02 返工，AUDIT 问题 1）───────────────────────────
def _step_heart(synthetic_ep=False, real_ep=True):
    episodes = []
    if synthetic_ep:
        episodes.append({"id": "ep_smoke", "emotion": "anger", "phase": "flare",
                         "intensity": 0.8, "synthetic": True})
    if real_ep:
        episodes.append({"id": "ep_real", "emotion": "joy", "phase": "spark",
                         "intensity": 0.3, "synthetic": False})
    return {"episodes": episodes}


def _out_spec(action, episode_id=None, synthetic=None, outward=True):
    spec = {"action": action, "outward": outward,
            "heart": {"behavior": {"id": "b_" + action, "outward": outward}}}
    if episode_id is not None:
        spec["heart"]["episode_id"] = episode_id
    if synthetic is not None:
        spec["heart"]["synthetic"] = synthetic
    return spec


def test_mixed_tick_blocks_only_synthetic_source_outward():
    """真实 + 探针混在同一拍：只有挂在合成片段上的明面候选被拦。"""
    heart = _step_heart(synthetic_ep=True)
    frame = heart_mod.empty_frame()
    frame["specs"] = [
        _out_spec("from_smoke", "ep_smoke"),          # 合成片段 → 拦
        _out_spec("from_real", "ep_real"),            # 真实片段 → 留
        _out_spec("no_episode"),                      # 没写来源 → 留（义务在 H07）
        _out_spec("quiet_smoke", "ep_smoke", outward=False),  # 暗地 → 留
    ]
    heart_step_mod._drop_synthetic_outward(
        frame, heart, {"synthetic_only": False})
    assert [spec["action"] for spec in frame["specs"]] == [
        "from_real", "no_episode", "quiet_smoke"]
    assert any("合成输入不外显：拦下 来自合成片段 1 条" in line
               for line in frame["inner"])


def test_cross_tick_synthetic_episode_blocks_with_real_speech():
    """跨拍：本拍只有真实发言，但状态里留着测试情绪 → 仍拦。"""
    heart = _step_heart(synthetic_ep=True, real_ep=False)
    frame = heart_mod.empty_frame()
    frame["specs"] = [_out_spec("anger_outburst", "ep_smoke")]
    sig = {"synthetic_only": False,
           "user_texts": [{"text": "在吗", "synthetic": False}]}
    heart_step_mod._drop_synthetic_outward(frame, heart, sig)
    assert frame["specs"] == []
    assert any("来自合成片段 1 条" in line for line in frame["inner"])


def test_spec_marked_synthetic_is_blocked():
    heart = _step_heart(synthetic_ep=False)
    frame = heart_mod.empty_frame()
    frame["specs"] = [
        {"action": "top_flag", "outward": True, "synthetic": True},
        _out_spec("inner_flag", "ep_real", synthetic=True),
        _out_spec("normal", "ep_real"),
    ]
    heart_step_mod._drop_synthetic_outward(
        frame, heart, {"synthetic_only": False})
    assert [spec["action"] for spec in frame["specs"]] == ["normal"]
    assert any("候选标了合成 2 条" in line for line in frame["inner"])


def test_quiet_specs_never_dropped_by_source():
    """暗地记账（mood.heart 等）不受来源规则影响：测试输入可以让她自己知道。"""
    heart = _step_heart(synthetic_ep=True)
    frame = heart_mod.empty_frame()
    frame["specs"] = [_out_spec("quiet", "ep_smoke", outward=False)]
    sig = {"synthetic_only": True}
    heart_step_mod._drop_synthetic_outward(frame, heart, sig)
    assert [spec["action"] for spec in frame["specs"]] == ["quiet"]
    assert frame["inner"] == []


# ── 4. innerlog：heart 摘要 ───────────────────────────────────────────
def _minimal_record(**overrides):
    kwargs = dict(
        now=1000.0, cycle=1, trigger="periodic", persona="示例角色",
        perceptions={}, mood={}, memory={}, state={}, actions=[], delivered=[],
        outlet_detail=[], state_before={},
    )
    kwargs.update(overrides)
    return innerlog.make_record(**kwargs)


def test_make_record_heart_block():
    state = {"heart": {"arc": {"tension": 0.7, "momentum": -0.2, "pride": 0.8,
                               "need": 0.3, "last_reply_kind": "deflect"}}}
    record = _minimal_record(heart=FRAME, state=state)
    block = record["heart"]
    assert set(block) == {"dominant", "blend", "behavior", "shape", "traits",
                          "tier", "arc", "inner"}
    assert block["tier"] == "real"
    assert block["traits"] == {}
    assert block["dominant"]["emotion"] == "anger"
    assert block["behavior"]["family"] == "silence"
    assert block["arc"]["tension"] == 0.7
    assert block["arc"]["last_reply_kind"] == "deflect"
    assert "心层就位：1 段情绪在心里" in block["inner"]
    # 旧调用方（不给 heart）→ 空 dict，记录仍带这个键
    assert _minimal_record()["heart"] == {}
    assert _minimal_record(heart=None)["heart"] == {}


def test_write_inner_record_passes_heart(monkeypatch):
    cls = _plugin_class()
    obj = _bare_host(cls)
    obj._persona = "示例角色"
    obj._log_file = types.SimpleNamespace(name="decision_log.jsonl")
    obj._inner_log_file = "inner_log.jsonl"
    captured = {}

    def fake_log_inner(path, record):
        captured.update(record=record, path=path)
        return True

    # 宿主走的是包内路径 her_heart.engine.innerlog，和测试顶层的 engine.innerlog
    # 是两个模块对象 —— 必须打在宿主实际引用的那个上。
    import her_heart.engine.innerlog as host_innerlog  # noqa: PLC0415
    monkeypatch.setattr(host_innerlog, "log_inner", fake_log_inner)
    obj._write_inner_record(
        {}, {"heart": {"arc": {}}}, [], [], {"heart": FRAME}, "periodic",
        cycle=3, heart=FRAME)
    assert captured["record"]["heart"]["dominant"]["emotion"] == "anger"
    assert captured["record"]["heart"]["inner"]


# ── 5. _tick_locked：心帧被宿主消费 ───────────────────────────────────
def _wire_tick_host(obj, frame):
    """把 _tick_locked 的外部依赖全部换成纯桩，只留被测的接线。"""
    captured = {}

    def fake_perceptions(*_a, **_k):
        payload = {"user_active": True, "user_busy": False, "quiet_hours": False,
                   "mood": None, "events": []}
        obs = {"perceptions": {"events": [], "mood": None, "errors": []},
               "mood": {}, "memory": {}, "errors": [], "causal": {}}
        return payload, obs

    obj._perceptions = fake_perceptions
    obj._permission_snapshot = lambda: {}
    obj._derive_reply_candidate = lambda *_a, **_k: None
    obj._engine_tick = lambda state, payload: {
        "actions": [], "state": copy.deepcopy(state), "heart_frame": copy.deepcopy(frame)}
    obj._deliver = lambda *_a, **_k: ([], [], {})
    obj._execute_local = lambda *_a, **_k: ([], [])
    obj._settle_info = lambda state, *_a, **_k: state
    obj._save_state = lambda *_a, **_k: None
    obj._save_cursor = lambda *_a, **_k: None
    obj._append_log = lambda *_a, **_k: None
    obj._record_growth = lambda *_a, **_k: {}
    obj._record_action_outcome = lambda *_a, **_k: None

    def fake_inner(state_before, state_after, actions, delivered, obs, trigger,
                   *, cycle, error="", growth=None, heart=None):
        captured["inner_heart"] = heart
        captured["obs_heart"] = obs.get("heart")

    obj._write_inner_record = fake_inner
    return captured


def test_tick_locked_consumes_heart_frame():
    cls = _plugin_class()
    obj = _bare_host(cls)
    captured = _wire_tick_host(obj, FRAME)
    result = obj._tick_locked({}, "periodic")
    assert result["ok"] is True
    assert result["heart_frame"]["dominant"]["emotion"] == "anger"
    assert obj._last_heart["dominant"]["episode_id"] == "ep_1"
    assert captured["inner_heart"] == captured["obs_heart"]
    assert captured["inner_heart"]["shape"]["id"] == "short"
    # 引擎没给心帧（异常 / 旧版）→ 空 dict，接线不炸
    captured2 = _wire_tick_host(obj, None)
    result2 = obj._tick_locked({}, "periodic")
    assert result2["heart_frame"] == {}
    assert captured2["inner_heart"] == {}


# ── 6. 两个接口：status / choose 暴露 heart ───────────────────────────
def test_status_exposes_heart_summary(monkeypatch):
    cls = _plugin_class()
    obj = _bare_host(cls)
    obj._persona = "示例角色"
    obj._growth_broken = True
    obj._growth = None
    obj._growth_error = ""
    obj._growth_file = "growth.json"
    obj._last_growth = {}
    obj._thread = None
    obj._tick_gate = types.SimpleNamespace(stats={})
    obj._state = {"heart": {"episodes": [{"id": "e1"}, {"id": "e2"}],
                            "last_step_at": 1234.0}}
    obj._last_heart = FRAME
    obj._data_dir = obj._state_file = obj._log_file = obj._inner_log_file = "x"
    obj._cursor_file = "y"
    got = _unwrap_ok(asyncio.run(obj.her_heart_status()))
    assert got["heart"] == {
        "episodes": 2,
        "dominant": FRAME["dominant"],
        "last_step_at": 1234.0,
    }
    assert got["runtime_rev"] == "2026-11-15.H18"


def test_choose_exposes_heart_frame(monkeypatch):
    cls = _plugin_class()
    obj = _bare_host(cls)
    obj._tick_once = lambda perceptions, trigger: {
        "ok": True, "actions": [], "delivered": [], "undelivered_asks": [],
        "perceptions": {}, "state": {}, "heart_frame": copy.deepcopy(FRAME)}
    got = _unwrap_ok(asyncio.run(obj.her_heart_choose()))
    assert got["heart_frame"]["dominant"]["emotion"] == "anger"
    assert got["heart_frame"]["inner"]


# ── 7. H06：心流片段 → 心境（上一拍片段滞后一拍接入） ────────────────────
def test_heart_episodes_of_filters_dirty_state():
    cls = _plugin_class()
    module = sys.modules["her_heart"]
    assert module._heart_episodes_of(None) == []
    assert module._heart_episodes_of({}) == []
    assert module._heart_episodes_of({"heart": None}) == []
    assert module._heart_episodes_of({"heart": {"episodes": "bad"}}) == []
    episodes = [{"id": "e1"}, "bad", 3]
    assert module._heart_episodes_of({"heart": {"episodes": episodes}}) == [{"id": "e1"}]


def test_tick_locked_passes_heart_episodes():
    cls = _plugin_class()
    obj = _bare_host(cls)
    obj._state = {"heart": {"episodes": [
        {"id": "e1", "emotion": "hurt", "phase": "holding",
         "intensity": 0.5, "synthetic": False},
        {"id": "e2", "emotion": "joy", "phase": "flare",
         "intensity": 0.2, "synthetic": True},
    ]}}
    _wire_tick_host(obj, FRAME)
    captured = {}

    def fake_perceptions(*_a, **kwargs):
        captured.update(kwargs)
        payload = {"user_active": True, "user_busy": False, "quiet_hours": False,
                   "mood": None, "events": []}
        obs = {"perceptions": {"events": [], "mood": None, "errors": []},
               "mood": {}, "memory": {}, "errors": [], "causal": {}}
        return payload, obs

    obj._perceptions = fake_perceptions
    result = obj._tick_locked({}, "periodic")
    assert result["ok"] is True
    assert [ep["id"] for ep in captured["heart_episodes"]] == ["e1", "e2"]
    assert captured["heart_episodes"][1]["synthetic"] is True


def test_enrich_mood_passes_heart_episodes(monkeypatch):
    cls = _plugin_class()
    import her_heart.engine.mood_engine as mood_engine  # noqa: PLC0415

    captured = {}

    def fake_compute(**kwargs):
        captured.update(kwargs)
        return {"mood": "calm", "valence": 0.0, "arousal": 0.5, "tendencies": {}}

    monkeypatch.setattr(mood_engine, "compute", fake_compute)
    host = types.SimpleNamespace(_persona="示例角色", _weather_condition=lambda: "")
    episodes = [{"id": "e1", "emotion": "hurt", "phase": "holding",
                 "intensity": 0.5, "synthetic": False}]
    cls._enrich_mood(
        host, None, now=1_800_000_000.0, gap=None, owner_returned=False,
        activity_hint="", companion={"valence": 0.0, "arousal": 0.5},
        episodes=episodes)
    assert captured["episodes"] == episodes



def test_execute_local_heart_quiet_receipt():
    """H07：行为谱的「安静」家族没有宿主执行器，只补一条如实标注的本地回执。"""
    cls = _plugin_class()
    obj = _bare_host(cls)
    receipts, details = obj._execute_local(
        [{"type": "do", "action": "mood.heart", "reason": "把心里的动静收一收"}], [])
    assert len(receipts) == 1
    assert receipts[0]["kind"] == "heart_quiet"
    assert receipts[0]["action"] == "mood.heart"
    assert receipts[0]["ok"] is True
    assert receipts[0]["receipt"]["via"] == "local"
    assert details and details[0]["kind"] == "heart_quiet"
