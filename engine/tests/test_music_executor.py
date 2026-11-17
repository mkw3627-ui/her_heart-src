# -*- coding: utf-8 -*-
"""engine/music.py 执行器补测：build_play_kwargs / execute_music_play。

红线：进程内绝不真实播放 / 联网。``search`` 与 ``push`` 全部是记录参数的内存桩，
被测函数只负责「组装宿主认识的消息」和「解析回执」。

覆盖：
- build_play_kwargs：相对 / 绝对 url、缺省 name/artist、description、priority、
  source / message_type、event_id 前缀、target_lanlan 的三种边界（空 / 正常 / 超长）。
- execute_music_play：正常提交、query 回落与去空白、无 query、search 失败（含 None）、
  无 track 走缺省、push 未接受（False / 非 dict）。
"""

import os
import sys

import pytest

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from engine.music import build_play_kwargs, execute_music_play  # noqa: E402

TRACK = {"url": "/api/music/play/netease/1490425692", "name": "Prelude", "artist": "Tyler"}
BASE = "http://127.0.0.1:48911/"


class Recorder(object):
    """search / push 的内存桩：只记录调用，不做任何 IO。"""

    def __init__(self, found=None, receipt=None):
        self.found = found
        self.receipt = receipt
        self.calls = []

    def search(self, query):
        self.calls.append({"fn": "search", "query": query})
        return self.found

    def push(self, **kwargs):
        self.calls.append({"fn": "push", "kwargs": kwargs})
        return self.receipt


# ══════════════════════════════════════════════════════════════════════
# build_play_kwargs：字段组装
# ══════════════════════════════════════════════════════════════════════

def test_build_kwargs_relative_url_joined_with_base():
    kw = build_play_kwargs(TRACK, BASE, "her_heart", "示例角色")
    assert kw["metadata"]["url"] == BASE.rstrip("/") + TRACK["url"]
    assert kw["metadata"]["name"] == "Prelude"
    assert kw["metadata"]["artist"] == "Tyler"
    assert kw["description"] == "🎵 Prelude - Tyler"
    assert kw["message_type"] == "music_play_url"
    assert kw["source"] == "her_heart"
    assert kw["priority"] == 9
    assert kw["target_lanlan"] == "示例角色"


def test_build_kwargs_absolute_url_is_untouched():
    track = {"url": "https://example.invalid/a.mp3", "name": "A", "artist": ""}
    kw = build_play_kwargs(track, BASE, "her_heart")
    assert kw["metadata"]["url"] == "https://example.invalid/a.mp3"
    assert kw["metadata"]["artist"] == "未知艺术家"
    assert kw["description"] == "🎵 A"


def test_build_kwargs_defaults_when_track_is_empty():
    kw = build_play_kwargs({}, BASE, "her_heart")
    assert kw["metadata"]["name"] == "未知歌曲"
    assert kw["metadata"]["artist"] == "未知艺术家"
    assert kw["metadata"]["url"] == ""
    assert kw["description"] == "🎵 未知歌曲"


def test_build_kwargs_event_id_prefix():
    kw = build_play_kwargs(TRACK, BASE, "her_heart")
    assert kw["metadata"]["event_id"].startswith("her_heart_")
    assert len(kw["metadata"]["event_id"]) > len("her_heart_")


@pytest.mark.parametrize("target,expected", [
    ("", False),
    ("示例角色", True),
    ("梦" * 80, True),
    ("梦" * 81, False),
])
def test_build_kwargs_target_lanlan_bounds(target, expected):
    kw = build_play_kwargs(TRACK, BASE, "her_heart", target)
    assert ("target_lanlan" in kw) is expected


# ══════════════════════════════════════════════════════════════════════
# execute_music_play：正常路径
# ══════════════════════════════════════════════════════════════════════

def test_execute_success():
    rec = Recorder(found={"ok": True, "track": TRACK}, receipt={"submitted": True})
    out = execute_music_play({"action": "music.play", "query": ""},
                             search=rec.search, push=rec.push,
                             base_url=BASE, source="her_heart",
                             target_lanlan="示例角色", query="周杰伦")
    assert out["ok"] is True
    assert out["submitted"] is True
    assert out["error"] == ""
    assert out["track"] == {"name": "Prelude", "artist": "Tyler"}
    assert out["url"] == BASE.rstrip("/") + TRACK["url"]
    assert out["receipt"] == {"submitted": True}
    assert [c["fn"] for c in rec.calls] == ["search", "push"]
    assert rec.calls[0]["query"] == "周杰伦"
    pushed = rec.calls[1]["kwargs"]
    # event_id 每次随机，逐字段对照而不是整字典相等。
    assert pushed["metadata"]["url"] == out["url"]
    assert pushed["metadata"]["name"] == "Prelude"
    assert pushed["metadata"]["artist"] == "Tyler"
    assert pushed["message_type"] == "music_play_url"
    assert pushed["source"] == "her_heart"
    assert pushed["target_lanlan"] == "示例角色"


def test_execute_query_falls_back_to_plan_and_strips():
    rec = Recorder(found={"ok": True, "track": TRACK}, receipt={"submitted": True})
    execute_music_play({"action": "music.play", "query": "  想听你唱歌  "},
                       search=rec.search, push=rec.push,
                       base_url=BASE, source="her_heart")
    assert rec.calls[0]["query"] == "想听你唱歌"


def test_execute_without_track_uses_defaults():
    rec = Recorder(found={"ok": True}, receipt={"submitted": True})
    out = execute_music_play({"action": "music.play", "query": "随便"},
                             search=rec.search, push=rec.push,
                             base_url=BASE, source="her_heart")
    assert out["ok"] is True
    assert out["track"] == {"name": "未知歌曲", "artist": "未知艺术家"}
    assert out["url"] == ""


# ══════════════════════════════════════════════════════════════════════
# execute_music_play：降级 / 失败
# ══════════════════════════════════════════════════════════════════════

def test_execute_no_query_returns_early():
    rec = Recorder()
    out = execute_music_play({"action": "music.play"}, search=rec.search, push=rec.push,
                             base_url=BASE, source="her_heart", query="   ")
    assert out == {"ok": False, "error": "no query", "submitted": False}
    assert rec.calls == []


@pytest.mark.parametrize("found,error", [
    ({"ok": False, "error": "no track"}, "no track"),
    ({"ok": False}, "search failed"),
    ({}, "search failed"),
    (None, "search failed"),
])
def test_execute_search_failure(found, error):
    rec = Recorder(found=found, receipt={"submitted": True})
    out = execute_music_play({"action": "music.play", "query": "歌"},
                             search=rec.search, push=rec.push,
                             base_url=BASE, source="her_heart")
    assert out == {"ok": False, "error": error, "submitted": False}
    assert [c["fn"] for c in rec.calls] == ["search"]


@pytest.mark.parametrize("receipt", [{"submitted": False}, {"error": "busy"}, None])
def test_execute_push_not_accepted(receipt):
    rec = Recorder(found={"ok": True, "track": TRACK}, receipt=receipt)
    out = execute_music_play({"action": "music.play", "query": "歌"},
                             search=rec.search, push=rec.push,
                             base_url=BASE, source="her_heart")
    assert out["ok"] is False
    assert out["submitted"] is False
    assert out["error"] == "host did not accept playback push"
    assert out["receipt"] == receipt
