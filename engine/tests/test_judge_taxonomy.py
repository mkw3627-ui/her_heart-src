# -*- coding: utf-8 -*-
"""judge.classify_text 完整分类树补测（L2 / L3 / event_type / reason_code）。

test_negation.py 只覆盖了 music_request / music_sing_request / music_refuse
和否定作用域；这里补齐其余分支，句子全部来自 judge.py 里真实存在的词表：

- L2.care（L3.care.physical）
- L2.question（L3.question.general）
- L2.directive（music.play.song / music.practice.sing）
- L2.mention_praise（music.mention.praise / music.mention.none）
- L2.chitchat（critique → music.mention.critique；decline → music.decline.none；
  none → chitchat.none 兜底）

全部纯文本、纯内存，不读写 data/，不联网。
"""

import os
import sys

import pytest

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from engine.judge import classify_text  # noqa: E402


def _codes(judged):
    """把复合 reason_code 拆成前三段，避免把 L4 情绪词表变动当成 L2/L3 回归。"""
    return judged["reason_code"].split("|")[:2]


# ══════════════════════════════════════════════════════════════════════
# L2.care → L3.care.physical
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("text", [
    "你今天辛苦了，早点睡吧。",
    "别熬夜，注意身体。",
    "多喝点热水，护着点嗓子。",
])
def test_care_physical(text):
    judged = classify_text(text)
    assert judged["event_type"] == "care"
    assert judged["l2"]["act"] == "care"
    assert judged["l2"]["reason_code"] == "L2.care"
    assert judged["l3"]["intent"] == "care.physical"
    assert judged["l3"]["reason_code"] == "L3.care.physical"
    assert _codes(judged) == ["L2.care", "L3.care.physical"]
    assert judged["negated"] is False


# ══════════════════════════════════════════════════════════════════════
# L2.question → L3.question.general
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("text", [
    "你今天过得怎么样？",
    "明天还会下雨吗？",
    "你在忙什么呢？",
])
def test_question_general(text):
    judged = classify_text(text)
    assert judged["event_type"] == "question"
    assert judged["l2"]["act"] == "question"
    assert judged["l2"]["reason_code"] == "L2.question"
    assert judged["l3"]["intent"] == "question.general"
    assert judged["l3"]["reason_code"] == "L3.question.general"
    assert _codes(judged) == ["L2.question", "L3.question.general"]


# ══════════════════════════════════════════════════════════════════════
# L2.directive → music.play.song / music.practice.sing
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("text", [
    "给我放首歌吧。",
    "来首轻一点的歌。",
])
def test_directive_play_song(text):
    judged = classify_text(text)
    assert judged["event_type"] == "music_request"
    assert judged["l2"]["act"] == "directive"
    assert judged["l2"]["reason_code"] == "L2.directive"
    assert judged["l3"]["intent"] == "music.play.song"
    assert judged["l3"]["reason_code"] == "L3.music.play.song"
    assert _codes(judged) == ["L2.directive", "L3.music.play.song"]
    assert judged["negated"] is False


@pytest.mark.parametrize("text", [
    "唱两句给我听。",
    "来一段吧，我想听你唱。",
])
def test_directive_sing(text):
    judged = classify_text(text)
    assert judged["event_type"] == "music_sing_request"
    assert judged["l2"]["act"] == "directive"
    assert judged["l2"]["reason_code"] == "L2.directive"
    assert judged["l3"]["intent"] == "music.practice.sing"
    assert judged["l3"]["reason_code"] == "L3.music.practice.sing"
    assert _codes(judged) == ["L2.directive", "L3.music.practice.sing"]
    assert judged["negated"] is False


# ══════════════════════════════════════════════════════════════════════
# L2.mention_praise → music.mention.praise / music.mention.none
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("text", [
    "你唱得真好听。",
    "她唱歌真厉害。",
])
def test_mention_praise(text):
    judged = classify_text(text)
    assert judged["event_type"] == "music_mention"
    assert judged["l2"]["act"] == "mention_praise"
    assert judged["l2"]["reason_code"] == "L2.mention_praise"
    assert judged["l3"]["intent"] == "music.mention.praise"
    assert judged["l3"]["reason_code"] == "L3.music.mention.praise"
    assert _codes(judged) == ["L2.mention_praise", "L3.music.mention.praise"]


@pytest.mark.parametrize("text", [
    "这首歌的旋律挺抓耳的。",
    "背景音乐能不能小一点？",
])
def test_mention_none(text):
    judged = classify_text(text)
    assert judged["event_type"] == "music_mention"
    assert judged["l2"]["act"] == "mention_praise"
    assert judged["l2"]["reason_code"] == "L2.mention_praise"
    assert judged["l3"]["intent"] == "music.mention.none"
    assert judged["l3"]["reason_code"] == "L3.music.mention.none"
    assert _codes(judged) == ["L2.mention_praise", "L3.music.mention.none"]


# ══════════════════════════════════════════════════════════════════════
# L2.chitchat + critique → music.mention.critique
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("text", [
    "这句唱得有点跑调。",
    "昨天那首真难听。",
])
def test_critique(text):
    judged = classify_text(text)
    assert judged["event_type"] == "critique"
    assert judged["l2"]["act"] == "chitchat"
    assert judged["l2"]["reason_code"] == "L2.chitchat"
    assert judged["l3"]["intent"] == "music.mention.critique"
    assert judged["l3"]["reason_code"] == "L3.music.mention"
    assert _codes(judged) == ["L2.chitchat", "L3.music.mention"]


# ══════════════════════════════════════════════════════════════════════
# music.decline（明确推后 / 拒绝）
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("text", [
    "改天吧，今天先不唱了。",
    "我累了，先歇着吧。",
])
def test_music_decline(text):
    judged = classify_text(text)
    assert judged["event_type"] == "music_refuse"
    assert judged["l2"]["act"] == "chitchat"
    assert judged["l2"]["reason_code"] == "L2.chitchat"
    assert judged["l3"]["intent"] == "music.decline.none"
    assert judged["l3"]["reason_code"] == "L3.music.decline"
    assert _codes(judged) == ["L2.chitchat", "L3.music.decline"]
    assert judged["negated"] is True


# ══════════════════════════════════════════════════════════════════════
# 兜底：L2.chitchat / L3.chitchat.none（无音乐词、无关心、无疑问）
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("text", [
    "今天地铁上人好多。",
    "我刚把房间收拾完。",
])
def test_chitchat_fallback(text):
    judged = classify_text(text)
    assert judged["event_type"] == "user_message"
    assert judged["l2"]["act"] == "chitchat"
    assert judged["l2"]["reason_code"] == "L2.chitchat"
    assert judged["l3"]["intent"] == "chitchat.none"
    assert judged["l3"]["reason_code"] == "L3.chitchat.none"
    assert _codes(judged) == ["L2.chitchat", "L3.chitchat.none"]
    assert judged["negated"] is False


# ══════════════════════════════════════════════════════════════════════
# 空输入兜底（classify_text 的入口保护）
# ══════════════════════════════════════════════════════════════════════

def test_empty_text_is_chitchat_none():
    judged = classify_text("   ")
    assert judged["event_type"] == "user_message"
    assert judged["l3"]["intent"] == "chitchat.none"
