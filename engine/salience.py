# -*- coding: utf-8 -*-
"""确定性注意力路由（什么值得她注意），不替代角色判断。

搬自「为她所想」salience.py：
- 基础分按观察类别；
- 证据强度 / 注意力节奏 / 话题命中 / 新鲜度做加减；
- 跨模态同时出现只**提高**注意，不证明因果。

纯函数：显式传 ``now`` 时结果完全确定；不写文件、不联网。
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

_BASE = {
    "window.visual_observation": 0.76,
    "window.list": 0.30,
    "window.inventory_state": 0.20,
    "desktop.change": 0.38,
    "audio.video_speech_observed": 0.70,
    "audio.music_observed": 0.58,
    "audio.current_lyrics": 0.52,
    "audio.selected_app_observation": 0.66,
    "audio.source_list": 0.32,
    "audio.source_state": 0.18,
    "audio.scene": 0.20,
    "autonomy.legacy_state": 0.48,
    "interaction.expression_state": 0.42,
    "reflection.legacy_state": 0.42,
    "context.watch_state": 0.46,
    # her_heart 自己的事件类型（宿主事件窗口）
    "event.user_message": 0.55,
    "event.user_greet": 0.58,
    "event.user_return": 0.65,
    "event.music_request": 0.70,
    "event.praise": 0.62,
    "event.critique": 0.66,
    "event.idle": 0.35,
    "event.goal": 0.52,
    "event.reject": 0.72,
    "event.accept": 0.72,
    "event.outcome": 0.60,
    "event.result": 0.60,
}


def _clean_text(value: Any, limit: int = 320) -> str:
    return " ".join(str(value or "").split()).strip()[:limit]


def _parse_time(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (ValueError, OverflowError):
            return 0.0
    return 0.0


def score(observation: dict[str, Any], *, attention: dict[str, Any] | None = None,
          peers: list[dict[str, Any]] | None = None, now: float | None = None) -> float:
    """给一条观察打 0..1 的注意分。"""
    instant = float(time.time() if now is None else now)
    value = _BASE.get(str(observation.get("kind")), 0.28)
    epistemic = observation.get("epistemic_status")
    value += {"system_verified": 0.08, "user_confirmed": 0.08,
              "observed": 0.04, "model_inferred": 0.0, "heuristic": -0.05}.get(epistemic, -0.04)
    attention = attention or {}
    pace = attention.get("pace", "balanced")
    value += {"quiet": -0.14, "balanced": 0.0, "curious": 0.10}.get(pace, 0.0)
    summary = _clean_text(observation.get("summary"), 500).casefold()
    for topic in list(attention.get("topics") or [])[:12]:
        topic = _clean_text(topic, 80).casefold()
        if topic and topic in summary:
            value += 0.10
            break
    ts = _parse_time(observation.get("observed_at"))
    if ts and instant - ts > 900:
        value -= 0.12
    # 跨模态同时出现只提高注意，不证明因果。
    modality = observation.get("modality")
    for peer in peers or []:
        if peer.get("event_id") == observation.get("event_id") or peer.get("modality") == modality:
            continue
        a, b = _parse_time(observation.get("observed_at")), _parse_time(peer.get("observed_at"))
        if a and b and abs(a - b) <= 75:
            value += 0.10
            break
    return round(max(0.0, min(1.0, value)), 3)


def ranked(observations: list[dict[str, Any]], attention: dict[str, Any] | None = None,
           limit: int = 8, now: float | None = None) -> list[dict[str, Any]]:
    """按注意分排序（稳定：同分按 observed_at 倒序），返回前 ``limit`` 条。"""
    items = []
    for item in observations:
        copy = dict(item)
        copy["attention_score"] = score(copy, attention=attention, peers=observations, now=now)
        copy["attention_score_is_routing_heuristic"] = True
        items.append(copy)
    items.sort(key=lambda x: (float(x.get("attention_score") or 0), str(x.get("observed_at") or "")), reverse=True)
    return items[:max(1, min(20, int(limit)))]
