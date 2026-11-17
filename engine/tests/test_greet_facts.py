# -*- coding: utf-8 -*-
"""主动开口的事实前提（2026-11-12）单测。

真实事故：19:28:46 主人刚说「咱只是想更你一起过日子」，19:28:47 她刚回过，
19:28:50 她却发「你人呢，怎么不吭声了」。

根因：``intent_note`` 的参考文本头写死了「主人并没有开口」，不看事实。
修复后按 ``facts``（last_human_text / gap_seconds / last_msg_type）条件化。
"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_PLUGIN = os.path.abspath(os.path.join(_HERE, "..", ".."))
if _PLUGIN not in sys.path:
    sys.path.insert(0, _PLUGIN)

from engine.outlet import _interaction_head, intent_note  # noqa: E402


def test_head_denies_silence_claim_when_owner_just_spoke():
    head = _interaction_head({"last_human_text": "咱只是想更你一起过日子",
                              "gap_seconds": 4.0, "last_msg_type": "human"})
    assert "并没有开口" not in head
    assert "咱只是想更你一起过日子" in head
    assert "你人呢" in head  # 明令禁止，而不是鼓励


def test_head_denies_silence_claim_when_she_just_replied():
    head = _interaction_head({"last_human_text": "", "gap_seconds": 3.0,
                              "last_msg_type": "ai"})
    assert "并没有开口" not in head
    assert "刚刚已经回过一次话" in head


def test_head_reports_gap_when_owner_quiet_but_recent():
    head = _interaction_head({"last_human_text": "", "gap_seconds": 900.0,
                              "last_msg_type": "human"})
    assert "15 分钟前" in head
    assert "并没有开口" not in head


def test_head_falls_back_to_legacy_when_no_facts():
    head = _interaction_head(None)
    assert "主人并没有开口" in head
    head2 = _interaction_head({})
    assert "主人并没有开口" in head2


def test_greet_note_has_no_silence_premise_when_owner_present():
    text = intent_note("speak.greet", "想跟你说说话", asking=False,
                       facts={"last_human_text": "我在呢", "gap_seconds": 2.0,
                              "last_msg_type": "human"})
    assert "并没有开口" not in text
    assert "主人就在这儿" in text


def test_greet_still_available_when_really_quiet():
    text = intent_note("speak.greet", "想跟你说说话", asking=False,
                       facts={"last_human_text": "", "gap_seconds": 7200.0,
                              "last_msg_type": "human"})
    assert "主人并没有开口" in text
