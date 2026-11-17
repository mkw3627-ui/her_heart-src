# -*- coding: utf-8 -*-
"""混合情绪措辞单测：mixed_phrase 生成、语气注入、内部参考与投递透传。

只测纯函数：固定 now，不读真实时间、不依赖插件运行时。
旧输出（mood 缺省时）在这里逐字冻结，任何改动导致多一个字符都会失败。
"""

import os
import sys
from datetime import datetime

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from innerlog import make_record  # noqa: E402
from mood_engine import _mixed_phrase, compute  # noqa: E402
from outlet import build_pushes, intent_note  # noqa: E402

NOW = datetime(2026, 11, 9, 15, 30, 0)   # 15 点：不触发任何时段修正

# ---- 改动前的旧输出（逐字冻结） ------------------------------------------
LEGACY_GREET = (
    "【插件内部参考：不是主人说的话，也不是台词，不要照读；"
    "这是一条后台状态提示，主人并没有开口】\n"
    "她此刻想做的事：打个招呼。\n"
    "如果此刻合适，就用你自己一贯的语气对主人开口，一句话就够；"
    "如果主人正忙或者不想说话，就保持安静。\n"
    "不要提到插件、系统、后台提示，也不要解释这段话。"
)
LEGACY_ASK_REDLINE = (
    "【插件内部参考：不是主人说的话，也不是台词，不要照读；"
    "这是一条后台状态提示，主人并没有开口】\n"
    "她此刻拿不定主意，想先问主人一句：payment.ask。\n"
    "如果要问，就用你自己一贯的语气问一句，简短自然；"
    "如果觉得此刻不适合打扰，就当作没看见，什么也别说。\n"
    "（背景：想买）\n"
    "注意：这属于花钱 / 删除 / 对外发送一类，只能问，绝不能自己动手；"
    "问的时候要说清想做什么。\n"
    "不要提到插件、系统、后台提示，也不要解释这段话。"
)

MOOD = {
    "attitude_to_owner": "你回来了，她挺高兴",
    "tone_hint": "轻快、自然；语气里带着复合情绪：既开心，又有点担心",
    "mixed_phrase": "既开心，又有点担心",
}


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


# ---- A. mixed_phrase 生成 --------------------------------------------------

def test_phrase_maps_common_labels():
    # joy + sadness → Plutchik 反向组合 苦乐参半
    assert _mixed_phrase("happy", "sad") == "既开心又难过（苦乐参半）"
    # joy + fear → 24 dyads 里的 内疚
    assert _mixed_phrase("happy", "worried") == "既开心又担心（内疚）"
    # 中文标签同样先译词、再归八基
    assert _mixed_phrase("高兴", "难过") == "既开心又难过（苦乐参半）"


def test_phrase_keeps_primary_secondary_order():
    assert _mixed_phrase("sad", "happy") == "既难过又开心（苦乐参半）"
    assert _mixed_phrase("happy", "sad") != _mixed_phrase("sad", "happy")


def test_phrase_unknown_label_splices_original_text():
    # 未知短标签原样带入，不猜、不调模型
    assert _mixed_phrase("blorp", "zap") == "既blorp，又zap"
    # 中文情绪动作标签（>3 字）整词带出，不硬塞进"又…"
    assert _mixed_phrase("happy", "满潮欢喜") == "既开心，又带着「满潮欢喜」的余波"


def test_phrase_empty_without_both_labels():
    assert _mixed_phrase("", "happy") == ""
    assert _mixed_phrase("happy", None) == ""
    assert _mixed_phrase(None, None) == ""


# ---- A2. compute 把短语折进 tone_hint --------------------------------------

def test_compute_emits_phrase_and_folds_tone():
    out = compute(
        affect=_affect(companion={"valence": 0.0, "arousal": 0.3, "label": "sad"}),
        situation={"presence": "active"}, now=NOW,
    )
    assert out["mixed"] == {"primary": "happy", "secondary": "sad"}
    assert out["mixed_phrase"] == "既开心又难过（苦乐参半）"
    assert out["tone_hint"] == "轻快、自然；语气里带着复合情绪：既开心又难过（苦乐参半）"


def test_compute_without_mixed_is_byte_identical():
    out = compute(affect=_affect(), situation={"presence": "active"}, now=NOW)
    assert "mixed" not in out and "mixed_phrase" not in out
    assert out["tone_hint"] == "轻快、自然"   # 旧值，逐字不变


def test_compute_same_label_has_no_phrase():
    out = compute(
        affect=_affect(companion={"valence": 0.1, "arousal": 0.3, "label": "happy"}),
        situation={"presence": "active"}, now=NOW,
    )
    assert "mixed" not in out and "mixed_phrase" not in out
    assert "复合情绪" not in out["tone_hint"]


# ---- B. intent_note：缺省逐字不变，有 mood 追加一行 --------------------------

def test_intent_note_default_is_legacy_bytes():
    assert intent_note("speak.greet", "", asking=False) == LEGACY_GREET
    assert intent_note("speak.greet", "", asking=False, mood=None) == LEGACY_GREET
    assert intent_note("speak.greet", "", asking=False, mood={}) == LEGACY_GREET
    assert (
        intent_note("payment.ask", "想买", asking=True, redline=True) == LEGACY_ASK_REDLINE
    )
    assert (
        intent_note("payment.ask", "想买", asking=True, redline=True, mood=None)
        == LEGACY_ASK_REDLINE
    )


def test_intent_note_with_mood_adds_reference_line():
    text = intent_note("speak.greet", "", asking=False, mood=MOOD)
    tail = "不要提到插件、系统、后台提示，也不要解释这段话。"
    assert text.startswith("【插件内部参考：")
    assert text.endswith(tail)
    assert "【心境参考】" in text
    assert MOOD["attitude_to_owner"] in text
    assert MOOD["mixed_phrase"] in text
    assert MOOD["tone_hint"] in text
    assert "不是台词" in text and "不要照读" in text
    # 心境行在结尾之前、正文之后
    assert text.index("【心境参考】") < text.index(tail)
    assert text.index("她此刻想做的事") < text.index("【心境参考】")


def test_intent_note_mood_line_respects_order_after_redline():
    text = intent_note("payment.ask", "想买", asking=True, redline=True, mood=MOOD)
    assert text.index("注意：这属于花钱") < text.index("【心境参考】")
    assert text.index("（背景：想买）") < text.index("【心境参考】")


def test_intent_note_does_not_repeat_phrase_already_in_tone():
    text = intent_note("speak.greet", "", asking=False, mood=MOOD)
    # tone_hint 里已带短语 → 不再单列，避免同一行说两遍
    assert text.count(MOOD["mixed_phrase"]) == 1
    assert "语气参考：轻快、自然；语气里带着复合情绪：既开心，又有点担心" in text


def test_intent_note_keeps_phrase_when_tone_has_none():
    mood = {"tone_hint": "平常的语气", "mixed_phrase": "既开心，又有点担心"}
    text = intent_note("speak.greet", "", asking=False, mood=mood)
    assert "同时有的复合情绪：既开心，又有点担心" in text
    assert "语气参考：平常的语气" in text


def test_intent_note_empty_mood_fields_keep_legacy():
    # mood 里全是空字段 → 不产生任何行，逐字等于旧输出
    assert intent_note("speak.greet", "", asking=False,
                       mood={"attitude_to_owner": "", "tone_hint": "", "mixed_phrase": None}) \
        == LEGACY_GREET


# ---- B2. build_pushes 透传 --------------------------------------------------

def test_build_pushes_passes_mood_through():
    plans = build_pushes([{"type": "ask", "action": "payment.ask", "reason": "想买",
                           "redline": True}], mood=MOOD)
    text = plans[0]["kwargs"]["parts"][0]["text"]
    assert "【心境参考】" in text and MOOD["mixed_phrase"] in text

    greet = build_pushes([{"type": "do", "action": "speak.greet"}], mood=MOOD)
    assert "【心境参考】" in greet[0]["kwargs"]["parts"][0]["text"]


def test_build_pushes_default_is_legacy_bytes():
    ask = build_pushes([{"type": "ask", "action": "payment.ask", "reason": "想买",
                         "redline": True}])
    assert ask[0]["kwargs"]["parts"][0]["text"] == LEGACY_ASK_REDLINE
    greet = build_pushes([{"type": "do", "action": "speak.greet"}])
    assert greet[0]["kwargs"]["parts"][0]["text"] == LEGACY_GREET
    # 音乐分支不受影响（本来就没有 intent_note）
    music = build_pushes([{"type": "do", "action": "music.play", "query": "晴天"}], mood=MOOD)
    assert music[0]["kind"] == "music_play" and music[0]["query"] == "晴天"


# ---- D. innerlog 带出 mixed_phrase -----------------------------------------

def _record(perceptions):
    return make_record(
        now=0.0, cycle=1, trigger="probe", persona="示例角色",
        perceptions=perceptions, mood={}, memory={}, state={},
        actions=[], delivered=[], outlet_detail=[], state_before={},
    )


def test_innerlog_carries_used_mood_phrase():
    mood = {"mood": "happy", "mixed_phrase": "既开心，又有点难过"}
    record = _record({"mood": mood, "mood_source": "native://probe"})
    assert record["mood"]["used_mood"] is mood
    assert record["mood"]["mixed_phrase"] == "既开心，又有点难过"


def test_innerlog_omits_field_without_phrase():
    record = _record({"mood": {"mood": "happy"}, "mood_source": "native://probe"})
    assert "mixed_phrase" not in record["mood"]
