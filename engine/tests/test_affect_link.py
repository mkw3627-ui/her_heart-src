# -*- coding: utf-8 -*-
"""情绪惯性接线单测：companion（forever_companion 连续心境）与原生情绪的融合。

覆盖四种情形：只有原生 / 只有陪伴核心 / 两路都有（0.5/0.5）/ companion 脏值。
纯函数、固定 now，不读真实时间、不依赖插件运行时。
"""

import os
import sys
from datetime import datetime

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from mood_engine import compute  # noqa: E402

NOW = datetime(2026, 11, 9, 15, 30, 0)   # 15 点：不触发任何时段修正


def _affect(label="happy", valence=0.4, arousal=0.6, companion=None):
    payload = {
        "status": "ok",
        "label": label,
        "label_zh": "愉快",
        "affect_dimensions": {"valence": valence, "arousal": arousal},
    }
    if companion is not None:
        payload["companion"] = companion
    return payload


def _sources(out):
    return [item["source"] for item in out["sources"]]


def test_native_only_is_unchanged():
    out = compute(affect=_affect(), situation={"presence": "active"}, now=NOW)
    assert "情绪惯性" not in _sources(out)
    assert "mixed" not in out
    assert out["valence"] == 0.4 and out["arousal"] == 0.6
    assert out["sources"][0]["source"] == "原生情绪"


def test_companion_only_supplies_baseline():
    aff = {"status": "ok", "label": "happy",
           "companion": {"valence": -0.5, "arousal": 0.2, "label": "冷战沉默"}}
    out = compute(affect=aff, situation={"presence": "active"}, now=NOW)
    assert "情绪惯性" in _sources(out)
    assert out["valence"] == -0.5 and out["arousal"] == 0.2
    assert out["mixed"] == {"primary": "happy", "secondary": "冷战沉默"}


def test_both_fused_half_and_half():
    out = compute(
        affect=_affect(valence=0.4, arousal=0.6,
                       companion={"valence": -0.4, "arousal": 0.2, "label": ""}),
        situation={"presence": "active"}, now=NOW,
    )
    assert "情绪惯性" in _sources(out)
    assert out["valence"] == 0.0      # (0.4 + -0.4) / 2
    assert out["arousal"] == 0.4      # (0.6 + 0.2) / 2


def test_bad_companion_values_are_ignored():
    base = compute(affect=_affect(), situation={"presence": "active"}, now=NOW)
    for bad in (
        {"valence": "abc", "arousal": 0.2},
        {"valence": 0.3, "arousal": None},
        {"valence": None, "arousal": None},
        "not-a-dict",
    ):
        dirty = compute(affect=_affect(companion=bad), situation={"presence": "active"}, now=NOW)
        assert dirty == base, bad


def test_mixed_only_when_labels_differ():
    same = compute(
        affect=_affect(companion={"valence": 0.1, "arousal": 0.3, "label": "happy"}),
        situation={"presence": "active"}, now=NOW,
    )
    assert "mixed" not in same
    differ = compute(
        affect=_affect(companion={"valence": 0.1, "arousal": 0.3, "label": "满潮欢喜"}),
        situation={"presence": "active"}, now=NOW,
    )
    assert differ["mixed"] == {"primary": "happy", "secondary": "满潮欢喜"}


def test_companion_values_are_clamped():
    out = compute(
        affect=_affect(valence=0.4, arousal=0.6,
                       companion={"valence": 9.0, "arousal": -3.0}),
        situation={"presence": "active"}, now=NOW,
    )
    assert out["valence"] == 0.7      # (0.4 + 1.0) / 2
    assert out["arousal"] == 0.3      # (0.6 + 0.0) / 2
