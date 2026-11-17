# -*- coding: utf-8 -*-
"""GoEmotions + Plutchik dyad 表单测：表完整性、八基归类、dyad 短语与向后兼容。

纯数据 + 纯函数：固定 now，不读真实时间、不依赖插件运行时、不联网。
"""

import os
import sys
from datetime import datetime
from itertools import combinations

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from emotion_tables import (  # noqa: E402
    DYAD_ZH, GOEMOTION_LABELS, LABEL_ZH, PLUTCHIK_BASIC,
)
from mood_engine import _mixed_phrase, compute  # noqa: E402
from outlet import build_pushes, intent_note  # noqa: E402

NOW = datetime(2026, 11, 9, 15, 30, 0)

BASICS = ("joy", "trust", "fear", "surprise", "sadness", "disgust", "anger", "anticipation")

LEGACY_GREET = (
    "【插件内部参考：不是主人说的话，也不是台词，不要照读；"
    "这是一条后台状态提示，主人并没有开口】\n"
    "她此刻想做的事：打个招呼。\n"
    "如果此刻合适，就用你自己一贯的语气对主人开口，一句话就够；"
    "如果主人正忙或者不想说话，就保持安静。\n"
    "不要提到插件、系统、后台提示，也不要解释这段话。"
)


# ---- 表完整性 --------------------------------------------------------------

def test_dyad_table_covers_all_basic_pairs():
    # 8 基两两组合共 28 组，表必须是满闭包（24 常序 + 4 反向）
    assert len(DYAD_ZH) == 28
    for a, b in combinations(BASICS, 2):
        assert frozenset((a, b)) in DYAD_ZH, (a, b)


def test_all_goemotion_labels_mapped():
    assert len(GOEMOTION_LABELS) == 28          # 27 标签 + neutral
    for label in GOEMOTION_LABELS:
        assert label in LABEL_ZH, label
        if label != "neutral":
            assert PLUTCHIK_BASIC.get(label) in BASICS, label


def test_legacy_words_kept_and_win():
    # 旧词优先：GoEmotions 的 joy→喜悦 不让位，旧版仍是 开心
    assert LABEL_ZH["joy"] == "开心"
    assert LABEL_ZH["neutral"] == "平静"
    for label, word in (("happy", "开心"), ("sad", "难过"), ("angry", "生气"),
                        ("anxious", "担心"), ("worried", "担心"), ("tired", "累"),
                        ("excited", "兴奋"), ("curious", "好奇"), ("calm", "平静"),
                        ("lonely", "寂寞"), ("sulky", "别扭"), ("frustrated", "受挫"),
                        ("困倦", "困"), ("沮丧", "沮丧"), ("中性", "平静")):
        assert LABEL_ZH[label] == word, label


# ---- dyad 短语 --------------------------------------------------------------

def test_dyad_joy_trust_is_love():
    assert _mixed_phrase("joy", "gratitude") == "既开心又感激（爱）"
    # 台账里“若出现”的八基英文名也有中文词
    assert _mixed_phrase("trust", "joy") == "既信任又开心（爱）"


def test_dyad_anticipation_joy_is_optimism():
    assert _mixed_phrase("curiosity", "joy") == "既好奇又开心（乐观）"


def test_dyad_joy_sadness_is_bittersweet_either_order():
    assert _mixed_phrase("happy", "sad") == "既开心又难过（苦乐参半）"
    assert _mixed_phrase("sad", "happy") == "既难过又开心（苦乐参半）"
    # 无序匹配：换任何同基标签，组合名不变
    assert "苦乐参半" in _mixed_phrase("joy", "grief")


def test_dyad_anger_trust_is_dominance():
    assert _mixed_phrase("anger", "admiration") == "既愤怒又钦佩（支配）"


def test_dyad_surprise_anticipation_is_confusion():
    assert _mixed_phrase("surprise", "curiosity") == "既惊讶又好奇（困惑）"


def test_dyad_anticipation_fear_is_anxiety():
    assert _mixed_phrase("curiosity", "fear") == "既好奇又害怕（焦虑）"
    # 中文标签也能归基
    assert _mixed_phrase("担心", "释然") == "既担心又释然（焦虑）"


# ---- 同八基 / 未知标签 -------------------------------------------------------

def test_same_basic_uses_ji_you_structure():
    assert _mixed_phrase("joy", "excitement") == "既开心，又兴奋"
    assert _mixed_phrase("anger", "annoyance") == "既愤怒，又烦躁"


def test_unknown_label_falls_back_to_text():
    assert _mixed_phrase("blorp", "zap") == "既blorp，又zap"
    assert _mixed_phrase("happy", "满潮欢喜") == "既开心，又带着「满潮欢喜」的余波"


# ---- 向后兼容 --------------------------------------------------------------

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


def test_no_mixed_keeps_tone_byte_identical():
    out = compute(affect=_affect(), situation={"presence": "active"}, now=NOW)
    assert "mixed" not in out and "mixed_phrase" not in out
    assert out["tone_hint"] == "轻快、自然"
    assert "复合情绪" not in out["tone_hint"]


def test_mood_none_keeps_outlet_byte_identical():
    assert intent_note("speak.greet", "", asking=False) == LEGACY_GREET
    assert intent_note("speak.greet", "", asking=False, mood=None) == LEGACY_GREET
    plans = build_pushes([{"type": "do", "action": "speak.greet"}])
    assert plans[0]["kwargs"]["parts"][0]["text"] == LEGACY_GREET
