# -*- coding: utf-8 -*-
"""music.play 的宿主原生执行器 —— 搜歌 + ``music_play_url`` 播放消息。

宿主自己的播放链路（见宿主插件 ``custom_music_list`` 与前端
``app-websocket.js`` 的 ``music_play_url`` 分支）：

    GET  /api/music/search?query=...        → {"data":[{"name","artist","url": "/api/music/play/netease/<id>"}]}
    push_message(message_type="music_play_url", metadata={"url","name","artist"})

本模块**不自己播音频**、不下载、不合成，只把宿主的搜索结果原样交给宿主的
播放器；播放器是否出声由宿主决定，回执只能证明「已提交」。
"""

from __future__ import annotations

import secrets

__all__ = ["execute_music_play", "build_play_kwargs"]


def build_play_kwargs(track: dict, base_url: str, source: str, target_lanlan: str = "") -> dict:
    """把一首原生搜索结果变成宿主认识的老式播放消息。"""
    url = str(track.get("url") or "")
    if url.startswith("/"):
        url = str(base_url or "").rstrip("/") + url
    name = str(track.get("name") or "未知歌曲")
    artist = str(track.get("artist") or "")
    kwargs = {
        "source": source,
        "message_type": "music_play_url",
        "description": "🎵 %s%s" % (name, (" - " + artist) if artist else ""),
        "priority": 9,
        "metadata": {
            "url": url,
            "name": name,
            "artist": artist or "未知艺术家",
            "event_id": "her_heart_%s" % secrets.token_hex(4),
        },
    }
    if isinstance(target_lanlan, str) and 0 < len(target_lanlan) <= 80:
        kwargs["target_lanlan"] = target_lanlan
    return kwargs


def execute_music_play(plan, *, search, push, base_url, source, target_lanlan="", query=""):
    """执行一条 ``music_play`` 计划。``search(query)->dict`` / ``push(**kwargs)`` 由调用方注入。"""
    text = str(query or plan.get("query") or "").strip()
    if not text:
        return {"ok": False, "error": "no query", "submitted": False}
    found = search(text)
    if not found or not found.get("ok"):
        return {"ok": False, "error": str((found or {}).get("error") or "search failed"), "submitted": False}
    track = found.get("track") or {}
    kwargs = build_play_kwargs(track, base_url, source, target_lanlan)
    receipt = push(**kwargs)
    submitted = bool(isinstance(receipt, dict) and receipt.get("submitted"))
    return {
        "ok": submitted,
        "submitted": submitted,
        "track": {"name": kwargs["metadata"]["name"], "artist": kwargs["metadata"]["artist"]},
        "url": kwargs["metadata"]["url"],
        "receipt": receipt,
        "error": "" if submitted else "host did not accept playback push",
    }
