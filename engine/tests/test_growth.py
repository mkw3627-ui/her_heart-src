# -*- coding: utf-8 -*-
"""成长账本单测：经验 / 证据门槛 / 去重 / 决策 / 抉择→经验链路。

全部落在 pytest 的 tmp_path，不读写真实 data/，不联网。
"""

import os
import sys

import pytest

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from growth import (  # noqa: E402
    DAILY_EXPERIENCE_BUDGET,
    GrowthError,
    GrowthLedger,
    record_choice_tick,
)


class Clock:
    def __init__(self, start=1793000000.0):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def make_ledger(tmp_path, clock):
    return GrowthLedger(tmp_path / "experience_growth_v1.json", clock=clock)


def test_record_experience_persists(tmp_path):
    clock = Clock()
    ledger = make_ledger(tmp_path, clock)
    row = ledger.record_experience(what_happened="主人说喜欢听她唱歌", source="owner_chat",
                                   tags=["music"], evidence_confidence=0.9)
    assert row["id"]
    assert row["source_reliability"] == 0.9
    assert row["counts_as_evidence"] is True

    reloaded = make_ledger(tmp_path, clock)
    snap = reloaded.snapshot()
    assert snap["counts"]["experiences"] == 1
    assert snap["experiences"][0]["what_happened"] == "主人说喜欢听她唱歌"


def test_duplicate_is_deduplicated_within_window(tmp_path):
    clock = Clock()
    ledger = make_ledger(tmp_path, clock)
    first = ledger.record_experience(what_happened="一起听了会儿歌", source="shared_activity")
    second = ledger.record_experience(what_happened="一起听了会儿歌", source="shared_activity")
    assert not first.get("deduplicated")
    assert second.get("deduplicated") is True
    assert second["id"] == first["id"]
    assert ledger.snapshot()["counts"]["experiences"] == 1


def test_daily_budget_is_enforced(tmp_path):
    clock = Clock()
    ledger = make_ledger(tmp_path, clock)
    for index in range(DAILY_EXPERIENCE_BUDGET):
        ledger.record_experience(what_happened="第 %d 件小事" % index, source="owner_chat")
    with pytest.raises(GrowthError) as exc:
        ledger.record_experience(what_happened="超预算的一件", source="owner_chat")
    assert "budget" in str(exc.value)


def test_propose_tendency_requires_real_evidence(tmp_path):
    clock = Clock()
    ledger = make_ledger(tmp_path, clock)
    with pytest.raises(GrowthError):
        ledger.propose_tendency(dimension="interest_curiosity", statement="她喜欢唱歌",
                                supporting_experience_ids=["deadbeef"])
    with pytest.raises(GrowthError):
        ledger.propose_tendency(dimension="interest_curiosity", statement="她喜欢唱歌",
                                supporting_experience_ids=[])


def test_evidence_gate_rises_with_count_days_and_weight(tmp_path):
    clock = Clock()
    ledger = make_ledger(tmp_path, clock)

    def add(text):
        return ledger.record_experience(what_happened=text, source="owner_chat",
                                        tags=["music"], evidence_confidence=0.9)["id"]

    e1, e2 = add("主人夸她唱得好"), add("主人说想听新歌")
    first = ledger.propose_tendency(
        dimension="interest_curiosity", statement="她越来越愿意主动练歌",
        supporting_experience_ids=[e1, e2],
    )
    assert first["status"] == "emerging"

    clock.advance(86400)
    e3 = add("主人又点了一首歌")
    clock.advance(86400)
    e4 = add("主人说最近歌单不错")
    second = ledger.propose_tendency(
        dimension="interest_curiosity", statement="她越来越愿意主动练歌",
        supporting_experience_ids=[e1, e2, e3, e4],
    )
    assert second["id"] == first["id"]
    assert second["status"] == "established"
    assert second["evidence"]["distinct_days"] >= 3


def test_retracted_experience_loses_evidence(tmp_path):
    clock = Clock()
    ledger = make_ledger(tmp_path, clock)
    e1 = ledger.record_experience(what_happened="主人说喜欢安静一点", source="owner_chat")["id"]
    e2 = ledger.record_experience(what_happened="主人又说想热闹点", source="owner_chat")["id"]
    tend = ledger.propose_tendency(dimension="expression_timing", statement="她说话会收敛",
                                   supporting_experience_ids=[e1, e2])
    assert tend["evidence"]["usable_support"] == 2
    ledger.retract_experience(experience_id=e1, reason="后来澄清说反了")
    snap = ledger.snapshot()
    updated = [t for t in snap["tendencies"] if t["id"] == tend["id"]][0]
    assert updated["evidence"]["usable_support"] == 1


# ── 抉择 → 成长经验：修复断掉的中间环节 ─────────────────────────────────
def test_record_choice_tick_writes_experience_and_decision(tmp_path):
    clock = Clock()
    ledger = make_ledger(tmp_path, clock)
    out = record_choice_tick(
        ledger,
        cycle=3,
        trigger="user_return",
        actions=[{"action": "speak.greet", "type": "do", "reason": "主人刚回来"}],
        delivered=[{"action": "speak.greet", "ok": True}],
        now=clock(),
        persona="小蓝",
    )
    assert out["errors"] == []
    assert len(out["experiences"]) == 1
    assert out["experiences"][0]["outcome"] == "succeeded"
    assert out["decision"]

    snap = ledger.snapshot()
    assert snap["counts"]["experiences"] == 1
    assert snap["counts"]["decisions"] == 1
    decision = snap["decisions"][0]
    assert decision["outcome"] == "succeeded"
    assert decision["referenced_ids"] == [out["experiences"][0]["id"]]


def test_record_choice_tick_marks_failed_delivery(tmp_path):
    clock = Clock()
    ledger = make_ledger(tmp_path, clock)
    out = record_choice_tick(
        ledger,
        cycle=4,
        trigger="periodic",
        actions=[{"action": "music.play", "type": "do", "reason": "想放首歌"}],
        delivered=[{"action": "music.play", "ok": False}],
        now=clock(),
    )
    assert out["experiences"][0]["outcome"] == "failed"
    assert ledger.snapshot()["decisions"][0]["outcome"] == "failed"


def test_record_choice_tick_is_a_noop_without_actions(tmp_path):
    clock = Clock()
    ledger = make_ledger(tmp_path, clock)
    out = record_choice_tick(ledger, cycle=5, trigger="idle", actions=[], delivered=[],
                             now=clock())
    assert out == {"experiences": [], "decision": "", "tendencies": [], "errors": []}


def test_record_choice_tick_never_raises_on_garbage(tmp_path):
    clock = Clock()
    ledger = make_ledger(tmp_path, clock)
    out = record_choice_tick(
        ledger,
        cycle=6,
        trigger="x",
        actions=[{"type": "do"}, "not-a-dict", {"action": "memory.organize", "type": "log"}],
        delivered="not-a-list",
        now=clock(),
    )
    assert isinstance(out, dict)
    assert isinstance(out["errors"], list)


def test_record_choice_tick_proposes_tendency_across_days(tmp_path):
    clock = Clock()
    ledger = make_ledger(tmp_path, clock)
    action = {"action": "music.practice", "type": "do", "reason": "想练熟副歌"}
    summaries = []
    for index in range(3):
        out = record_choice_tick(
            ledger,
            cycle=10 + index,
            trigger="praise",
            actions=[dict(action)],
            delivered=[{"action": "music.practice", "ok": True}],
            now=clock(),
        )
        summaries.append(out)
        clock.advance(86400)

    assert summaries[-1]["tendencies"], "≥3 次、跨 ≥2 天应自动提出倾向"
    propos = summaries[-1]["tendencies"][0]
    assert propos["action"] == "music.practice"
    assert propos["status"] in ("candidate", "emerging", "established")
    assert ledger.snapshot()["tendencies"], "倾向应落在账本里"


def test_growth_never_touches_state_json(tmp_path):
    state_file = tmp_path / "state.json"
    state_file.write_text('{"tier": "mid"}', encoding="utf-8")
    before = state_file.read_bytes()
    clock = Clock()
    ledger = make_ledger(tmp_path, clock)
    record_choice_tick(
        ledger,
        cycle=1,
        trigger="praise",
        actions=[{"action": "speak.greet", "type": "do"}],
        delivered=[{"action": "speak.greet", "ok": True}],
        now=clock(),
    )
    assert state_file.read_bytes() == before
    assert (tmp_path / "experience_growth_v1.json").exists()
