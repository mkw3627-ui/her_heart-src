# -*- coding: utf-8 -*-
"""向量记忆对接单测：只读白名单 / 先验换算 / 接入引擎。

全部离线：HTTP 层用 Recorder 子类替换，不碰真实记忆库。
"""

import json
import os
import sys

import pytest

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from choice import choice_tick  # noqa: E402
from memory import (  # noqa: E402
    EMOTION_MOOD,
    HostReadOnlyClient,
    MemoryClient,
    MoodClient,
    build_query,
    derive_priors,
    emotion_to_mood,
)


def perc(**overrides):
    base = {"user_active": True, "user_busy": False, "quiet_hours": False, "mood": None, "events": []}
    base.update(overrides)
    return base


# ── 先验换算：记忆文本 → 动作 ──
def test_derive_priors_maps_keywords():
    facts = [
        {"text": "她练了三遍才压住气，副歌第二句转音才重录"},
        {"text": "主人说今天有点累，想早点休息"},
        {"text": "桌面上的文件要整理进一个文件夹"},
    ]
    out = derive_priors(facts)
    priors = out["priors"]
    assert priors["music.practice"] > 0
    assert priors["mood.reflect"] > 0
    assert priors["memory.organize"] > 0
    assert all(0 < value <= 0.20 for value in priors.values())
    assert out["matched"] and out["matched"][0]["rank"] == 0


def test_derive_priors_empty_is_safe():
    assert derive_priors([]) == {"priors": {}, "matched": []}
    assert derive_priors(None)["priors"] == {}
    assert derive_priors([{"text": ""}, {}, "junk"])["priors"] == {}


def test_build_query_prefers_recent_text():
    query = build_query(["今天好累", "  但听你唱歌很开心  "])
    assert query.startswith("今天好累；但听你唱歌很开心")
    assert build_query(["x" * 300]).__len__() == 120
    assert build_query([], fallback="兜底") == "兜底"


# ── 原生心境：emotion 标签 → 坐标（纯函数）──
def test_emotion_to_mood_maps_known_labels():
    happy = emotion_to_mood("happy", 1.0)
    assert happy == {"valence": EMOTION_MOOD["happy"][0], "arousal": EMOTION_MOOD["happy"][1]}
    sad = emotion_to_mood("sad", 1.0)
    assert sad["valence"] < 0.5 and sad["arousal"] < 0.5
    # 置信度低 → 向中性收缩；未知标签 → 留空不猜
    mild = emotion_to_mood("sad", 0.6)
    assert 0.5 > mild["valence"] > sad["valence"]
    assert emotion_to_mood("unknown", 0.99) is None
    assert emotion_to_mood("sad", 0.2) is None
    assert emotion_to_mood(None, 1.0, default={"valence": 0, "arousal": 0}) == {"valence": 0, "arousal": 0}


# ── 心境客户端：只允许这一条分析路径，且失败不抛 ──
def test_mood_client_rejects_everything_else():
    client = MoodClient("http://127.0.0.1:1", csrf_base_url="http://127.0.0.1:2")
    for method, path in (
        ("POST", "/api/emotion/save"),
        ("POST", "/api/memory/recent_file/save"),
        ("DELETE", "/api/emotion/analysis"),
    ):
        with pytest.raises(ValueError):
            client._request(method, path, {})


def test_mood_client_parses_native_reply():
    class FakeMood(MoodClient):
        def _http(self, method, url, payload, timeout):
            if url.endswith("/security/csrf-token"):
                return 200, json.dumps({"csrf_token": "t" * 32})
            assert method == "POST"
            assert url.endswith("/api/emotion/analysis")
            return 200, json.dumps({"emotion": "sad", "confidence": 0.97, "reaction": None})

    client = FakeMood("http://127.0.0.1:48911", csrf_base_url="http://127.0.0.1:48916")
    result = client.analyze("我很难过")
    assert result["ok"] and result["emotion"] == "sad"
    assert client.mood("我很难过")["valence"] < 0.4
    assert client.analyze("") ["ok"] is False


def test_mood_client_failure_is_honest_none():
    class Down(MoodClient):
        def _http(self, method, url, payload, timeout):
            raise OSError("connection refused")

    client = Down("http://127.0.0.1:48911", csrf_base_url="http://127.0.0.1:48916")
    assert client.mood("今天有点累") is None


# ── 只读白名单：写接口在网络上根本不存在 ──
@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/internal/memory/示例角色/scoped_facts"),
        ("POST", "/internal/memory/示例角色/scoped_forget"),
        ("POST", "/process/示例角色"),
        ("POST", "/reflect/示例角色"),
        ("DELETE", "/query_memory/示例角色"),
    ],
)
def test_memory_client_rejects_writes(method, path):
    client = MemoryClient("http://127.0.0.1:1", persona="示例角色")
    with pytest.raises(ValueError):
        client._request(method, path, {})


def test_host_client_rejects_writes():
    client = HostReadOnlyClient("http://127.0.0.1:1")
    for path in ("/api/memory/recent_file/save", "/api/memory/update_catgirl_name"):
        with pytest.raises(ValueError):
            client._request("POST", path, {})


# ── 实际发出的请求全在只读清单内 ──
class Recorder(MemoryClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = []

    def _http(self, method, url, payload, timeout):
        self.calls.append((method, url, payload))
        if url.endswith("/health"):
            return 200, "{}"
        if "/query_memory/" in url:
            return 200, json.dumps(
                {"results": [{"text": "她喜欢唱歌", "score": 0.9, "tier": "fact"}], "elapsed_ms": 3}
            )
        if "/last_conversation_gap/" in url:
            return 200, json.dumps({"gap_seconds": 42})
        return 200, ""

    def _request(self, method, path, payload=None, timeout=None):
        # 保留白名单校验，再记录到 _http
        return super()._request(method, path, payload, timeout)


def test_memory_client_only_uses_readonly_paths():
    client = Recorder("http://127.0.0.1:1", persona="示例角色")
    result = client.query("唱歌")
    assert result["ok"] and result["results"][0]["score"] == 0.9
    assert client.conversation_gap() == 42
    assert client.health() is True
    paths = [call[1] for call in client.calls]
    assert all("/query_memory/" in p or "/last_conversation_gap/" in p or p.endswith("/health") for p in paths)
    methods = [call[0] for call in client.calls if "/query_memory/" not in call[1]]
    assert methods == ["GET", "GET"]


# ── 接入引擎：先验真的会变成候选并被执行 ──
def test_memory_priors_feed_engine_candidates():
    out = choice_tick(
        {"tier": "mid"},
        perc(events=[], memory={"priors": {"memory.organize": 0.20}}),
        now=1000.0,
    )
    actions = out["actions"]
    assert [a["action"] for a in actions] == ["memory.organize"]
    assert actions[0]["type"] == "do"
    assert "memory:recall" in actions[0]["reason"] or "记忆" in actions[0]["reason"]


def test_memory_priors_boost_score_not_mutate():
    perceptions = perc(events=[], memory={"priors": {"music.practice": 0.20}})
    before = json.dumps(perceptions, sort_keys=True, ensure_ascii=False)
    out = choice_tick({"tier": "mid"}, perceptions, now=1000.0)
    assert json.dumps(perceptions, sort_keys=True, ensure_ascii=False) == before
    assert any(a["action"] == "music.practice" for a in out["actions"])


def test_memory_none_keeps_legacy_behavior():
    # 没有 memory 键时行为与旧版一致（17 项旧测试的回归保护）
    out = choice_tick({"tier": "mid"}, perc(events=[{"type": "praise", "text": "", "ts": 1.0}]), now=1000.0)
    assert [a["action"] for a in out["actions"]] == ["music.practice"]
