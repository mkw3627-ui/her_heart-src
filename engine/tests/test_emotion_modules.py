# -*- coding: utf-8 -*-
"""情感建模模块单测：四倾向 / 多来源心境 / 认知透镜 / 注意力路由。

全部纯函数，固定 now，不依赖真实时间；另加一条引擎纯净性守卫。
"""

import os
import sys
from datetime import datetime
from pathlib import Path

import pytest

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from emotion_cognition import affect_dimensions, emotional_lens  # noqa: E402
from mood_engine import compute  # noqa: E402
from salience import ranked, score  # noqa: E402
from soul_state import mood_choice_for_interval, tendencies  # noqa: E402

NOW = datetime(2026, 11, 9, 15, 30, 0)
NOW_TS = NOW.timestamp()


def _ok_affect(label="happy", valence=0.4, arousal=0.6):
    return {
        "status": "ok",
        "label": label,
        "label_zh": "愉快",
        "affect_dimensions": {"valence": valence, "arousal": arousal},
    }


# ── soul_state：确定性 + 方向性 ──────────────────────────────────────────
def test_tendencies_are_deterministic():
    first = tendencies(valence=0.5, arousal=0.7)
    second = tendencies(valence=0.5, arousal=0.7)
    assert first == second
    for key in ("talkative", "curious", "patience", "daring"):
        assert 0.0 <= first[key] <= 1.0
    assert 0.3 <= first["reminder_multiplier"] <= 1.5


def test_positive_high_arousal_is_more_talkative():
    up = tendencies(valence=0.8, arousal=0.8)["talkative"]
    down = tendencies(valence=-0.8, arousal=0.2)["talkative"]
    assert up > down


def test_silent_action_keeps_her_quiet_and_slows_reminders():
    tend = tendencies(valence=0.9, arousal=0.9, action="ebb_tide")
    assert tend["silent_mood"] is True
    assert tend["talkative"] <= 0.1
    seconds, reason = mood_choice_for_interval(600.0, tend)
    assert seconds > 600.0
    assert "安静" in reason


# ── mood_engine：确定性 + 出处清单 ─────────────────────────────────────
def test_mood_compute_is_deterministic_with_provenance():
    first = compute(affect=_ok_affect(), situation={"presence": "active"}, now=NOW)
    second = compute(affect=_ok_affect(), situation={"presence": "active"}, now=NOW)
    assert first == second
    assert first["schema"] == "her_heart.mood.v2"
    assert first["sources"], "必须带 sources 出处清单"
    assert all(set(item) >= {"source", "text"} for item in first["sources"])
    assert first["sources"][0]["source"] == "原生情绪"
    assert set(first["tendencies"]) == {"talkative", "curious", "patience", "daring"}
    assert first["advisory_only"] is True
    assert first["does_not_write_her_words"] is True


def test_mood_marks_neglect_source_and_sulks():
    out = compute(
        affect=_ok_affect(valence=0.1),
        situation={"presence": "active"},
        now=NOW,
        since_user_chat_seconds=7 * 3600,
    )
    assert out["mood"] == "sulky"
    assert any(item["source"] == "被冷落" for item in out["sources"])
    assert out["attitude_to_owner"]


def test_mood_owner_return_and_weather_are_sourced():
    # 新契约：只有活跃信号、没有主人原话时，心境不凭计时写「你回来了」。
    signal_only = compute(
        situation={"presence": "active"},
        now=NOW,
        owner_returned=True,
        weather="rain",
    )
    assert signal_only["mood"] == "calm"
    assert "你回来了" not in {item["source"] for item in signal_only["sources"]}
    assert "活跃信号" in {item["source"] for item in signal_only["sources"]}
    assert signal_only["weather_available"] is True

    # 主人真的说了「我回来了」→ 才记「你回来了」并变开心。
    out = compute(
        situation={"presence": "active"},
        now=NOW,
        owner_returned=True,
        activity_hint="我回来了",
        weather="rain",
    )
    assert out["mood"] == "happy"
    assert out["weather_available"] is True
    names = {item["source"] for item in out["sources"]}
    assert "你回来了" in names
    assert "天气" in names


def test_mood_never_invents_weather():
    out = compute(situation={"presence": "active"}, now=NOW)
    assert out["weather_available"] is False
    assert "天气" not in {item["source"] for item in out["sources"]}


# ── emotion_cognition：公开情绪 → 只读透镜 ─────────────────────────────
def test_lens_maps_known_label():
    companion = {
        "available": True,
        "updated_at": NOW_TS,
        "status": {
            "status": "ok",
            "lanlan": "小蓝",
            "emotion": {
                "label": "happy",
                "confidence": 0.8,
                "schema_version": "companion.public_emotion.v1",
            },
        },
    }
    lens = emotional_lens(companion, now=NOW_TS, expected_lanlan="小蓝")
    assert lens["status"] == "ok"
    assert lens["label"] == "joy"
    assert lens["label_zh"] == "愉快"
    assert lens["does_not_authorize_actions"] is True


def test_lens_keeps_unknown_label_unknown():
    companion = {
        "available": True,
        "updated_at": NOW_TS,
        "status": {
            "status": "ok",
            "emotion": {"label": "mysterious", "schema_version": "companion.public_emotion.v1"},
        },
    }
    lens = emotional_lens(companion, now=NOW_TS)
    assert lens["status"] == "unknown"
    assert lens["reason_code"] == "unrecognized_emotion_label"


def test_lens_expires_stale_signal():
    companion = {
        "available": True,
        "updated_at": NOW_TS - 5000,
        "status": {
            "status": "ok",
            "emotion": {"label": "happy", "schema_version": "companion.public_emotion.v1"},
        },
    }
    lens = emotional_lens(companion, now=NOW_TS, max_age_seconds=900)
    assert lens["status"] == "stale"
    assert lens["reason_code"] == "emotion_status_expired"


def test_affect_dimensions_validates_range_and_schema():
    good = {
        "schema_version": "companion.affect_dimensions.v1",
        "available": True,
        "read_only": True,
        "mood_enabled": True,
        "affect_updated_at": NOW_TS,
        "valence": -0.2,
        "arousal": 0.6,
    }
    out = affect_dimensions(good, now=NOW_TS)
    assert out["status"] == "ok"
    assert out["valence"] == -0.2

    bad = dict(good, valence=3.0)
    out = affect_dimensions(bad, now=NOW_TS)
    assert out["status"] == "unavailable"
    assert out["reason_code"] == "invalid_affect_values"


# ── salience：只是注意力路由 ────────────────────────────────────────────
def test_salience_ranks_user_return_above_idle():
    items = [
        {"kind": "event.idle", "summary": "发呆", "observed_at": NOW_TS, "event_id": "a",
         "epistemic_status": "observed"},
        {"kind": "event.user_return", "summary": "主人回来了", "observed_at": NOW_TS, "event_id": "b",
         "epistemic_status": "observed"},
    ]
    result = ranked(items, limit=2, now=NOW_TS)
    assert result[0]["kind"] == "event.user_return"
    assert all(0.0 <= row["attention_score"] <= 1.0 for row in result)
    assert result[0]["attention_score_is_routing_heuristic"] is True


def test_salience_topic_hit_raises_attention():
    plain = score({"kind": "event.idle", "summary": "发呆", "observed_at": NOW_TS}, now=NOW_TS)
    hits = score(
        {"kind": "event.idle", "summary": "主人提到 星露谷", "observed_at": NOW_TS},
        attention={"topics": ["星露谷"]},
        now=NOW_TS,
    )
    assert hits > plain


# ── 守卫：engine/ 纯函数层不得有文件 / 网络 IO ───────────────────────────
def test_engine_modules_stay_pure():
    forbidden = (
        "import os", "import pathlib", "from pathlib", "import requests",
        "import urllib", "import socket", "import aiohttp", "open(",
    )
    for name in ("soul_state.py", "mood_engine.py", "emotion_cognition.py", "salience.py", "choice.py"):
        text = Path(_ENGINE_DIR, name).read_text(encoding="utf-8")
        hits = [token for token in forbidden if token in text]
        assert not hits, "%s 出现了 IO 依赖：%r" % (name, hits)


def test_engine_modules_do_not_import_growth():
    # IO 账本只能位于 her_heart/growth.py，纯函数层不得依赖它。
    for name in ("soul_state.py", "mood_engine.py", "emotion_cognition.py", "salience.py", "choice.py"):
        text = Path(_ENGINE_DIR, name).read_text(encoding="utf-8")
        assert "growth" not in text.lower(), name
