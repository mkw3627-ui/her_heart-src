# -*- coding: utf-8 -*-
"""活动记忆流（第一期第一单）单测。

不连宿主、不联网：``activity_stream`` 是纯函数，``_activity_context``
用 ``object.__new__`` 造一个只带 ``_data_dir`` / ``_activity_cursor`` 的壳来测。
覆盖 4 条指定用例：写入 / 游标增量读 / 同 app 连贯段合并 / 空流与异常不抛。
"""
from __future__ import annotations

import json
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

import activity_stream  # noqa: E402


def _plugin_class():
    """装最小 ``plugin.sdk.plugin`` 桩后导入 her_heart（同 test_derive 的做法）。"""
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
    had_module = "her_heart" in sys.modules
    sys.modules.update({"plugin": types.ModuleType("plugin"),
                        "plugin.sdk": types.ModuleType("plugin.sdk"),
                        "plugin.sdk.plugin": sdk_plugin})
    try:
        import her_heart  # noqa: PLC0415 - 只在装了桩之后导入
        import her_heart.engine.activity_stream  # noqa: F401,PLC0415
    except Exception as exc:  # pragma: no cover - 宿主 SDK 完全不可用时跳过
        pytest.skip("宿主 SDK 不可用：%s" % type(exc).__name__)
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
    cls = sys.modules["her_heart"].HerHeartPlugin
    if not had_module:
        sys.modules.pop("her_heart", None)
    return cls


def _shell(tmp_path):
    obj = object.__new__(_plugin_class())
    obj._data_dir = tmp_path
    obj._activity_cursor = {}
    return obj


def _write_lines(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


# 1. post 写入成功，文件里有记录
def test_post_writes_record(tmp_path):
    p = tmp_path / "activity_stream.jsonl"
    ok = activity_stream.post(app="Code", title="derive.py", media="",
                              idle_s=0.0, path=p)
    assert ok is True
    lines = p.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    obj = json.loads(lines[0])
    assert obj["schema"] == activity_stream.SCHEMA
    assert obj["app"] == "Code" and obj["title"] == "derive.py"


# 2. read_since 游标读 / 增量读
def test_read_since_cursor_incremental(tmp_path):
    p = tmp_path / "activity_stream.jsonl"
    activity_stream.post(app="Code", title="a", media="", idle_s=0.0, path=p)
    activity_stream.post(app="Chrome", title="b", media="", idle_s=0.0, path=p)

    first, cursor = activity_stream.read_since({}, path=p)
    assert len(first) == 2
    assert cursor["offset"] > 0

    again, cursor2 = activity_stream.read_since(cursor, path=p)
    assert again == []
    assert cursor2["offset"] == cursor["offset"]

    activity_stream.post(app="Music", title="c", media="", idle_s=0.0, path=p)
    delta, _ = activity_stream.read_since(cursor, path=p)
    assert [item["app"] for item in delta] == ["Music"]


# 3. _activity_context 合并同 app 连贯段 → 2 段
def test_activity_context_merges_segments(tmp_path):
    path = tmp_path / "activity_stream.jsonl"
    base = 1000.0
    _write_lines(path, [
        {"schema": activity_stream.SCHEMA, "ts": base, "app": "Code", "title": "a"},
        {"schema": activity_stream.SCHEMA, "ts": base + 60, "app": "Code", "title": "b"},
        {"schema": activity_stream.SCHEMA, "ts": base + 120, "app": "Code", "title": "c"},
        {"schema": activity_stream.SCHEMA, "ts": base + 180, "app": "Chrome", "title": "d"},
    ])
    ctx = _shell(tmp_path)._activity_context()
    lines = ctx.splitlines()
    assert len(lines) == 2
    assert "在 Code" in lines[0] and "在 Chrome" in lines[1]
    assert "约 2 分钟" in lines[0]


# 3.5 _activity_context 把 media（在听/在看）拼进轨迹，不裁掉这一维
def test_activity_context_includes_media(tmp_path):
    path = tmp_path / "activity_stream.jsonl"
    base = 1000.0
    _write_lines(path, [
        {"schema": activity_stream.SCHEMA, "ts": base, "app": "Code", "title": "a",
         "media": "music:星海远航"},
        {"schema": activity_stream.SCHEMA, "ts": base + 60, "app": "Code", "title": "b",
         "media": "music:星海远航"},
        {"schema": activity_stream.SCHEMA, "ts": base + 120, "app": "Code", "title": "c",
         "media": "music:One Loving Day"},
    ])
    ctx = _shell(tmp_path)._activity_context()
    assert "music:星海远航" in ctx
    assert "music:One Loving Day" in ctx
    # 连续同 media 去重：星海远航只出现一次
    assert ctx.count("music:星海远航") == 1


# 4. 空流返回空串；异常不抛
def test_activity_context_empty_and_error(tmp_path):
    assert _shell(tmp_path)._activity_context() == ""
    assert _shell(tmp_path / "not-a-dir")._activity_context() == ""

    obj = object.__new__(_plugin_class())
    obj._data_dir = object()  # `/` 会抛 TypeError → 必须被吞掉
    obj._activity_cursor = {}
    assert obj._activity_context() == ""
