# -*- coding: utf-8 -*-
"""否定作用域回归（2026-11-10 修 B2/B3：否定词盲区 + 假同意）。

三组断言：
1. 语义层 ``classify_text``：否定词管住的请求词不算点歌（「请勿放歌」），双否翻回肯定；
2. 作用域边界：否定不过标点、不穿过实词（「不累，唱吧」「你什么都干不好」）；
3. 应答层 ``feedback_events``：有音乐挂起时，否定句只能落 reject / reject_soft，
   绝不许变成 accept / accept_soft。

全部纯内存，不读写真实 data/，不联网。
"""

import os
import sys

import pytest

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from engine.judge import classify_text, is_negated  # noqa: E402
from choice_runtime import feedback_events  # noqa: E402

PENDING = {"music.play": {"asked_at": 10.0, "count": 1, "next_at": 200.0}}


# ══════════════════════════════════════════════════════════════════════
# 1. 肯定句 / 否定句 / 双否
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("text,event", [
    ("我想听歌", "music_request"),
    ("来一首吧", "music_request"),
    ("唱给我听", "music_sing_request"),
])
def test_positive_request_is_unchanged(text, event):
    judged = classify_text(text)
    assert judged["event_type"] == event
    assert judged["negated"] is False


@pytest.mark.parametrize("text", [
    "请勿放歌",
    "请勿唱歌",
    "不要唱歌",
    "别再放歌了",
    "现在不唱",
    "我没答应",
    "今天不想唱歌",
])
def test_negated_request_is_refusal(text):
    # 请求词被否定词管住 → 是拒绝，不是点歌（B2 的核心）。
    judged = classify_text(text)
    assert judged["event_type"] == "music_refuse"
    assert judged["negated"] is True


def test_double_negation_flips_back_to_request():
    # 「不是（不想听）」= 想听；双否不否定。
    judged = classify_text("不是不想听")
    assert judged["event_type"] == "music_request"
    assert judged["negated"] is False


def test_negation_is_scoped_to_the_clause():
    # 「不」管的是「累」，不是后面的「唱」：分句边界截断否定作用域。
    assert classify_text("不累，唱吧")["event_type"] != "music_refuse"
    assert is_negated("不累，唱吧", 3) is False


def test_negation_does_not_cross_a_content_word():
    # 「你什么都干不好」里的「不好」是在评价人，不是在回绝放歌。
    judged = classify_text("你什么都干不好")
    assert judged["event_type"] not in (
        "music_request", "music_sing_request", "music_refuse",
    )
    assert judged["negated"] is False


def test_is_negated_reports_scope():
    assert is_negated("请勿放歌", 2) is True
    assert is_negated("不想听", 1) is True
    assert is_negated("我想听歌", 1) is False


def test_a_not_a_question_is_not_a_refusal():
    # 「要不要 / 想不想」里的「不」是疑问式，不是否定：不能判成拒绝。
    assert classify_text("要不要听首歌呢")["event_type"] != "music_refuse"
    assert feedback_events(["要不要听首歌呢"], PENDING, 123.0) == []


def test_negated_interrogative_is_not_a_refusal():
    # 疑问句永远不下拒绝结论（「不想听吗？」是在问，不是在拒）。
    assert classify_text("不想听吗？")["event_type"] != "music_refuse"


# ══════════════════════════════════════════════════════════════════════
# 2. 有挂起时的各分支组合
# ══════════════════════════════════════════════════════════════════════

def test_pending_positive_reply_accepts():
    assert feedback_events(["好啊"], PENDING, 123.0)[0]["type"] == "accept"


def test_pending_bare_refusal_rejects():
    assert feedback_events(["不好"], PENDING, 123.0)[0]["type"] == "reject"


@pytest.mark.parametrize("text", [
    "现在不唱",
    "请勿放歌",
    "别再放歌了",
    "我没答应",
    "今天不想唱歌，嗓子疼",
])
def test_pending_negative_reply_never_soft_accepts(text):
    # B3：有挂起时否定句绝不许滑成 accept_soft，必须落成拒绝。
    events = feedback_events([text], PENDING, 123.0)
    assert events, "否定句必须产生一条拒绝事件，不能空着让挂起继续吊着"
    assert events[0]["type"] in ("reject", "reject_soft")
    assert events[0]["judge"]["verdict"] in ("reject", "reject_soft")


def test_pending_criticism_of_ability_is_off_topic():
    # 「你什么都干不好」不是对这句问话的回答，也不该被记成拒绝。
    events = feedback_events(["你什么都干不好"], PENDING, 123.0)
    assert events[0]["type"] == "off_topic"


def test_pending_repeat_request_still_soft_accepts():
    # 原有行为：挂了问句时主人再点一次同样的歌 = 想听，温和答应。
    assert feedback_events(["我想听歌"], PENDING, 123.0)[0]["type"] == "accept_soft"
