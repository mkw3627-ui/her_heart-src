# -*- coding: utf-8 -*-
"""2026-11-11 判断闸门补完（批次一）：深素材接进感知闸门。

不联网、不连宿主、不读真实策略文件：宿主 SDK 用最小桩，跨插件入口用假回复。
锁定四件事：

1. ``_situation()`` 把 ``get_ai_auditory_context.context`` 取全
   （节拍 / 情绪 / 歌词候选），不再只剩歌名；
2. ``_situation()`` 解析 neko_video 的 ``current_context``
   （简介 / 弹幕高峰 / 热评 / 梗）；
3. 老版本没有 ``current_context``、或者字段形状不对时优雅降级，不崩；
4. ``_call_entry`` 用 ``inspect.signature`` 过滤 ``timeout``，代理不收也不报错。
"""
from __future__ import annotations

import sys
import types
import unittest


def _load_plugin_class():
    """装最小 ``plugin.sdk.plugin`` 桩后导入 her_heart（不依赖真实宿主 SDK）。"""
    if "her_heart" in sys.modules and getattr(
            sys.modules["her_heart"], "_SHIM_LOADED", False):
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


AUDIO_REPLY = {
    "ok": True,
    "available": True,
    "scene_kind": "music",
    "current_song": {"title": "晴天", "artist": "周杰伦"},
    "context": {
        "musical_event_timeline": {
            "beat_times_s": [0.5, 1.29, 2.08],
            "sound_layers": {
                "percussive": "鼓点明显",
                "harmonic": "铺底和弦",
                "percussive_attack_times_s": [0.5, 1.29],
            },
            "lyrics": {
                "status": "asr_hypothesis",
                "timed_cues": [
                    {"text_preview": "故事的小黄花"},
                    {"text_preview": "从出生那年就飘着"},
                    {"text_preview": "故事的小黄花"},  # 重复项要去重
                ],
            },
            "listening_notes": ["每 0.79 秒一拍，节奏偏稳"],
        },
        "auxiliary_feature_estimates": {
            "rhythm_estimate": {"bpm": 96.0},
            "harmonic_hints": {"estimated_key": "C major"},
            "emotion_hint": {"hypothesis": "nostalgic"},
        },
    },
}

VIDEO_REPLY = {
    "video_playing_now": True,
    "last_title": "一个离谱的实验",
    "current_context": {
        "bvid": "BV1xx",
        "title": "一个离谱的实验",
        "intro": "UP 主用家用材料复现了一个离谱实验，最后翻车了。",
        "hotspots": [
            {"at": 12.3, "at_label": "00:12", "count": 45,
             "emotion": "吐槽", "sample": "这也行？"},
            {"t": 88.0, "count": 12, "emotion": "震惊", "sample": "好家伙"},
        ],
        "hot_comments": ["UP 主自己都笑了", "图 + 一句话"],
        "meme_hints": ["离谱", "好家伙"],
    },
}


def _host(replies):
    fake = types.SimpleNamespace(
        calls=[],
        replies=replies,
        _situation_cache={},
        _situation_seen={},
        _last_self_play={},
    )

    def call_entry(self, entry_id, args=None, timeout=2.0):
        self.calls.append(entry_id)
        return self.replies.get(entry_id)

    fake._call_entry = types.MethodType(call_entry, fake)
    return fake


def _situation(cls, fake, now=1_800_000_000.0, switches=None):
    fn = types.MethodType(cls._situation, fake)
    return fn(now, permissions={"ok": True, "switches": switches or {}})


class TestSituationDeepMaterial(unittest.TestCase):
    def test_audio_context_is_taken_in_full(self):
        cls = _load_plugin_class()
        fake = _host({
            "browser_history_insights:presence_status_v1": None,
            "music_perception:get_ai_auditory_context": AUDIO_REPLY,
            "neko_video:video_status": None,
        })
        data = _situation(cls, fake)
        audio = data["parts"]["audio"]
        self.assertTrue(audio["context_summary"], "必须带上可评价的深素材摘要")
        self.assertIn("96", audio["context_summary"])
        self.assertIn("C major", audio["context_summary"])
        self.assertIn("歌词候选", audio["context_summary"])
        self.assertEqual(audio["context"]["lyrics"], ["故事的小黄花", "从出生那年就飘着"])
        self.assertEqual(audio["context"]["bpm"], 96.0)
        self.assertEqual(audio["context"]["mood"], "nostalgic")
        self.assertIn("percussive", audio["context"]["layers"])
        self.assertNotIn("percussive_attack_times_s", audio["context"]["layers"])
        # 同一首歌再采一次：指纹只看歌名/歌手，深素材滚动不算新素材。
        again = _situation(cls, fake, now=1_800_000_100.0)
        self.assertFalse(again["parts"]["audio"]["fresh"])

    def test_video_current_context_is_parsed(self):
        cls = _load_plugin_class()
        fake = _host({
            "browser_history_insights:presence_status_v1": None,
            "music_perception:get_ai_auditory_context": None,
            "neko_video:video_status": VIDEO_REPLY,
        })
        data = _situation(cls, fake)
        video = data["parts"]["video"]
        ctx = video["current_context"]
        self.assertEqual(ctx["intro"], VIDEO_REPLY["current_context"]["intro"])
        self.assertEqual(ctx["hotspots"][0]["at"], 12.3)   # 契约的 t 也认
        self.assertEqual(ctx["hotspots"][1]["at"], 88.0)   # 后端的 at 也认
        self.assertEqual(ctx["hotspots"][0]["sample"], "这也行？")
        self.assertEqual(ctx["hot_comments"][0], "UP 主自己都笑了")
        self.assertEqual(ctx["meme_hints"], ["离谱", "好家伙"])

    def test_old_video_status_without_context_degrades(self):
        cls = _load_plugin_class()
        fake = _host({
            "browser_history_insights:presence_status_v1": None,
            "music_perception:get_ai_auditory_context": None,
            "neko_video:video_status": {"video_playing_now": True, "last_title": "老视频"},
        })
        data = _situation(cls, fake)
        video = data["parts"]["video"]
        self.assertEqual(video["title"], "老视频")
        self.assertNotIn("current_context", video, "老版本没有该字段时只用标题")

    def test_malformed_context_never_crashes(self):
        cls = _load_plugin_class()
        fake = _host({
            "browser_history_insights:presence_status_v1": None,
            "music_perception:get_ai_auditory_context": {
                "ok": True, "available": True, "current_song": {"title": "怪歌"},
                "context": {"musical_event_timeline": "坏形状",
                            "auxiliary_feature_estimates": {"rhythm_estimate": {"bpm": "快"}}},
            },
            "neko_video:video_status": {
                "video_playing_now": True, "last_title": "怪视频",
                "current_context": {"hotspots": "not-a-list", "hot_comments": 3,
                                    "meme_hints": {"a": 1}, "intro": None},
            },
        })
        data = _situation(cls, fake)
        self.assertEqual(data["parts"]["audio"]["title"], "怪歌")
        self.assertNotIn("context_summary", data["parts"]["audio"])
        self.assertEqual(data["parts"]["video"]["title"], "怪视频")
        self.assertNotIn("current_context", data["parts"]["video"])

    def test_unauthorized_audio_stays_unavailable(self):
        cls = _load_plugin_class()
        fake = _host({
            "browser_history_insights:presence_status_v1": None,
            "music_perception:get_ai_auditory_context": {
                "ok": False, "available": False, "reason": "尚未授权对话 AI 读取音乐信息"},
            "neko_video:video_status": None,
        })
        data = _situation(cls, fake)
        self.assertNotIn("audio", data["parts"], "未授权时保持 fail-closed")


class TestVideoSourcePriority(unittest.TestCase):
    """主源 = 内置 ``browser_history_insights:video_status``；neko_video 只作回退。

    neko_video 已内置进「为她所控」，不再作为独立插件运行；感知闸门先从内置
    入口取视频深素材，只有内置源缺失/异常时才回退老入口。
    """

    BUILTIN = "browser_history_insights:video_status"
    LEGACY = "neko_video:video_status"

    def _situation_with(self, replies):
        cls = _load_plugin_class()
        fake = _host({
            "browser_history_insights:presence_status_v1": None,
            "music_perception:get_ai_auditory_context": None,
            **replies,
        })
        return _situation(cls, fake), fake

    def test_builtin_source_is_primary(self):
        data, fake = self._situation_with({self.BUILTIN: VIDEO_REPLY,
                                           self.LEGACY: VIDEO_REPLY})
        video = data["parts"]["video"]
        self.assertTrue(video["playing"])
        self.assertEqual(video["current_context"]["hot_comments"][0], "UP 主自己都笑了")
        self.assertIn(self.BUILTIN, fake.calls)
        self.assertNotIn(self.LEGACY, fake.calls, "内置源命中后不许再问 neko_video")

    def test_builtin_missing_falls_back_to_legacy(self):
        data, fake = self._situation_with({self.BUILTIN: None,
                                           self.LEGACY: VIDEO_REPLY})
        self.assertEqual(data["parts"]["video"]["current_context"]["meme_hints"],
                         ["离谱", "好家伙"])
        self.assertIn(self.LEGACY, fake.calls)

    def test_both_missing_does_not_crash(self):
        data, _fake = self._situation_with({self.BUILTIN: None, self.LEGACY: None})
        self.assertNotIn("video", data["parts"])
        self.assertEqual(data["errors"], [])

    def test_builtin_not_playing_is_authoritative(self):
        # 内置源明确说「没在放」时，不再去问已停用的 neko_video。
        data, fake = self._situation_with({
            self.BUILTIN: {"enabled": True, "video_playing_now": False,
                           "last_title": "", "current_context": None},
            self.LEGACY: VIDEO_REPLY,
        })
        self.assertNotIn("video", data["parts"])
        self.assertNotIn(self.LEGACY, fake.calls)


class _ProxyNoTimeout:
    """旧 SDK 代理：call_entry 不收 timeout。"""
    def __init__(self):
        self.rows = []

    def call_entry(self, entry_id, args):
        self.rows.append((entry_id, args))
        return {"ok": True, "entry": entry_id}


class _ProxyWithTimeout:
    def __init__(self):
        self.rows = []

    def call_entry(self, entry_id, args, timeout=2.0):
        self.rows.append((entry_id, args, timeout))
        return {"ok": True, "timeout": timeout}


class TestCallEntrySignatureGuard(unittest.TestCase):
    @staticmethod
    def _fake(proxy):
        fake = types.SimpleNamespace(plugins=proxy)
        fake._registry = types.MethodType(lambda self: self.plugins, fake)
        return fake

    def test_timeout_is_omitted_when_proxy_does_not_accept_it(self):
        cls = _load_plugin_class()
        proxy = _ProxyNoTimeout()
        fake = self._fake(proxy)
        got = types.MethodType(cls._call_entry, fake)("x:y", {"a": 1})
        self.assertEqual(got, {"ok": True, "entry": "x:y"})
        self.assertEqual(proxy.rows, [("x:y", {"a": 1})])

    def test_timeout_is_passed_when_proxy_accepts_it(self):
        cls = _load_plugin_class()
        proxy = _ProxyWithTimeout()
        fake = self._fake(proxy)
        got = types.MethodType(cls._call_entry, fake)("x:y", {}, timeout=0.5)
        self.assertEqual(got["timeout"], 0.5)
        self.assertEqual(proxy.rows, [("x:y", {}, 0.5)])


if __name__ == "__main__":
    unittest.main()
