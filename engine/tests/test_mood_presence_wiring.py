# -*- coding: utf-8 -*-
"""第六单：mood_engine presence 映射 —— 真实在场驱动「被冷落 / 沉默压心情」。

Bug：``_enrich_mood`` 曾把 ``situation["presence"]`` 写成
``"active" if user_active else "away"``。``user_active`` 是「10 分钟内聊过」的
窗口，与 mood_engine 冷落段要求的 ``gap >= 3/6 小时`` 互斥 → 冷落段与沉默加速
在生产里永远进不去。

修法：改用真实在场 ``at_computer``（browser presence ∈ ``OWNER_AT_COMPUTER_STATES``）
再映射成 mood_engine 认识的二值 ``"active" / "away"`` —— 那些状态名本身不是
``"active"``，必须经布尔映射，不能原样传下去。

全部纯内存：模型一律不调，不读写宿主记忆。
"""

import os
import sys
import types
from datetime import datetime

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE_DIR = os.path.dirname(_HERE)
_PLUGIN_ROOT = os.path.dirname(_ENGINE_DIR)
_PLUGINS_DIR = os.path.dirname(_PLUGIN_ROOT)
for _path in (_ENGINE_DIR, _PLUGIN_ROOT, _PLUGINS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

# 15 点：不触发 mood_engine 的深夜 / 清早 / 晚上任何时段分支。
SAFE_NOW = datetime(2026, 11, 11, 15, 0, 0).timestamp()


def _her_heart_module():
    """装最小宿主 SDK 桩后导入 her_heart（与 test_suspicion_wiring 同一手法）。"""
    if "her_heart" in sys.modules:
        return sys.modules["her_heart"]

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
    return sys.modules["her_heart"]


def _plugin_class():
    return _her_heart_module().HerHeartPlugin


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


def _enrich(plugin, *, gap=0.0, suspicion=None, user_active=False,
            owner_state="", presence_state="busy_active", now=SAFE_NOW):
    return plugin._enrich_mood(
        _fake_mood_host(), None, now=now, gap=gap, owner_returned=False,
        activity_hint="", user_active=user_active, owner_state=owner_state,
        companion={"valence": 0.0, "arousal": 0.5},
        suspicion=suspicion, evidence_mismatch=0, presence_state=presence_state)


# ── 1. 在场 → presence 二值映射 ─────────────────────────────────────────

def test_at_computer_states_map_to_active(monkeypatch):
    """真实在场的每个状态名都要映射成 mood_engine 认识的 "active"。"""
    mod = _her_heart_module()
    plugin = mod.HerHeartPlugin
    captured = _stub_compute(monkeypatch)
    states = sorted(mod.OWNER_AT_COMPUTER_STATES)
    assert states, "OWNER_AT_COMPUTER_STATES 不能为空"
    for state in states:
        _enrich(plugin, presence_state=state)
        assert captured["situation"]["presence"] == "active", state


def test_absent_and_unknown_map_to_away(monkeypatch):
    plugin = _plugin_class()
    captured = _stub_compute(monkeypatch)
    for state in ("absent", "long_absent", "", "unknown", "乱七八糟"):
        _enrich(plugin, presence_state=state)
        assert captured["situation"]["presence"] == "away", state


def test_user_active_window_cannot_fake_presence(monkeypatch):
    """10 分钟内聊过（user_active=True）不能替代真实在场。"""
    plugin = _plugin_class()
    captured = _stub_compute(monkeypatch)
    _enrich(plugin, gap=7 * 3600, user_active=True, presence_state="absent")
    assert captured["situation"]["presence"] == "away"


# ── 2. 端到端：冷落段 / 沉默加速在生产可达 ─────────────────────────────

def test_real_presence_with_long_silence_reaches_sulky():
    """真实在场 + 沉默 7 小时 → 冷落段触发：sulky、valence 明显降低。"""
    plugin = _plugin_class()
    out = _enrich(plugin, gap=7 * 3600, presence_state="busy_active")
    assert out["mood"] == "sulky"
    # -0.20（冷落）- 0.189（沉默加速）- 0.0525（怀疑来源）≈ -0.44
    assert out["valence_signed"] <= -0.20
    sources = {item["source"] for item in out["sources"]}
    assert "被冷落" in sources
    assert "沉默加速" in sources
    assert "闹别扭" in out["attitude_to_owner"]


def test_absent_owner_does_not_trigger_cold_shoulder():
    """人不在场：同样沉默 7 小时也不闹别扭（valence 保持中性）。"""
    plugin = _plugin_class()
    out = _enrich(plugin, gap=7 * 3600, presence_state="absent")
    assert out["mood"] == "calm"
    assert out["valence_signed"] == pytest.approx(0.0)
    assert "被冷落" not in {item["source"] for item in out["sources"]}


def test_recent_chat_window_does_not_trigger_cold_shoulder():
    """旧 bug 路径：user_active=True 但人不在场 → 仍不触发冷落。"""
    plugin = _plugin_class()
    out = _enrich(plugin, gap=7 * 3600, user_active=True, presence_state="absent")
    assert out["mood"] == "calm"
    assert out["valence_signed"] == pytest.approx(0.0)


def test_owner_working_still_blocks_cold_shoulder():
    """主人交代在上班：真实在场 + 长沉默也不闹别扭（原有守卫不回归）。"""
    plugin = _plugin_class()
    out = _enrich(plugin, gap=7 * 3600, owner_state="working",
                  presence_state="busy_active")
    assert out["mood"] == "calm"
    assert out["valence_signed"] == pytest.approx(0.0)
    assert "被冷落" not in {item["source"] for item in out["sources"]}
