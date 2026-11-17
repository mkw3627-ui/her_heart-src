# -*- coding: utf-8 -*-
"""宿主侧编排回归：tick 串行门 / 脏输入消毒 / ask 记账回滚 / 反馈事件。

对应体检 B1–B4。全部纯内存，不读写真实 data/，不联网。
"""

import os
import sys
import threading
import time

import pytest

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from choice_runtime import (  # noqa: E402
    TickGate,
    feedback_events,
    outcome_events,
    reconcile_pending_asks,
    sanitize_memory,
    sanitize_perception_override,
)
from growth import GrowthLedger, record_choice_tick  # noqa: E402


class Clock:
    def __init__(self, start=1793000000.0):
        self.t = start

    def __call__(self):
        return self.t


# ══════════════════════════════════════════════════════════════════════
# B1：tick 串行化
# ══════════════════════════════════════════════════════════════════════

def test_tick_gate_is_not_reentrant():
    gate = TickGate(timeout=0.05)
    assert gate.acquire() is True
    assert gate.acquire() is False          # 同线程重入必须被拒，不能放行
    gate.release()
    assert gate.acquire(timeout=0.05) is True
    gate.release()
    assert gate.stats["entered"] == 2
    assert gate.stats["busy_timeouts"] == 1


def test_tick_gate_serializes_concurrent_ticks():
    gate = TickGate(timeout=5.0)
    active = []
    peak = []
    failures = []

    def worker():
        if not gate.acquire():
            failures.append("timeout")
            return
        try:
            active.append(1)
            peak.append(len(active))
            time.sleep(0.02)
            active.pop()
        finally:
            gate.release()

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert failures == []
    assert max(peak) == 1, "同一时刻只允许一轮 tick"
    assert gate.stats["entered"] == 8


# ══════════════════════════════════════════════════════════════════════
# B3：脏输入消毒（非 dict / 脏 memory 一律不进引擎）
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("bad", [None, "memory", 12, ["a"], (1, 2), object()])
def test_sanitize_memory_ignores_non_dict(bad):
    assert sanitize_memory(bad) is None


def test_sanitize_memory_normalizes_fields():
    out = sanitize_memory(
        {
            "priors": {"music.play": "0.8", "speak.greet": 5, "bad": None},
            "facts": [{"text": "她喜欢听歌", "score": "0.5"}, "x", {"text": "   "}],
        }
    )
    assert out == {
        "priors": {"music.play": 0.8, "speak.greet": 1.0},
        "facts": [{"text": "她喜欢听歌", "score": 0.5, "tier": "", "entity": ""}],
    }


def test_sanitize_memory_coerces_bad_inner_types_to_empty():
    assert sanitize_memory({"priors": "bad", "facts": "bad"}) == {"priors": {}, "facts": []}


@pytest.mark.parametrize("bad", [None, "x", 3, [1, 2]])
def test_sanitize_override_non_dict_is_empty(bad):
    assert sanitize_perception_override(bad) == {}


def test_sanitize_override_drops_dirty_and_keeps_clean():
    payload = sanitize_perception_override(
        {
            "memory": {"priors": "x", "facts": 3},
            "user_active": "true",              # 非 bool：忽略，不能 bool("true") 变 True
            "quiet_hours": True,
            "mood": {"valence": "bad"},         # 读不成数：整块丢掉
            "events": [None, {"type": "praise", "text": "好听"}, {"text": "没有 type"}],
        }
    )
    assert payload == {
        "memory": {"priors": {}, "facts": []},
        "quiet_hours": True,
        "events": [{"type": "praise", "text": "好听", "ts": 0.0}],
    }


# ══════════════════════════════════════════════════════════════════════
# B2：没真正开口的 ask 不回滚 pending 记账（只标记 undelivered）
# ══════════════════════════════════════════════════════════════════════

def _ask(action):
    return {"type": "ask", "action": action, "message": "要不要", "reason": "想问"}


def test_reconcile_keeps_pending_for_undelivered_asks():
    """新设计：未开口的 ask 也不回滚 —— 退避记录保留，避免每 5 分钟重记一次催问。"""
    base = {"pending_asks": {"speak.greet": {"asked_at": 1.0, "count": 1, "next_at": 2.0}}}
    state = {
        "pending_asks": {
            "music.play": {"asked_at": 9.0, "count": 3, "next_at": 99.0},
            "speak.greet": {"asked_at": 9.0, "count": 2, "next_at": 99.0},
            "memory.organize": {"asked_at": 9.0, "count": 1, "next_at": 99.0},
        }
    }
    actions = [_ask("music.play"), _ask("speak.greet"), _ask("memory.organize")]
    delivered = [{"kind": "ask_voice", "action": "music.play", "ok": True}]

    new_state, undelivered = reconcile_pending_asks(state, actions, delivered, base)

    assert undelivered == ["speak.greet", "memory.organize"]
    # 引擎记下的 pending 原样保留（不回滚到 base，也不抹掉新条目）。
    assert new_state["pending_asks"] == state["pending_asks"]
    assert new_state["pending_asks"]["speak.greet"]["count"] == 2
    assert "memory.organize" in new_state["pending_asks"]
    # 入参不得被就地改动（引擎返回的 state 还要给日志用）
    assert state["pending_asks"]["speak.greet"]["count"] == 2
    assert "memory.organize" in state["pending_asks"]


def test_reconcile_treats_rejected_voice_as_undelivered():
    state = {"pending_asks": {"music.play": {"asked_at": 9.0, "count": 2, "next_at": 99.0}}}
    delivered = [{"kind": "ask_voice", "action": "music.play", "ok": False}]
    new_state, undelivered = reconcile_pending_asks(state, [_ask("music.play")], delivered, {})
    assert undelivered == ["music.play"]
    # 投递失败也保留退避记录（不出声 ≠ 撤销这次问句的计数）。
    assert new_state["pending_asks"]["music.play"]["count"] == 2


def test_reconcile_is_noop_without_asks():
    state = {"pending_asks": {"music.play": {"asked_at": 1.0, "count": 1, "next_at": 2.0}}}
    actions = [{"type": "do", "action": "speak.greet"}]
    new_state, undelivered = reconcile_pending_asks(state, actions, [], {})
    assert undelivered == []
    assert new_state == state


# ══════════════════════════════════════════════════════════════════════
# B4：反馈事件（主人回答 / 原生执行回执）
# ══════════════════════════════════════════════════════════════════════

# asked_at 必须早于回答时间（G2：只有问过之后说的话才算回答）。
PENDING = {
    "music.play": {"asked_at": 10.0, "count": 1, "next_at": 200.0},
    "speak.greet": {"asked_at": 9.0, "count": 2, "next_at": 200.0},
}


def test_feedback_accept_targets_latest_pending_ask():
    events = feedback_events(["好啊"], PENDING, now=123.0)
    assert len(events) == 1
    assert events[0]["type"] == "accept"
    assert events[0]["action"] == "music.play"
    assert events[0]["text"] == "好啊"          # 事件的 text 是主人原话，不是动作名
    assert events[0]["evidence"] == "好啊"
    assert events[0]["origin"] == "user_text"
    assert events[0]["ts"] == 123.0
    assert events[0]["reason_code"] == "L1.accept"


def test_feedback_reject_wins_over_affirm():
    # "不好" 里含 "好"，拒绝必须优先
    assert feedback_events(["不好"], PENDING, 123.0)[0]["type"] == "reject"


def test_feedback_soft_variants_for_deferral():
    events = feedback_events(["现在先不唱了哦~"], PENDING, 123.0)
    assert events[0]["type"] == "reject_soft"
    assert events[0]["reason_code"] == "L1.reject_soft"
    assert feedback_events(["好吧"], PENDING, 123.0)[0]["type"] == "accept_soft"


def test_feedback_off_topic_when_reply_ignores_the_ask():
    events = feedback_events(["宝宝"], PENDING, 123.0)
    assert events[0]["type"] == "off_topic"
    assert events[0]["reason_code"] == "L1.off_topic"


def test_feedback_off_topic_reason_names_the_gate():
    # 「好呀，路上小心」有答应词，但说的是别的事：reason 必须写明是哪道闸拦下的
    # （新契约：道别/计划类命中 plan_not_consent，话题不符命中 topic_mismatch）。
    events = feedback_events(["好呀，路上小心"], PENDING, 123.0)
    assert events[0]["type"] == "off_topic"
    assert events[0]["reason_code"] == "L1.off_topic|plan_not_consent"


def test_music_refusal_does_not_touch_unrelated_pending():
    # 「先不唱了」只回答音乐类问句；没有音乐挂起时不许产出事件、不许清无关挂起。
    pending = {"cost.purchase": {"asked_at": 10.0, "count": 1, "next_at": 200.0}}
    assert feedback_events(["现在先不唱了哦~"], pending, 123.0) == []


def test_feedback_ignores_chat_and_missing_pending():
    assert feedback_events(["今天天气不错我们去吃点什么吧好不好"], PENDING, 123.0) == []
    assert feedback_events(["要不要听首歌呢"], PENDING, 123.0) == []
    assert feedback_events(["好"], {}, 123.0) == []
    assert feedback_events([], PENDING, 123.0) == []


def test_outcome_events_only_from_real_executor_receipts():
    delivered = [
        {"kind": "music_play", "action": "music.play", "ok": True},
        {"kind": "ask_voice", "action": "speak.greet", "ok": True},
        {"kind": "music_play", "action": "music.skip", "ok": False},
    ]
    events = outcome_events(delivered, now=7.0)
    assert events == [
        {"type": "outcome", "text": "music.play:ok", "ts": 7.0,
         "origin": "host_receipt"},
        {"type": "outcome", "text": "music.skip:fail", "ts": 7.0,
         "origin": "host_receipt"},
    ]


def test_outcome_events_tolerate_garbage():
    assert outcome_events("not-a-list", 1.0) == []
    assert outcome_events([None, {"kind": "music_play"}, "x"], 1.0) == []


# ══════════════════════════════════════════════════════════════════════
# B2 记账口径：未投递 ask = abandoned，宿主无执行器 = deferred
# ══════════════════════════════════════════════════════════════════════

def test_undelivered_ask_is_abandoned_not_deferred(tmp_path):
    clock = Clock()
    ledger = GrowthLedger(tmp_path / "experience_growth_v1.json", clock=clock)
    out = record_choice_tick(
        ledger,
        cycle=11,
        trigger="periodic",
        actions=[{"action": "music.play", "type": "ask", "reason": "想问要不要放歌"}],
        delivered=[],
        now=clock(),
        undelivered=["music.play"],
    )
    assert out["experiences"][0]["outcome"] == "abandoned"
    assert ledger.snapshot()["decisions"][0]["outcome"] == "deferred"


def test_missing_executor_action_stays_deferred(tmp_path):
    clock = Clock()
    ledger = GrowthLedger(tmp_path / "experience_growth_v1.json", clock=clock)
    out = record_choice_tick(
        ledger,
        cycle=12,
        trigger="praise",
        actions=[{"action": "music.practice", "type": "do", "reason": "想练歌"}],
        delivered=[],
        now=clock(),
    )
    assert out["experiences"][0]["outcome"] == "deferred"
