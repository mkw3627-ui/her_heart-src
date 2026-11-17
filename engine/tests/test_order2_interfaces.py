# -*- coding: utf-8 -*-
"""第一期第二单（@小肥鱼v4pro）4 个改动点单测。

1. ``_lookup_fact_for_derive`` 扩到 5 个只读查证入口（顺序 / 参数 / 返回值）
2. derive 带活动轨迹：``build_prompt`` / ``derive_candidate`` / ``_derive_reply_candidate``
3. ``activity_stream.read_tail`` 读尾部最近 N 条
4. ``_situation`` 补采音频三接口（scene / lyrics / video_speech），软失败不覆盖现有 audio

不连宿主、不联网、不写 recent.json：宿主 SDK 用最小桩，跨插件入口用假回复。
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
import derive  # noqa: E402


def _plugin_class():
    """装最小 ``plugin.sdk`` 桩后导入 her_heart（同 test_derive 的做法）。"""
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
        import her_heart.engine.derive  # noqa: F401,PLC0415
    except Exception as exc:  # pragma: no cover - 宿主 SDK 完全不可用时跳过
        pytest.skip("宿主 SDK 不可用：%s" % type(exc).__name__)
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
    # 本模块的 ``_situation`` 要在调用时还能 ``from .engine import activity_stream``：
    # 暂时把 her_heart 留在 sys.modules，模块结束后由 ``_cleanup_shim`` 摘掉，
    # 免得影响后面「真实 SDK 才跑」的用例（保持基线 2 skipped）。
    return sys.modules["her_heart"].HerHeartPlugin


@pytest.fixture(scope="module", autouse=True)
def _cleanup_shim():
    yield
    for name in [n for n in list(sys.modules) if n == "her_heart" or n.startswith("her_heart.")]:
        sys.modules.pop(name, None)


def _ev(event_type, text="", ts=1000.0, **extra):
    item = {"type": event_type, "text": text, "ts": ts}
    item.update(extra)
    return item


# ── 1. _lookup_fact_for_derive：5 个只读查证入口 ──────────────────────────

def _lookup_fake(plugin, replies, raise_entries=()):
    fake = types.SimpleNamespace()
    calls = []

    def call_entry(self, entry, args=None, timeout=2.0):
        calls.append((entry, dict(args or {})))
        if entry in raise_entries:
            raise RuntimeError("boom")
        return replies.get(entry)

    fake._call_entry = types.MethodType(call_entry, fake)
    fake._info_result = plugin._info_result
    return fake, calls


EXPECTED_ENTRIES = [
    "browser_history_insights:history_analyze_now",
    "browser_history_insights:process_status_now",
    "browser_history_insights:browser_tabs_now",
    "browser_history_insights:cog_observe_v1",
    "browser_history_insights:web_research_search_v1",
]


def test_lookup_fact_tries_five_entries_in_order():
    plugin = _plugin_class()
    text = "我最近在干嘛"
    fake, calls = _lookup_fake(plugin, {
        "browser_history_insights:web_research_search_v1":
            {"status": "ok", "summary": "公开来源：三条候选"},
    })
    got = plugin._lookup_fact_for_derive(fake, text)
    assert got == "公开来源：三条候选"
    assert [c[0] for c in calls] == EXPECTED_ENTRIES
    assert calls[2] == ("browser_history_insights:browser_tabs_now", {})
    assert calls[3] == ("browser_history_insights:cog_observe_v1",
                        {"capability_id": "window.list"})
    assert calls[4] == ("browser_history_insights:web_research_search_v1",
                        {"query": text[:120]})


def test_lookup_fact_uses_browser_tabs_when_earlier_fail():
    plugin = _plugin_class()
    fake, calls = _lookup_fake(plugin, {
        "browser_history_insights:history_analyze_now": {"status": "denied"},
        "browser_history_insights:process_status_now": None,
        "browser_history_insights:browser_tabs_now":
            {"ok": True, "summary": "标签页：三个技术文档"},
    })
    got = plugin._lookup_fact_for_derive(fake, "看看我最近开的页面")
    assert got == "标签页：三个技术文档"
    assert [c[0] for c in calls] == EXPECTED_ENTRIES[:3], "命中后不再往后查"


def test_lookup_fact_exceptions_do_not_stop_later_entries():
    plugin = _plugin_class()
    fake, calls = _lookup_fake(
        plugin,
        {"browser_history_insights:web_research_search_v1":
            {"status": "ok", "summary": "兜底来的"}},
        raise_entries=set(EXPECTED_ENTRIES[:4]),
    )
    assert plugin._lookup_fact_for_derive(fake, "查一下") == "兜底来的"
    assert len(calls) == 5


# ── 2. derive 带活动轨迹 ─────────────────────────────────────────────────

ACTIVITY = "18:20~18:30 在 Code（derive.py），约 10 分钟"


def test_build_prompt_includes_activity_trail():
    prompt = derive.build_prompt("今天数据同步好了", activity_context=ACTIVITY)
    assert "主人最近的活动轨迹（从早到晚）：" in prompt
    assert ACTIVITY in prompt
    assert "不是要你复述" in prompt


def test_build_prompt_without_activity_keeps_old_template():
    prompt = derive.build_prompt("今天数据同步好了")
    assert "主人最近的活动轨迹" not in prompt


def test_build_prompt_truncates_activity_to_400_chars():
    prompt = derive.build_prompt("今天数据同步好了", activity_context="忙" * 800)
    assert prompt.count("忙") == 400


def test_derive_candidate_passes_activity_into_prompt():
    seen = {}

    def model(prompt):
        seen["prompt"] = prompt
        return json.dumps({"should_derive": True, "reply_hint": "问问写到哪了"})

    spec = derive.derive_candidate(
        text="今天数据同步好了", activity_context=ACTIVITY, model_fn=model)
    assert spec is not None and "写到哪" in spec["reason"]
    assert ACTIVITY in seen["prompt"]


def test_derive_reply_candidate_wires_activity_context():
    plugin = _plugin_class()
    fake = types.SimpleNamespace()
    prompts = []
    fake._derive_completion = lambda prompt: (
        prompts.append(prompt) or json.dumps(
            {"should_derive": True, "reply_hint": "顺着代码进度接一句"}))
    fake._lookup_fact_for_derive = lambda text: ""
    fake._activity_context = lambda: ACTIVITY
    fake._companion_affect = lambda: None
    payload = {
        "events": [_ev("user_message", "今天数据同步好了", origin="user_text")],
        "mood": {},
        "situation": {},
    }
    obs = {"errors": [], "recent_dialog": []}
    spec = plugin._derive_reply_candidate(fake, payload, obs, {"pending_asks": {}})
    assert spec is not None and spec["action"] == "speak.derive"
    assert ACTIVITY in prompts[0]
    assert obs["errors"] == []


def test_derive_reply_candidate_activity_failure_is_soft():
    plugin = _plugin_class()
    fake = types.SimpleNamespace()
    prompts = []

    def boom():
        raise RuntimeError("activity stream broken")

    fake._derive_completion = lambda prompt: (
        prompts.append(prompt) or json.dumps(
            {"should_derive": True, "reply_hint": "问她忙完没有"}))
    fake._lookup_fact_for_derive = lambda text: ""
    fake._activity_context = boom
    fake._companion_affect = lambda: None
    payload = {
        "events": [_ev("user_message", "今天数据同步好了", origin="user_text")],
        "mood": {},
        "situation": {},
    }
    obs = {"errors": [], "recent_dialog": []}
    spec = plugin._derive_reply_candidate(fake, payload, obs, {"pending_asks": {}})
    assert spec is not None, "活动流失败不许打断 derive"
    assert "主人最近的活动轨迹" not in prompts[0]
    assert obs["errors"] == ["activity_context: RuntimeError"]


# ── 3. activity_stream.read_tail ─────────────────────────────────────────

def _write_stream(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _rows(n):
    return [{"schema": activity_stream.SCHEMA, "ts": 1000.0 + i,
             "app": "Code", "title": "f%d" % i} for i in range(n)]


def test_read_tail_returns_last_n(tmp_path):
    p = tmp_path / "activity_stream.jsonl"
    _write_stream(p, _rows(5))
    got = activity_stream.read_tail(3, path=p)
    assert [item["title"] for item in got] == ["f2", "f3", "f4"]


def test_read_tail_default_returns_all_when_short(tmp_path):
    p = tmp_path / "activity_stream.jsonl"
    _write_stream(p, _rows(5))
    assert len(activity_stream.read_tail(path=p)) == 5


def test_read_tail_clamps_and_tolerates_bad_lines(tmp_path):
    p = tmp_path / "activity_stream.jsonl"
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("not json\n")
        fh.write(json.dumps({"schema": "other", "title": "不该算"}) + "\n")
        for row in _rows(2):
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    assert [item["title"] for item in activity_stream.read_tail(0, path=p)] == ["f1"]
    assert len(activity_stream.read_tail(999, path=p)) == 2
    assert activity_stream.read_tail(3, path=tmp_path / "missing.jsonl") == []


# ── 4. _situation 音频三接口 ─────────────────────────────────────────────

AUDIO_REPLY = {
    "ok": True, "available": True,
    "current_song": {"title": "晴天", "artist": "周杰伦"},
}
SCENE_REPLY = {"ok": True, "scene": {"kind": "music", "verified": True},
               "video_available": False}
LYRICS_REPLY = {"ok": True, "songs": [
    {"current": False, "display_lines": ["旧歌"]},
    {"current": True, "display_lines": ["故事的小黄花", "从出生那年就飘着",
                                        "教室的那一间", "我怎么看不见", "第五行"]},
]}
LIVE_REPLY = {"ok": True, "scene_kind": "video",
              "video_speech_candidates": [
                  {"at_s": 1.0, "text_candidate": "第一句"},
                  {"at_s": 2.0, "text_candidate": "第二句"},
                  {"at_s": 3.0, "text_candidate": "第三句"},
                  {"at_s": 4.0, "text_candidate": "第四句"},
                  {"at_s": 5.0, "text_candidate": "第五句"},
              ]}


def _situation_host(replies, raising=()):
    fake = types.SimpleNamespace(
        calls=[],
        replies=replies,
        raising=set(raising),
        _situation_cache={},
        _situation_seen={},
        _last_self_play={},
    )

    def call_entry(self, entry_id, args=None, timeout=2.0):
        self.calls.append(entry_id)
        if entry_id in self.raising:
            raise RuntimeError("entry broken")
        return self.replies.get(entry_id)

    fake._call_entry = types.MethodType(call_entry, fake)
    return fake


def _run_situation(cls, fake, now=1_800_000_000.0):
    return types.MethodType(cls._situation, fake)(
        now, permissions={"ok": True, "switches": {}})


def test_situation_audio_three_interfaces_merge_into_existing_audio():
    cls = _plugin_class()
    fake = _situation_host({
        "browser_history_insights:presence_status_v1": None,
        "music_perception:get_ai_auditory_context": AUDIO_REPLY,
        "music_perception:get_media_scene": SCENE_REPLY,
        "music_perception:get_live_lyrics": LYRICS_REPLY,
        "music_perception:get_live_audio_content": LIVE_REPLY,
        "browser_history_insights:video_status": None,
        "neko_video:video_status": None,
    })
    data = _run_situation(cls, fake)
    audio = data["parts"]["audio"]
    # 现有字段不被覆盖
    assert audio["title"] == "晴天" and audio["artist"] == "周杰伦"
    assert audio["scene_kind"] == "music"
    assert audio["lyrics"] == ["故事的小黄花", "从出生那年就飘着",
                               "教室的那一间", "我怎么看不见"]
    assert [c["text_candidate"] for c in audio["video_speech"]] == [
        "第一句", "第二句", "第三句", "第四句"]
    assert data["errors"] == []
    assert "music_perception:get_media_scene" in fake.calls


def test_situation_audio_new_fields_without_auditory_context():
    cls = _plugin_class()
    fake = _situation_host({
        "browser_history_insights:presence_status_v1": None,
        "music_perception:get_ai_auditory_context": None,
        "music_perception:get_media_scene": SCENE_REPLY,
        "music_perception:get_live_lyrics": None,
        "music_perception:get_live_audio_content": LIVE_REPLY,
        "browser_history_insights:video_status": None,
        "neko_video:video_status": None,
    })
    audio = _run_situation(cls, fake)["parts"]["audio"]
    assert audio["scene_kind"] == "music"
    assert audio["video_speech"]
    assert "lyrics" not in audio


def test_situation_audio_interfaces_fail_soft():
    cls = _plugin_class()
    fake = _situation_host({
        "browser_history_insights:presence_status_v1": None,
        "music_perception:get_ai_auditory_context": AUDIO_REPLY,
        "browser_history_insights:video_status": None,
        "neko_video:video_status": None,
    }, raising=("music_perception:get_media_scene",
                "music_perception:get_live_lyrics",
                "music_perception:get_live_audio_content"))
    data = _run_situation(cls, fake)
    audio = data["parts"]["audio"]
    assert audio["title"] == "晴天", "三接口失败不影响原有 audio"
    assert not audio.get("scene_kind"), "原有 audio 的 scene_kind 保持空串"
    assert "lyrics" not in audio and "video_speech" not in audio
    assert data["errors"] == ["audio_scene: RuntimeError",
                              "audio_lyrics: RuntimeError",
                              "audio_live: RuntimeError"]
