# -*- coding: utf-8 -*-
"""成长账本「失败→再试」的结构性停止条件（旧引擎重试循环修复）。

线上症状（REPORT_放歌重试循环.md）：``music.play`` 只要历史上失败过，账本反思
每一拍都生成一条「想再试试」，越重试失败越多、强度还随失败数上涨，形成自激
循环（实测失败 673 次仍在放歌）。本文件锁住修复后的状态机：

1. 边沿触发：同一份失败只提议一次（``reflected_fail`` 标记）；
2. 连续失败换招：``streak > 1`` 时不再提议，并清掉上一拍留下的账本重试意图；
3. 成功回执把 streak 归零后，新的失败仍可获得一次重试；
4. 已提议、还没被判的重试（streak == 1 且 fail == 已反思数）保留到真被执行；
5. 规则对所有动作通用，不是 music.play 特例。

全部用例只在内存里跑 ``choice_tick``，不连宿主、不放歌、不发消息。
"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for p in (_PLUGIN, _ENGINE):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine import choice  # noqa: E402


def _tick(state, events=(), now=1000.0, mood=None):
    percepts = {"events": list(events), "at_computer": True, "user_active": True}
    if mood is not None:
        percepts["mood"] = {"valence": mood[0], "arousal": mood[1]}
    return choice.choice_tick(state, percepts, now=now)


def _ledger(action, *, success=0, fail=0, streak=0, reflected=None,
            cooldown=False):
    stats = {"success": success, "fail": fail}
    if streak:
        stats["streak"] = streak
    if reflected is not None:
        stats["reflected_fail"] = reflected
    state = {"tier": "mid", "ledger": {action: stats}}
    if cooldown:
        # 冷却把这一拍拦在「已承诺但没执行」，意图留在 state 里供断言。
        state["cooldowns"] = {action: 9999.0}
    return state


def _retry_intents(state, action):
    return [
        intent for intent in state.get("intents") or []
        if isinstance(intent, dict)
        and str(intent.get("action")) == action
        and str(intent.get("source")) == "reflection:ledger"
    ]


def _retry_candidates(result, action):
    """本拍实际产出的账本重试意图（未执行时留在 state.intents 里）。"""
    return _retry_intents(result["state"], action)


# ── 1. 边沿触发：同一份失败只提一次 ───────────────────────────────────
def test_fresh_failure_proposes_retry_exactly_once():
    # 失败一次（streak == 1），还没反思过 → 提一次，并记下已反思的失败数。
    result = _tick(_ledger("music.play", success=0, fail=1, streak=1,
                           cooldown=True))
    candidates = _retry_candidates(result, "music.play")
    assert len(candidates) == 1
    assert candidates[0]["strength"] == 0.50  # 0.45 + 0.05 * min(1, 3)
    stats = result["state"]["ledger"]["music.play"]
    assert stats["reflected_fail"] == 1

    # 下一拍没有新的失败：同一份失败不再重复提议（但重试还没被判，意图保留）。
    again = _tick(result["state"], now=1062.0)
    assert _retry_candidates(again, "music.play")
    assert again["state"]["ledger"]["music.play"]["reflected_fail"] == 1


def test_reflected_fail_survives_normalization():
    state = _ledger("music.play", success=2, fail=7, streak=2, reflected=7)
    normalized = choice._normalize_state(state)
    assert normalized["ledger"]["music.play"]["reflected_fail"] == 7
    # 旧状态没有这个字段：缺省 0，不报错。
    legacy = choice._normalize_state(_ledger("music.play", fail=3, streak=1))
    assert "reflected_fail" not in legacy["ledger"]["music.play"]


# ── 2. 连续失败换招：streak > 1 不再提议，旧意图退场 ──────────────────
def test_consecutive_failures_stop_retry_and_retire_stale_intent():
    state = _ledger("music.play", success=0, fail=2, streak=2, reflected=2)
    state["intents"] = [{
        "action": "music.play",
        "source": "reflection:ledger",
        "strength": 0.55,
        "reason": "账本里 music.play 失败过 2 次，想再试试",
    }]
    result = _tick(state)
    assert _retry_intents(result["state"], "music.play") == []

    # 连失败第三、第四次也一样，不会靠意图「跨拍存活」继续执行。
    for i, streak in enumerate((3, 4), start=1):
        step = _tick(
            _ledger("music.play", fail=streak, streak=streak, reflected=streak),
            now=1000.0 + i * 62.0)
        assert _retry_intents(step["state"], "music.play") == []


def test_legacy_state_without_reflected_field_stops_immediately():
    # 线上升级时的现状：累计失败很多、streak 已经 > 1、没有新字段。
    result = _tick(_ledger("music.play", success=697, fail=673, streak=2))
    assert _retry_intents(result["state"], "music.play") == []


# ── 3. 成功回执打断 streak：新的失败仍能重试一次 ──────────────────────
def test_success_resets_streak_then_new_failure_retries_once():
    state = _ledger("music.play", success=3, fail=5, streak=3, reflected=5)
    # 成功回执：streak 归零，不再提。
    ok = _tick(state, [{"type": "outcome", "text": "music.play:ok",
                        "ts": 1000.0, "origin": "host_receipt"}])
    stats = ok["state"]["ledger"]["music.play"]
    assert stats["success"] == 4 and stats.get("streak", 0) == 0
    assert _retry_intents(ok["state"], "music.play") == []

    # 新的失败（新的一串，streak == 1）→ 再提一次。
    fresh = _tick(
        ok["state"],
        [{"type": "outcome", "text": "music.play:fail",
          "ts": 1062.0, "origin": "host_receipt"}], now=1062.0)
    assert len(_retry_intents(fresh["state"], "music.play")) == 1
    assert fresh["state"]["ledger"]["music.play"]["reflected_fail"] == 6

    # 这次重试也失败 → streak 2 → 停止。
    failed = _tick(
        fresh["state"],
        [{"type": "outcome", "text": "music.play:fail",
          "ts": 1124.0, "origin": "host_receipt"}], now=1124.0)
    assert _retry_intents(failed["state"], "music.play") == []


# ── 4. 规则对所有动作通用 ────────────────────────────────────────────
def test_stop_condition_is_generic_to_every_action():
    actions = ("music.play", "music.practice", "goal.plan",
               "memory.organize", "mood.reflect", "speak.greet")
    for action in actions:
        fresh = _tick(_ledger(action, success=1, fail=1, streak=1,
                              cooldown=True))
        assert len(_retry_candidates(fresh, action)) == 1, action
        stopped = _tick(_ledger(action, success=1, fail=2, streak=2,
                                reflected=2, cooldown=True))
        assert _retry_intents(stopped["state"], action) == [], action


# ── 5. 线上循环复现：失败回执每拍都来，也只重试一次 ───────────────────
def test_failure_every_tick_does_not_loop_music_play():
    """模拟线上：每拍都收到一条 music.play:fail，music.play 最多执行一次。"""
    mood = (0.8, 0.7)  # 线上心境给 music.play 的加分足以过承诺阈值
    state = _ledger("music.play", success=0, fail=3, streak=0, reflected=3)
    plays = 0
    fail_events = 0
    for i in range(12):
        now = 1000.0 + i * 62.0
        events = []
        if i > 0:
            fail_events += 1
            events = [{"type": "outcome", "text": "music.play:fail",
                       "ts": now, "origin": "host_receipt"}]
        result = _tick(state, events, now=now, mood=mood)
        state = result["state"]
        if "music.play" in [a.get("action") for a in result.get("actions") or []]:
            plays += 1
    assert fail_events == 11
    # 修复前同一场景 12 拍执行 6 次；修复后最多一次（这一串失败只试一次）。
    assert plays <= 1, plays
    assert state["ledger"]["music.play"]["streak"] >= 2


# ── 6. 合成隔离：测试 / 注入回执不进账本，也不驱动真实动作 ─────────────
def _played(result):
    return [a.get("action") for a in result.get("actions") or []].count("music.play")


def test_override_outcome_does_not_touch_ledger_or_play():
    """监工场景 A：/choose 注入的「放歌失败」标 origin=override，只留痕。"""
    state = _ledger("music.play", success=5, fail=2, streak=0, reflected=2)
    result = _tick(
        state,
        [{"type": "outcome", "text": "music.play:fail", "ts": 1000.0,
          "origin": "override"}],
        now=1000.0, mood=(0.8, 0.7))
    stats = result["state"]["ledger"]["music.play"]
    assert (stats["fail"], stats.get("streak", 0), stats["reflected_fail"]) == (2, 0, 2)
    assert _played(result) == 0
    assert result["state"]["last_l1"]["reason_code"] == "ledger.synthetic_outcome_ignored"
    # 之后几拍也不会因为这条假回执产生重试。
    state = result["state"]
    for i in range(1, 4):
        step = _tick(state, now=1000.0 + i * 62.0, mood=(0.8, 0.7))
        assert _played(step) == 0
        state = step["state"]
    assert state["ledger"]["music.play"]["fail"] == 2


def test_synthetic_outcome_does_not_touch_ledger_or_play():
    """监工场景 A：origin=smoke、synthetic=true 的回执同样只留痕。"""
    state = _ledger("music.play", success=5, fail=2, streak=0, reflected=2)
    result = _tick(
        state,
        [{"type": "outcome", "text": "music.play:fail", "ts": 1000.0,
          "origin": "smoke", "synthetic": True}],
        now=1000.0, mood=(0.8, 0.7))
    stats = result["state"]["ledger"]["music.play"]
    assert (stats["fail"], stats.get("streak", 0), stats["reflected_fail"]) == (2, 0, 2)
    assert _played(result) == 0
    # 之后几拍也不会因为这条假回执产生重试。
    state = result["state"]
    for i in range(1, 5):
        step = _tick(state, now=1000.0 + i * 62.0, mood=(0.8, 0.7))
        assert _played(step) == 0
        state = step["state"]
    assert state["ledger"]["music.play"]["fail"] == 2


def test_host_receipt_still_books_and_retries_once():
    """真实宿主回执（origin=host_receipt）照旧记账，并触发一次重试。"""
    state = _ledger("music.play", success=5, fail=2, streak=0, reflected=2)
    result = _tick(
        state,
        [{"type": "outcome", "text": "music.play:fail", "ts": 1000.0,
          "origin": "host_receipt"}],
        now=1000.0, mood=(0.8, 0.7))
    stats = result["state"]["ledger"]["music.play"]
    assert (stats["fail"], stats["streak"], stats["reflected_fail"]) == (3, 1, 3)
    assert _played(result) == 1
    last = result["state"].get("last_l1") or {}
    assert last.get("reason_code") != "ledger.synthetic_outcome_ignored"


def test_legacy_outcome_without_origin_still_books():
    """旧数据 / 旧测试不带 origin 的回执按真实处理（兼容 pending_outcomes）。"""
    state = _ledger("goal.plan", success=1, fail=2, streak=0, reflected=2)
    result = _tick(
        state,
        [{"type": "outcome", "text": "goal.plan:fail", "ts": 1000.0}],
        now=1000.0)
    stats = result["state"]["ledger"]["goal.plan"]
    assert (stats["fail"], stats["streak"]) == (3, 1)
