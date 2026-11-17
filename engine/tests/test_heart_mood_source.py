# -*- coding: utf-8 -*-
"""H06 心流片段 → 心境 单测（纯心情引擎层）。

覆盖 PLAN 第 5 节 H06：
1. ``episodes`` 缺省 / 空 / 脏值 / 只有合成片段 → 输出与旧版逐字一致；
2. 主导片段（强度最高）按情绪推 valence / arousal，强度按比例缩放；
3. 按阶段改 tone（holding / ruminating / softening 用 PLAN 原句）；
4. 每条真实片段进 ``sources``（来源名「心里那件事」），非主导片段不叠加数值；
5. 合成片段即使强度最高也不参与（H02 护栏：测试输入不经 tone 影响主人模型）。

宿主接线（``_enrich_mood`` / ``_tick_locked``）的用例在
``test_heart_host_wiring.py`` §7。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for _p in (_PLUGIN, _ENGINE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine.mood_engine import _episode_rows, compute  # noqa: E402

NOW = datetime(2026, 11, 14, 14, 0, 0)
AFFECT = {
    "status": "ok",
    "label": "calm",
    "affect_dimensions": {"valence": 0.0, "arousal": 0.5},
}


_MISSING = object()


def _compute(episodes=_MISSING, **overrides):
    kwargs = {"affect": AFFECT, "now": NOW}
    kwargs.update(overrides)
    if episodes is not _MISSING:
        kwargs["episodes"] = episodes
    return compute(**kwargs)


def _sources(out):
    return [row for row in out.get("sources") or []
            if row.get("source") == "心里那件事"]


# ── 1. 没有片段时逐字不变 ───────────────────────────────────────────────
def test_no_episodes_is_byte_identical():
    base = _compute()
    assert _compute([]) == base
    assert _compute(None) == base
    assert _compute(["bad", 3, {"emotion": "??", "phase": "flare"}]) == base


def test_synthetic_episodes_never_change_mood():
    base = _compute()
    synthetic = [{
        "id": "ep_probe", "emotion": "anger", "phase": "flare",
        "cause": "测试探针", "intensity": 0.95, "synthetic": True,
    }]
    assert _compute(synthetic) == base
    assert _sources(_compute(synthetic)) == []


# ── 2. 主导片段推 valence / arousal，强度按比例 ─────────────────────────
def test_dominant_episode_moves_valence_and_arousal():
    base = _compute()
    out = _compute([{"emotion": "hurt", "phase": "holding",
                     "cause": "被瞒着", "intensity": 0.5}])
    # hurt: (-0.25, +0.05) × 0.5 = (-0.125, +0.025)
    assert out["valence"] - base["valence"] == pytest.approx(-0.125, abs=0.011)
    assert out["arousal"] - base["arousal"] == pytest.approx(0.025, abs=0.011)
    rows = _sources(out)
    assert len(rows) == 1
    assert "委屈「被瞒着」正在憋着" in rows[0]["text"]


def test_stronger_episode_moves_mood_more():
    weak = _compute([{"emotion": "anger", "phase": "flare", "intensity": 0.2}])
    strong = _compute([{"emotion": "anger", "phase": "flare", "intensity": 0.8}])
    base = _compute()
    assert strong["valence"] < weak["valence"] < base["valence"]
    assert strong["arousal"] > weak["arousal"] > base["arousal"]


def test_highest_intensity_is_the_dominant_one():
    base = _compute()
    out = _compute([
        {"emotion": "joy", "phase": "flare", "cause": "主人夸我", "intensity": 0.2},
        {"emotion": "anger", "phase": "ruminating", "cause": "说话不算话",
         "intensity": 0.8},
    ])
    assert out["valence"] < base["valence"]      # 生气主导，不是开心
    assert "心不在焉" in out["tone_hint"]
    rows = _sources(out)
    assert len(rows) == 2                        # 每条真实片段都留出处
    assert "说话不算话" in rows[0]["text"]         # 主导排在最前


# ── 3. 阶段 → tone（PLAN H06 原句）─────────────────────────────────────
@pytest.mark.parametrize("phase,tone", [
    ("holding", "表面平静，话变短"),
    ("ruminating", "心不在焉，可能突然提旧事"),
    ("softening", "嘴硬但软下来了"),
])
def test_phase_changes_tone(phase, tone):
    out = _compute([{"emotion": "anger", "phase": phase, "intensity": 0.4}])
    assert tone in out["tone_hint"]


def test_phase_tone_is_appended_not_replacing():
    out = _compute([{"emotion": "anger", "phase": "holding", "intensity": 0.4}],
                   suspicion=0.8)
    assert "有点不耐烦" in out["tone_hint"]   # 怀疑来源的语气还在
    assert "表面平静" in out["tone_hint"]      # 阶段语气追加在后面


# ── 4. 片段行过滤 ─────────────────────────────────────────────────────
def test_episode_rows_filters_dirty_and_sorts():
    rows = _episode_rows([
        {"emotion": "joy", "phase": "flare", "intensity": 0.3},
        {"emotion": "joy", "phase": "??", "intensity": 0.9},
        {"emotion": "??", "phase": "flare", "intensity": 0.9},
        {"emotion": "anger", "phase": "holding", "intensity": 0.7},
        {"emotion": "anger", "phase": "holding", "intensity": "bad"},
        {"emotion": "joy", "phase": "flare", "synthetic": True, "intensity": 1.0},
    ])
    assert [row["emotion"] for row in rows] == ["anger", "joy", "anger"]
    assert rows[0]["intensity"] == pytest.approx(0.7)
    assert rows[2]["intensity"] == 0.0   # 脏强度按 0，不抛异常
