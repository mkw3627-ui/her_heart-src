# -*- coding: utf-8 -*-
"""怀疑系统第五期单测：生产接线（_enrich_mood）+ 跨插件暴露（her_heart_mood）。

覆盖派工单：
- ``_enrich_mood`` 把 ``state["suspicion"]`` 与「对不上」条数传进 ``mood_engine.compute``
  （stub 断言调用参数）；沉默 ≥1 小时按 ``silence_suspicion`` 推高；脏值按 0；
  主人交代在上班 / 睡觉、或不够 1 小时时不做沉默加速（与 compute 第 3b 段同守卫）。
- ``_derive_evidence_mismatch``：上一拍 derive 判「对不上」→ 1，其余 → 0。
- ``her_heart_mood`` 返回 payload 含 ``suspicion``（0~1 连续值，clamp + 四舍五入 3 位）。

宿主方法用最小 ``plugin.sdk.plugin`` 桩导入，不需要真实宿主 SDK。
"""

import asyncio
import os
import sys
import threading
import time
import types

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE_DIR = os.path.dirname(_HERE)
_PLUGIN_ROOT = os.path.dirname(_ENGINE_DIR)
_PLUGINS_DIR = os.path.dirname(_PLUGIN_ROOT)
for _path in (_ENGINE_DIR, _PLUGIN_ROOT, _PLUGINS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _plugin_class():
    """装最小宿主 SDK 桩后导入 her_heart，只取不碰宿主回调的纯方法。"""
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


def _fake_mood_host():
    """只带 _enrich_mood 需要的属性（persona / 天气）。"""
    return types.SimpleNamespace(_persona="示例角色", _weather_condition=lambda: "")


def _stub_compute(monkeypatch):
    """替换 mood_engine.compute，捕获真实调用参数并返回最小可下游心境。"""
    import her_heart.engine.mood_engine as mood_engine

    captured: dict = {}

    def fake_compute(**kwargs):
        captured.update(kwargs)
        return {"mood": "calm", "valence": 0.0, "arousal": 0.5, "tendencies": {}}

    monkeypatch.setattr(mood_engine, "compute", fake_compute)
    return captured


def _enrich(plugin, fake, *, gap=2 * 3600, suspicion=None, evidence_mismatch=0,
            user_active=True, owner_state="", presence_state="busy_active"):
    return plugin._enrich_mood(
        fake, None, now=time.time(), gap=gap, owner_returned=False, activity_hint="",
        user_active=user_active, owner_state=owner_state,
        companion={"valence": 0.1, "arousal": 0.5},
        suspicion=suspicion, evidence_mismatch=evidence_mismatch,
        presence_state=presence_state)


# ── 1. _enrich_mood → mood_compute 接线 ─────────────────────────────────

def test_enrich_mood_passes_suspicion_and_silence(monkeypatch):
    plugin = _plugin_class()
    captured = _stub_compute(monkeypatch)
    out = _enrich(plugin, _fake_mood_host(), gap=2 * 3600, suspicion=0.6)
    # 沉默 2 小时：0.6 + 0.05 × 2 × (1 + 0.6) = 0.76（silence_suspicion 纯函数）
    assert captured["suspicion"] == pytest.approx(0.76)
    assert captured["evidence_mismatch"] == 0
    assert out["valence"] == pytest.approx(0.5)  # 存根 valence 0 → 0..1 换算中点


def test_enrich_mood_no_silence_boost_under_one_hour(monkeypatch):
    plugin = _plugin_class()
    captured = _stub_compute(monkeypatch)
    _enrich(plugin, _fake_mood_host(), gap=600, suspicion=0.4)
    assert captured["suspicion"] == pytest.approx(0.4)


def test_enrich_mood_no_silence_boost_when_owner_working(monkeypatch):
    plugin = _plugin_class()
    captured = _stub_compute(monkeypatch)
    _enrich(plugin, _fake_mood_host(), gap=7 * 3600, suspicion=0.5, owner_state="working")
    assert captured["suspicion"] == pytest.approx(0.5)


def test_enrich_mood_silence_raises_suspicion_from_zero(monkeypatch):
    """state 里还没有 suspicion（None → 0）：在电脑前沉默 7 小时 → 0.05×7 = 0.35。"""
    plugin = _plugin_class()
    captured = _stub_compute(monkeypatch)
    _enrich(plugin, _fake_mood_host(), gap=7 * 3600, suspicion=None)
    assert captured["suspicion"] == pytest.approx(0.35)


def test_enrich_mood_no_silence_boost_when_owner_away_or_unknown(monkeypatch):
    """人不在 / 读不到在场 → 不凭沉默起疑（fail-closed，绝不闹别扭）。"""
    plugin = _plugin_class()
    captured = _stub_compute(monkeypatch)
    _enrich(plugin, _fake_mood_host(), gap=7 * 3600, suspicion=0.3, presence_state="absent")
    assert captured["suspicion"] == pytest.approx(0.3)
    _enrich(plugin, _fake_mood_host(), gap=7 * 3600, suspicion=0.3, presence_state="")
    assert captured["suspicion"] == pytest.approx(0.3)


def test_enrich_mood_dirty_suspicion_falls_back_to_zero(monkeypatch):
    plugin = _plugin_class()
    captured = _stub_compute(monkeypatch)
    _enrich(plugin, _fake_mood_host(), gap=0, suspicion="坏值")
    assert captured["suspicion"] == 0.0
    _enrich(plugin, _fake_mood_host(), gap=0, suspicion=float("nan"))
    assert captured["suspicion"] == 0.0


def test_enrich_mood_passes_evidence_mismatch(monkeypatch):
    plugin = _plugin_class()
    captured = _stub_compute(monkeypatch)
    _enrich(plugin, _fake_mood_host(), gap=0, suspicion=0.2, evidence_mismatch=2)
    assert captured["evidence_mismatch"] == 2
    _enrich(plugin, _fake_mood_host(), gap=0, suspicion=0.2, evidence_mismatch="坏值")
    assert captured["evidence_mismatch"] == 0


# ── 2. _derive_evidence_mismatch ─────────────────────────────────────────

def _mismatch_host(plugin, record):
    fake = types.SimpleNamespace(_last_tick=record)
    return plugin._derive_evidence_mismatch(fake)


def test_derive_evidence_mismatch_counts_only_mismatch():
    plugin = _plugin_class()
    assert _mismatch_host(plugin, {"derive": {"relational_posture": {
        "evidence_match": "mismatch"}}}) == 1
    assert _mismatch_host(plugin, {"derive": {"relational_posture": {
        "evidence_match": "match"}}}) == 0
    assert _mismatch_host(plugin, {"derive": {"relational_posture": {
        "evidence_match": "none"}}}) == 0
    assert _mismatch_host(plugin, {}) == 0
    assert _mismatch_host(plugin, {"derive": "坏值"}) == 0


# ── 3. her_heart_mood 暴露 suspicion ────────────────────────────────────

def _unwrap_ok(value):
    """入口返回 SDK 的 ``Ok`` 包装时取 ``.value``；透明桩下原样返回。"""
    return getattr(value, "value", value)


def _mood_host(plugin, state):
    fake = types.SimpleNamespace(
        _lock=threading.RLock(), _state=state, _last_mood={},
        _last_perceptions={"mood": {"mood": "calm", "tendencies": {"curious": 0.6}},
                           "mood_source": "native://api/emotion/analysis"},
    )
    fake._mood_snapshot = types.MethodType(plugin._mood_snapshot, fake)
    return fake


def test_her_heart_mood_exposes_suspicion():
    plugin = _plugin_class()
    out = _unwrap_ok(asyncio.run(plugin.her_heart_mood(_mood_host(plugin, {"tick": 7, "suspicion": 0.7234}))))
    assert out["ok"] is True
    assert out["tick"] == 7
    assert out["mood"]["suspicion"] == 0.723


def test_her_heart_mood_suspicion_clamps_and_defaults():
    plugin = _plugin_class()
    assert _unwrap_ok(asyncio.run(plugin.her_heart_mood(
        _mood_host(plugin, {"tick": 1, "suspicion": 1.7}))))["mood"]["suspicion"] == 1.0
    assert _unwrap_ok(asyncio.run(plugin.her_heart_mood(
        _mood_host(plugin, {"tick": 1}))))["mood"]["suspicion"] == 0.0
    assert _unwrap_ok(asyncio.run(plugin.her_heart_mood(
        _mood_host(plugin, {"tick": 1, "suspicion": "坏值"}))))["mood"]["suspicion"] == 0.0
