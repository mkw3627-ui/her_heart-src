# -*- coding: utf-8 -*-
"""前台窗口识别修复（2026-11-12）单测。

修「活动流 100% 记成 N.E.K.O.exe」根因：window.list 现在带 foreground 标志，
采样器优先取 foreground=true 的窗口；字段缺失 / 旧版调用方时退回原「第一个非
最小化窗口」逻辑。只测纯函数，不连宿主、不读文件、不联网。
"""
from __future__ import annotations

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


def _import_her_heart():
    """装最小 ``plugin.sdk.plugin`` 桩后导入 her_heart，返回模块对象（同 test_activity_stream 的做法）。"""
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
    had_module = "her_heart" in sys.modules
    sys.modules.update({"plugin": types.ModuleType("plugin"),
                        "plugin.sdk": types.ModuleType("plugin.sdk"),
                        "plugin.sdk.plugin": sdk_plugin})
    try:
        import her_heart  # noqa: PLC0415 - 只在装了桩之后导入
    except Exception as exc:  # pragma: no cover - 宿主 SDK 完全不可用时跳过
        pytest.skip("宿主 SDK 不可用：%s" % type(exc).__name__)
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
    module = sys.modules["her_heart"]
    if not had_module:
        sys.modules.pop("her_heart", None)
    return module


def _pick_front_window():
    return _import_her_heart()._pick_front_window


def _parse_windows():
    module = _import_her_heart()
    cls = module.HerHeartPlugin
    return cls._parse_windows


# ── 分支一：foreground=true 被优先选中 ──────────────────────────────────

def test_pick_front_prefers_foreground_even_when_later_in_list():
    """置顶窗口（N.E.K.O）排最前，真实前台（chrome）在后面 → 仍选 chrome。"""
    windows = [
        {"app": "N.E.K.O.exe", "title": "示例角色", "minimized": False, "foreground": False},
        {"app": "chrome.exe", "title": "GitHub", "minimized": False, "foreground": True},
        {"app": "QQ.exe", "title": "群聊", "minimized": False, "foreground": False},
    ]
    assert _pick_front_window()(windows)["app"] == "chrome.exe"


def test_pick_front_prefers_foreground_over_first_non_minimized():
    """foreground=true 窗口即使排第二，也压过排第一的非最小化窗口。"""
    windows = [
        {"app": "msedge.exe", "title": "A", "minimized": False},
        {"app": "explorer.exe", "title": "B", "minimized": False, "foreground": True},
    ]
    assert _pick_front_window()(windows)["app"] == "explorer.exe"


def test_pick_front_foreground_window_may_be_minimized_false():
    """foreground 标志本身独立于 minimized：只信 foreground 这一维。"""
    windows = [
        {"app": "a.exe", "minimized": False, "foreground": False},
        {"app": "b.exe", "minimized": False, "foreground": True},
    ]
    assert _pick_front_window()(windows)["app"] == "b.exe"


# ── 分支二：字段缺失时退回原逻辑 ──────────────────────────────────────

def test_pick_front_missing_foreground_falls_back_to_first_non_minimized():
    """旧版调用方没有 foreground 字段 → 退回「第一个非最小化窗口」。"""
    windows = [
        {"app": "a.exe", "title": "最小化的", "minimized": True},
        {"app": "b.exe", "title": "可见的", "minimized": False},
    ]
    assert _pick_front_window()(windows)["app"] == "b.exe"


def test_pick_front_no_foreground_all_minimized_falls_back_to_first():
    """没有 foreground 且全最小化 → 退回第一个窗口（原逻辑）。"""
    windows = [
        {"app": "a.exe", "minimized": True},
        {"app": "b.exe", "minimized": True},
    ]
    assert _pick_front_window()(windows)["app"] == "a.exe"


def test_pick_front_empty_or_non_list_returns_none():
    assert _pick_front_window()([]) is None
    assert _pick_front_window()(None) is None
    assert _pick_front_window()({"windows": []}) is None


def test_pick_front_ignores_non_dict_rows():
    """列表里混入非 dict 行不影响选取。"""
    windows = [None, {"app": "c.exe", "minimized": False, "foreground": True}, 42]
    assert _pick_front_window()(windows)["app"] == "c.exe"


# ── _parse_windows 透传 foreground 标志 ────────────────────────────────

def _observe_result(windows):
    return {
        "status": "ok",
        "observations": [{"features": {"windows": windows, "total": len(windows)}}],
    }


def test_parse_windows_keeps_foreground_flag():
    parsed = _parse_windows()(None, _observe_result([
        {"app": "chrome.exe", "title": "x", "minimized": False, "foreground": True},
        {"app": "N.E.K.O.exe", "title": "示例角色", "minimized": False, "foreground": False},
    ]))
    assert parsed is not None
    assert parsed["windows"][0]["foreground"] is True
    assert parsed["windows"][1]["foreground"] is False


def test_parse_windows_missing_foreground_defaults_false():
    """旧版 window.list 没给 foreground → 默认 False，采样器退回原逻辑。"""
    parsed = _parse_windows()(None, _observe_result([
        {"app": "a.exe", "title": "x", "minimized": False},
    ]))
    assert parsed is not None
    assert parsed["windows"][0]["foreground"] is False


def test_parse_windows_bad_shape_returns_none():
    assert _parse_windows()(None, {"status": "denied"}) is None
    assert _parse_windows()(None, {}) is None
    assert _parse_windows()(None, None) is None
