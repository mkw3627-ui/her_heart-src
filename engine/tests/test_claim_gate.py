# -*- coding: utf-8 -*-
"""「先证据后开口」+「出声互斥」回归。

全部纯内存：证据块用 music_synth:ms_claim_check 的真实返回形状，不连宿主。
覆盖两个实测反例：
1. 16:58 那次录音只有 28 秒、这首歌 215 秒，流水线判定 blocked，作业却记成
   done/「完成」，模型照着说了「唱完了」——现在 blocked 证据下参考文本必须
   被改写成「还在弄」，且不得出现可当事实读的完成说法；
2. 她上一句说完、主人还没接话，下一拍又开口——SpeechGate 必须压掉并合并。
   （2026-11-11 起：只有「她刚说完」是硬闸；主人刚说话 / 对话还热只降权。）
"""

import os
import sys

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from choice_runtime import (  # noqa: E402
    SpeechGate,
    claim_words,
    evidence_note,
    guard_note,
    verify_claims,
)

# 16:58 现场证据的形状（music_synth 判定这首歌不能翻唱）。
BLOCKED = {"ok": True, "checked": True, "state": "blocked", "can_claim_done": False,
           "detail": "不能翻唱：录音只有 28 秒，这首歌 215 秒",
           "track_status": "incomplete", "final_exists": False}
DONE = {"ok": True, "checked": True, "state": "done", "can_claim_done": True,
        "detail": "完成", "track_status": "done", "final_exists": True}
UNKNOWN = {"ok": False, "checked": False, "state": "unknown", "can_claim_done": False,
           "reason": "music_synth 不可用或没有返回真状态"}


# ── 断言词 ─────────────────────────────────────────────────────────────
def test_claim_words_only_completion_language():
    assert claim_words("那首歌唱完了，成品出来了") == ["唱完了", "成品出来了"]
    assert claim_words("要不要再听一首") == []
    assert claim_words(None) == []


# ── verify_claims：四种结论 ────────────────────────────────────────────
def test_no_claim_needs_no_evidence():
    out = verify_claims("要不要再听一首", BLOCKED)
    assert out["verdict"] == "no_claim"


def test_claim_with_real_finished_artifact_is_supported():
    out = verify_claims("唱完了，可以听了", DONE)
    assert out["verdict"] == "supported"
    assert out["can_claim_done"] is True


def test_claim_with_blocked_evidence_is_unsupported():
    out = verify_claims("已经唱好了", BLOCKED)
    assert out["verdict"] == "unsupported"
    assert out["reason_code"] == "L6.claim_without_evidence"
    assert out["evidence_state"] == "blocked"


def test_claim_without_executor_is_unverified_not_trusted():
    assert verify_claims("做好了", None)["verdict"] == "unverified"
    assert verify_claims("做好了", UNKNOWN)["verdict"] == "unverified"


# ── guard_note：参考文本改写（出声前最后一道闸）──────────────────────
def test_guard_rewrites_fake_completion_to_uncertain_wording():
    note = "【插件内部参考】她此刻想说：那首歌唱完了，成品出来了。"
    guarded, check = guard_note(note, BLOCKED, action="放一首歌")
    assert check["verdict"] == "unsupported"
    assert "还在弄" in guarded
    assert "不能" in guarded
    # 改写后是禁令，不是可照读的事实：原文的断言句不再原样出现。
    assert "那首歌唱完了" not in guarded


def test_guard_is_noop_when_evidence_supports_the_claim():
    note = "【插件内部参考】她此刻想说：唱完了。"
    guarded, check = guard_note(note, DONE)
    assert guarded == note
    assert check["verdict"] == "supported"


def test_guard_treats_missing_evidence_as_not_done():
    guarded, check = guard_note("她做好了", UNKNOWN, action="放一首歌")
    assert check["verdict"] == "unverified"
    assert "没有证据就当没完成" in guarded


def test_evidence_note_is_truthful_for_every_state():
    assert "可以如实说做好了" in evidence_note(DONE)
    assert "只能说还在弄" in evidence_note(BLOCKED)
    assert "不要声称" in evidence_note(UNKNOWN)


# ── SpeechGate：状态互斥（不是冷却计时）────────────────────────────────
def _deliver_then(gate, fingerprint, chat_changed, last_type, new_human=False,
                  user_active=False):
    gate.note_pushed(fingerprint, "参考", "speak.greet")
    return gate.observe(new_human=new_human, user_active=user_active,
                        chat_changed=chat_changed, last_msg_type=last_type)


def test_first_tick_is_allowed():
    gate = SpeechGate({})
    decision = gate.observe(new_human=False, user_active=False)
    assert decision["allow"] is True
    assert decision["reason"] == "clear"


def test_after_she_really_spoke_next_proactive_is_suppressed():
    gate = SpeechGate({})
    # 推完参考，下一拍聊天里真的多了一条她的发言、主人没接话。
    decision = _deliver_then(gate, "fp-1", chat_changed=True, last_type="ai")
    assert decision["allow"] is False
    assert decision["reason"] == "awaiting_reply"
    assert decision["awaiting_user"] is True


def test_no_new_ai_message_means_she_did_not_speak_and_gate_reopens():
    gate = SpeechGate({})
    # 推了参考但主人物没开口（聊天没变化）→ 不把她当成「刚说完」，不永久封口。
    decision = _deliver_then(gate, "fp-1", chat_changed=False, last_type="human")
    assert decision["allow"] is True


def test_new_user_message_downgrades_but_does_not_veto():
    # D1（2026-11-11）：主人刚说话只降权，不再一票否决；状态照旧记录，
    # 只有「她刚说完、主人还没接话」才是硬闸。
    gate = SpeechGate({"awaiting_user": True})
    decision = gate.observe(new_human=True, user_active=True)
    assert decision["allow"] is True
    assert decision["reason"] == "just_after_user"
    assert decision["awaiting_user"] is False


def test_active_conversation_no_longer_vetoes_proactive_voice():
    gate = SpeechGate({})
    decision = gate.observe(new_human=False, user_active=True)
    assert decision["allow"] is True
    assert decision["reason"] == "conversation_active"


def test_suppressed_voice_is_merged_not_lost():
    gate = SpeechGate({})
    gate.defer("music.play", "想放首歌", "conversation_active")
    gate.defer("speak.greet", "想打个招呼", "conversation_active")
    rows = gate.take_deferred()
    assert [row["action"] for row in rows] == ["music.play", "speak.greet"]
    assert gate.take_deferred() == []


def test_gate_snapshot_roundtrips_through_cursor():
    gate = SpeechGate({"awaiting_user": True})
    gate.defer("music.play", "想放首歌", "awaiting_reply")
    restored = SpeechGate(gate.snapshot())
    assert restored.awaiting_user is True
    assert restored.take_deferred()[0]["action"] == "music.play"
