# -*- coding: utf-8 -*-
"""H05 阶段转移单测：转移表 / 条件 / 性格调制 / 种子可复现 / 重新点燃 / 接线。

覆盖 PLAN 第 5 节 H05：
1. ``TRANSITIONS`` 结构合法（阶段在图内、权重为正、条件可调），余温阶段不再往下转；
2. 转移条件：这一拍没新刺激才走、情绪淡掉一半才松动；
3. 性格调制：嘴硬 → 更常 holding，外露 → 更常 flare；
4. 波动性决定转移温度（同一随机数下单调）；
5. 固定种子可复现；不同 tick 可以走出不同路径但都合法；
6. 本拍新生不转移；本拍刚喂过不把 flare 转走；
7. softening / aftertaste 被同一件事再喂 → 回 flare（重新点燃）；
8. 每次转移写清「从 X 到 Y，因为…，抽中概率 p」，并更新 phase_since；
9. 抽签按 (tick, episode_id) 独立：别的片段在不在，不影响这一段；
10. 合成片段照样转移，但 synthetic 标记不会被阶段转移改写；
11. 合成片段的转移 / 重新点燃记录带测试标记，真实片段不带，混在同一批日志里可区分；
12. ``heart_step`` 跨拍推进阶段，frame 的 dominant / blend 跟着变。
"""
from __future__ import annotations

import copy
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for _p in (_PLUGIN, _ENGINE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine.heart import episodes as episodes_mod  # noqa: E402
from engine.heart import heart_step  # noqa: E402
from engine.heart import build_signals  # noqa: E402
from engine.heart import schema  # noqa: E402


def _ep(phase="flare", **overrides):
    item = {
        "id": "ep_t", "emotion": "anger", "cause": "他说的和看到的对不上",
        "target": "owner", "kind": "emotional",
        "intensity": 0.6, "peak": 0.8, "phase": phase,
        "born_at": 1000.0, "last_fed_at": 1000.0, "phase_since": 1000.0,
        "half_life_s": 3600.0, "residue": 0.2, "synthetic": False,
    }
    item.update(overrides)
    return item


def _heart(*episodes):
    return schema.normalize_heart({"episodes": list(episodes),
                                   "last_step_at": 1000.0})


def _advance(heart, now, traits=None):
    return episodes_mod.advance(
        heart, {}, traits if traits is not None else {}, now,
        schema.rng_for(int(now)))


# ── 1. 转移表结构 ─────────────────────────────────────────────────────
def test_transitions_shape():
    assert set(episodes_mod.TRANSITIONS) == set(schema.PHASES)
    for phase, rows in episodes_mod.TRANSITIONS.items():
        for row in rows:
            assert len(row) == 3, (phase, row)
            next_phase, base, condition = row
            assert next_phase in schema.PHASES, (phase, next_phase)
            assert float(base) > 0, (phase, next_phase)
            assert callable(condition), (phase, next_phase)
    # 余温阶段不再往下转：只能被同类事件重新点燃或自己淡完
    assert episodes_mod.TRANSITIONS["aftertaste"] == ()


# ── 2. 条件 ───────────────────────────────────────────────────────────
def test_conditions_unfed_and_half_faded():
    episode = _heart(_ep())["episodes"][0]
    assert episodes_mod._why_unfed(episode, {}, 1000.0) is None   # 本拍刚喂过
    assert episodes_mod._why_unfed(episode, {}, 1060.0)          # 这一拍没新刺激

    faded = _heart(_ep(intensity=0.3))["episodes"][0]
    assert episodes_mod._why_half_faded(faded, {}, 1060.0)
    fresh = _heart(_ep(intensity=0.7))["episodes"][0]
    assert episodes_mod._why_half_faded(fresh, {}, 1060.0) is None


# ── 3. 性格调制 ───────────────────────────────────────────────────────
def _weights(phase, traits, now=2000.0):
    episode = _heart(_ep(phase=phase))["episodes"][0]
    return {next_phase: weight for next_phase, weight, _reason
            in episodes_mod._options(episode, {}, traits, now, 1.0)}


def test_pride_raises_holding_and_expressive_raises_flare():
    timid = _weights("flare", {"pride": 0.0})
    proud = _weights("flare", {"pride": 1.0})
    assert proud["holding"] == pytest.approx(timid["holding"] * 3.0)
    assert proud["ruminating"] == pytest.approx(timid["ruminating"])

    reserved = _weights("holding", {"expressive": 0.0})
    outgoing = _weights("holding", {"expressive": 1.0})
    assert outgoing["flare"] == pytest.approx(reserved["flare"] * 3.0)
    assert outgoing["ruminating"] == pytest.approx(reserved["ruminating"])


def test_temperature_rises_with_volatility():
    low = episodes_mod._temperature({"volatility": 0.0},
                                    schema.rng_for("temp"))
    high = episodes_mod._temperature({"volatility": 1.0},
                                     schema.rng_for("temp"))
    assert low == pytest.approx(0.5)
    assert 1.0 <= high <= 2.0
    assert high > low


# ── 4. 种子可复现 / 不同 tick ────────────────────────────────────────
def test_advance_same_tick_same_result():
    first = _heart(_ep())
    second = _heart(_ep())
    now = 2000.0
    inner_a = _advance(first, now)
    inner_b = _advance(second, now)
    assert first["episodes"][0]["phase"] == second["episodes"][0]["phase"]
    assert inner_a == inner_b


def test_advance_can_take_different_valid_paths_on_other_ticks():
    outcomes = set()
    for offset in range(30):
        heart = _heart(_ep())
        _advance(heart, 2000.0 + offset)
        outcomes.add(heart["episodes"][0]["phase"])
    assert outcomes == {"holding", "ruminating"}


# ── 5. 本拍新生 / 刚喂过 ─────────────────────────────────────────────
def test_newborn_episode_stays_spark_for_one_tick():
    heart = _heart(_ep(phase="spark", born_at=2000.0, last_fed_at=2000.0))
    inner = _advance(heart, 2000.0)
    assert heart["episodes"][0]["phase"] == "spark"
    assert inner == []


def test_fed_flare_does_not_advance_away():
    heart = _heart(_ep(phase="flare", last_fed_at=2000.0))
    inner = _advance(heart, 2000.0)
    assert heart["episodes"][0]["phase"] == "flare"
    assert inner == []


def test_same_tick_advances_only_once():
    heart = _heart(_ep(phase="spark"))
    _advance(heart, 2000.0)
    phase = heart["episodes"][0]["phase"]
    inner = _advance(heart, 2000.0)  # 同一 now 重放：这一拍已经转过
    assert heart["episodes"][0]["phase"] == phase
    assert inner == []


# ── 6. 重新点燃 ───────────────────────────────────────────────────────
@pytest.mark.parametrize("phase", ["softening", "aftertaste"])
def test_reignite_returns_to_flare(phase):
    heart = _heart(_ep(phase=phase, last_fed_at=2000.0))
    inner = _advance(heart, 2000.0)
    episode = heart["episodes"][0]
    assert episode["phase"] == "flare"
    assert episode["phase_since"] == 2000.0
    assert len(inner) == 1 and "重新点燃" in inner[0]
    assert "%s → flare" % phase in inner[0]


def test_fractional_now_still_detects_fed():
    """now 有小数时，「这一拍刚喂过」也要认出来（时间戳按 3 位存）。"""
    now = 2000.1234
    heart = _heart(_ep(phase="softening", last_fed_at=round(now, 3)))
    inner = _advance(heart, now)
    assert heart["episodes"][0]["phase"] == "flare"
    assert "重新点燃" in inner[0]


# ── 7. 记录格式 / phase_since ────────────────────────────────────────
def test_transition_is_logged_with_reason_and_probability():
    heart = _heart(_ep(phase="spark"))
    inner = _advance(heart, 2000.0)
    assert len(inner) == 1
    line = inner[0]
    assert "阶段：" in line and "spark → flare" in line
    assert "因为" in line and "抽中概率 100%" in line
    assert heart["episodes"][0]["phase_since"] == 2000.0


def test_probability_with_two_options_is_between_zero_and_one():
    heart = _heart(_ep(phase="flare"))
    inner = _advance(heart, 2000.0)
    assert len(inner) == 1
    assert "抽中概率" in inner[0]
    assert "100%" not in inner[0]  # flare 有 holding / ruminating 两个去处


# ── 8. 抽签按片段独立 ─────────────────────────────────────────────────
def test_draw_is_per_episode_independent():
    alone = _heart(_ep())
    crowded = _heart(_ep(), _ep(id="ep_other", intensity=0.55))
    now = 2000.0
    _advance(alone, now)
    _advance(crowded, now)
    target = [ep for ep in crowded["episodes"] if ep["id"] == "ep_t"][0]
    assert target["phase"] == alone["episodes"][0]["phase"]


# ── 9. 合成片段：能转移，标记不变 ─────────────────────────────────────
def test_synthetic_episode_advances_but_keeps_mark():
    heart = _heart(_ep(synthetic=True))
    _advance(heart, 2000.0)
    episode = heart["episodes"][0]
    assert episode["phase"] in ("holding", "ruminating")
    assert episode["synthetic"] is True


# ── 9b. 合成片段的转移记录带测试标记（AUDIT_H05 返工）──────────────────
def test_synthetic_transition_record_carries_test_mark():
    synthetic = _heart(_ep(synthetic=True))
    real = _heart(_ep(synthetic=False))
    line_syn = _advance(synthetic, 2000.0)[0]
    line_real = _advance(real, 2000.0)[0]
    mark = episodes_mod.SYNTHETIC_MARK
    assert line_syn.endswith(mark)
    assert mark not in line_real
    # 同一 tick、同一片段走同一条转移：两句话除标记外逐字相同。
    assert line_syn[: -len(mark)] == line_real


@pytest.mark.parametrize("synthetic", [False, True])
def test_reignite_record_carries_mark_only_for_synthetic(synthetic):
    heart = _heart(_ep(phase="softening", last_fed_at=2000.0,
                       synthetic=synthetic))
    line = _advance(heart, 2000.0)[0]
    assert "重新点燃" in line
    assert (episodes_mod.SYNTHETIC_MARK in line) is synthetic


def test_mixed_real_and_synthetic_logs_are_distinguishable():
    """真实与合成转移混在同一批 inner 里：只有合成那一句带标记。"""
    heart = _heart(_ep(id="ep_real"),
                   _ep(id="ep_syn", emotion="joy", cause="测试探针",
                       synthetic=True))
    inner = _advance(heart, 2000.0)
    mark = episodes_mod.SYNTHETIC_MARK
    assert len(inner) == 2
    assert len([line for line in inner if mark in line]) == 1
    for line in inner:
        if "测试探针" in line:
            assert line.endswith(mark)
        else:
            assert mark not in line


# ── 10. heart_step 接线 ───────────────────────────────────────────────
def test_heart_step_advances_phase_across_ticks():
    first = build_signals(
        {"events": [{"type": "critique", "text": "难听死了", "ts": 1000.0,
                     "origin": "user_text"}]}, {}, {}, 1000.0)
    heart, frame = heart_step(None, first, now=1000.0)
    assert frame["dominant"]["phase"] == "spark"  # 本拍新生，先留在 spark

    second = build_signals({}, {}, {}, 1060.0)
    heart, frame = heart_step(heart, second, now=1060.0)
    assert heart["episodes"][0]["phase"] == "flare"
    assert frame["dominant"]["phase"] == "flare"
    assert frame["blend"][0]["phase"] == "flare"
    assert any(line.startswith("阶段：") for line in frame["inner"])

    # 拍与拍之间不改入参副本：同一份 state 再跑一遍结果一致
    replay = heart_step(copy.deepcopy(heart), second, now=1060.0)[0]
    assert replay["episodes"][0]["phase"] == heart["episodes"][0]["phase"]
