# -*- coding: utf-8 -*-
"""H03 性格参数单测：``engine/heart/traits.py`` + [S1] 接线 + 宿主读配置。

覆盖 PLAN 第 5 节 H03：
1. ``normalize_traits``：缺省全 0.5；脏值 / 字符串 / NaN / 未知键都不炸、收敛到 0~1。
2. ``tier_of``：缺省 / 乱写 → ``real``；``gentle`` / ``harsh`` 原样。
3. ``allows``：gentle 全否，real / harsh 全开，未知 feature 一律否。
4. ``heart_step`` [S1]：frame 里落 ``traits`` / ``tier``，inner 记账写清参数与允许项。
5. ``choice.choice_tick``：``perceptions["heart_config"]`` 经 signals 传进心层。
6. ``innerlog`` 的 heart 摘要带 ``traits`` / ``tier``。
7. 宿主 ``_reload_heart_config``：读 ``[heart]`` 段；配置读不到 → 空段（默认 0.5 / real）。
"""

from __future__ import annotations

import asyncio
import os
import sys
import types

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE_DIR = os.path.dirname(_HERE)
_PLUGIN_ROOT = os.path.dirname(_ENGINE_DIR)
_PLUGINS_DIR = os.path.dirname(_PLUGIN_ROOT)
for _path in (_ENGINE_DIR, _PLUGIN_ROOT, _PLUGINS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from engine import choice, innerlog  # noqa: E402
from engine.heart import heart_step, build_signals  # noqa: E402
from engine.heart import traits as traits_mod  # noqa: E402


# ── 1. normalize_traits ──────────────────────────────────────────────
def test_default_traits_all_half():
    for cfg in (None, {}, "not-a-dict", []):
        out = traits_mod.normalize_traits(cfg)
        assert set(out) == set(traits_mod.TRAITS)
        assert out == traits_mod.DEFAULT_TRAITS
        assert all(value == 0.5 for value in out.values())
    # 返回的是新字典，不把默认表改脏
    out = traits_mod.normalize_traits({"clingy": 0.9})
    out["grudge"] = 999
    assert traits_mod.DEFAULT_TRAITS["grudge"] == 0.5


def test_normalize_traits_clamps_and_ignores_dirty():
    out = traits_mod.normalize_traits({
        "clingy": 1.7,
        "grudge": -0.3,
        "pride": "0.8",
        "volatility": "abc",
        "security": None,
        "expressive": float("nan"),
        "unknown": 0.9,
    })
    assert out["clingy"] == 1.0
    assert out["grudge"] == 0.0
    assert out["pride"] == 0.8
    assert out["volatility"] == 0.5
    assert out["security"] == 0.5
    assert out["expressive"] == 0.5
    assert "unknown" not in out


# ── 2. tier_of ───────────────────────────────────────────────────────
def test_tier_of_default_and_valid():
    assert traits_mod.tier_of(None) == "real"
    assert traits_mod.tier_of({}) == "real"
    assert traits_mod.tier_of({"tier": ""}) == "real"
    assert traits_mod.tier_of({"tier": "gentle"}) == "gentle"
    assert traits_mod.tier_of({"tier": "HARSH"}) == "harsh"
    assert traits_mod.tier_of({"tier": " gentle "}) == "gentle"
    assert traits_mod.tier_of({"tier": "savage"}) == "real"
    assert traits_mod.tier_of({"tier": 123}) == "real"


# ── 3. allows ────────────────────────────────────────────────────────
def test_allows_gates():
    assert traits_mod.FEATURES == ("probe_test", "evidence", "outpour", "quote")
    for feature in traits_mod.FEATURES:
        assert traits_mod.allows("gentle", feature) is False
        assert traits_mod.allows("real", feature) is True
        assert traits_mod.allows("harsh", feature) is True
    # 未知 feature 一律否（宁可不做，也不放开没定义的表达）
    assert traits_mod.allows("real", "unknown") is False
    assert traits_mod.allows("gentle", "") is False
    # 未知 tier / 空 tier 退回真实档口径
    assert traits_mod.allows("savage", "evidence") is True
    assert traits_mod.allows(None, "quote") is True


# ── 4. heart_step [S1] ───────────────────────────────────────────────
def test_heart_step_writes_traits_and_tier():
    sig = build_signals(
        {}, {"heart_config": {"clingy": 0.9, "grudge": 0.2, "tier": "gentle"}},
        {}, 1000.0)
    _, frame = heart_step(None, sig, now=1000.0)
    assert frame["tier"] == "gentle"
    assert frame["traits"]["clingy"] == 0.9
    assert frame["traits"]["grudge"] == 0.2
    assert frame["traits"]["pride"] == 0.5
    assert set(frame["traits"]) == set(traits_mod.TRAITS)
    line = [item for item in frame["inner"] if item.startswith("性格：")]
    assert len(line) == 1
    assert "强度档=gentle" in line[0]
    assert "允许：无" in line[0]


def test_heart_step_defaults_without_config():
    sig = build_signals({}, {}, {}, 1000.0)
    _, frame = heart_step(None, sig, now=1000.0)
    assert frame["tier"] == "real"
    assert frame["traits"] == traits_mod.DEFAULT_TRAITS
    line = [item for item in frame["inner"] if item.startswith("性格：")][0]
    assert "强度档=real" in line
    for feature in traits_mod.FEATURES:
        assert feature in line


def test_step_does_not_mutate_signals_config():
    cfg = {"clingy": 0.9}
    sig = build_signals({}, {"heart_config": cfg}, {}, 1000.0)
    heart_step(None, sig, now=1000.0)
    assert cfg == {"clingy": 0.9}


# ── 5. choice_tick 把 heart_config 送进心层 ──────────────────────────
def test_choice_tick_propagates_heart_config():
    out = choice.choice_tick(
        None,
        {"user_active": True,
         "events": [{"type": "idle", "text": "", "ts": 1000.0}],
         "heart_config": {"grudge": 0.7, "expressive": 0.1, "tier": "harsh"}},
        now=1000.0,
    )
    frame = out["heart_frame"]
    assert frame["traits"]["grudge"] == 0.7
    assert frame["traits"]["expressive"] == 0.1
    assert frame["traits"]["clingy"] == 0.5
    assert frame["tier"] == "harsh"


def test_choice_tick_without_config_uses_defaults():
    out = choice.choice_tick(None, {"events": []}, now=1000.0)
    assert out["heart_frame"]["traits"] == traits_mod.DEFAULT_TRAITS
    assert out["heart_frame"]["tier"] == "real"


# ── 6. innerlog heart 摘要带 traits / tier ───────────────────────────
def test_innerlog_heart_block_carries_traits():
    record = innerlog.make_record(
        now=1000.0, cycle=1, trigger="periodic", persona="示例角色",
        perceptions={}, mood={}, memory={}, state={}, actions=[],
        delivered=[], outlet_detail=[], state_before={},
        heart={"traits": {"clingy": 0.9}, "tier": "gentle", "inner": ["ok"]},
    )
    block = record["heart"]
    assert block["traits"] == {"clingy": 0.9}
    assert block["tier"] == "gentle"
    # 心帧缺字段（老帧 / 手写）→ 空 traits + real，不炸
    block = innerlog._heart_block({"inner": []}, {})
    assert block["traits"] == {}
    assert block["tier"] == "real"


# ── 7. 宿主读 [heart] 配置 ───────────────────────────────────────────
def _plugin_class():
    """装最小宿主 SDK 桩后导入 her_heart，只取类（同 test_heart_host_wiring）。"""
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


class _Recorder:
    """loguru 风格：消息里是 ``{}`` 占位，参数另传。原样记下不格式化。"""

    def __init__(self):
        self.lines = []

    def _add(self, level, message, args):
        self.lines.append((level, "%s %s" % (message, list(args) if args else "")))

    def warning(self, message, *args):
        self._add("warning", message, args)

    def info(self, message, *args):
        self._add("info", message, args)

    def exception(self, message, *args):
        self._add("exception", message, args)


class _FakeConfig:
    def __init__(self, data=None, error=None):
        self._data = data
        self._error = error
        self.calls = []

    async def dump(self, **kwargs):
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return self._data


def _host(config):
    obj = object.__new__(_plugin_class())
    obj.config = config
    obj.logger = _Recorder()
    obj._heart_config = {}
    return obj


def test_reload_heart_config_success():
    obj = _host(_FakeConfig({
        "plugin": {"id": "her_heart"},
        "heart": {"clingy": 0.8, "grudge": 0.3, "tier": "harsh"},
    }))
    asyncio.run(obj._reload_heart_config())
    assert obj._heart_config == {"clingy": 0.8, "grudge": 0.3, "tier": "harsh"}
    # 读的是宿主配置（带超时），且只认 [heart] 段
    assert obj.config.calls and "timeout" in obj.config.calls[0]
    assert any("clingy" in line for _level, line in obj.logger.lines)


def test_reload_heart_config_missing_section_is_empty():
    obj = _host(_FakeConfig({"plugin": {"id": "her_heart"}}))
    asyncio.run(obj._reload_heart_config())
    assert obj._heart_config == {}


def test_reload_heart_config_failure_keeps_defaults():
    obj = _host(_FakeConfig(error=RuntimeError("boom")))
    asyncio.run(obj._reload_heart_config())
    assert obj._heart_config == {}
    assert any(level == "warning" and "RuntimeError" in line
               for level, line in obj.logger.lines)
    # 读不到配置 → 心层照常按 0.5 / real 跑
    _, frame = heart_step(
        None, build_signals({}, {"heart_config": obj._heart_config}, {}, 1.0), now=1.0)
    assert frame["traits"] == traits_mod.DEFAULT_TRAITS
    assert frame["tier"] == "real"


def test_reload_heart_config_tolerates_non_dict_dump():
    obj = _host(_FakeConfig(None))
    asyncio.run(obj._reload_heart_config())
    assert obj._heart_config == {}


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
