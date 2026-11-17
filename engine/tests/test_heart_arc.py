# -*- coding: utf-8 -*-
"""H11 冲突弧线单测：回应分类 / 更新规则 / 动量惯性 / 转移条件 / 不理你 / 连锁作废。

覆盖 PLAN 5 H11：

1. ``classify_reply`` 八类：真诚道歉 / 敷衍道歉 / 解释对得上 / 解释对不上 /
   反击 / 哄 / 不回 / 转移话题（含 judge 的 L4 与 evidence_match）；
2. ``update`` 的规则表：道歉大降、敷衍可反升（敏感性格）、反击大升、哄看面子；
3. momentum 有惯性；踩到生气点时直接反转（不走加权）；
4. ``advance`` 读 arc：momentum < 0 才能进 softening；反击让 anger 转 hurt；
5. ``stage_name`` 由张力给阶段；」不理你」看张力 + holding/ruminating + silence 行为；
6. H10 复审遗留：同一串多拍的一拍作废，后面的拍连锁作废并写 inner。

全部只在内存里跑纯函数 / ``choice_tick``，不连宿主、不放歌、不发消息。
"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for _p in (_PLUGIN, _ENGINE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine import choice  # noqa: E402
from engine.heart import arc  # noqa: E402
from engine.heart import episodes as episodes_mod  # noqa: E402
from engine.heart import repertoire  # noqa: E402
from engine.heart import schema  # noqa: E402

NEUTRAL = {"grudge": 0.5, "security": 0.5, "pride": 0.5,
           "expressive": 0.5, "volatility": 0.5, "clingy": 0.5}


def _arc(**overrides):
    data = {"tension": 0.5, "momentum": 0.4, "pride": 0.4, "need": 0.3,
            "opened_at": 900.0}
    data.update(overrides)
    return data


def _ep(**overrides):
    item = {
        "id": "ep1", "emotion": "anger", "cause": "他说的和看到的对不上",
        "target": "owner", "kind": "emotional", "intensity": 0.6,
        "peak": 0.8, "phase": "ruminating", "born_at": 900.0,
        "last_fed_at": 900.0, "phase_since": 900.0,
        "half_life_s": 3600.0, "synthetic": False,
    }
    item.update(overrides)
    return item


def _heart(*episodes, arc_state=None):
    data = {"episodes": list(episodes), "last_step_at": 900.0}
    if arc_state is not None:
        data["arc"] = arc_state
    return schema.normalize_heart(data)


# ── 1. 分类 ──────────────────────────────────────────────────────────
def test_classify_reply_eight_kinds():
    assert arc.classify_reply("对不起，我不该骗你说加班") == "sincere_apology"
    assert arc.classify_reply("好啦好啦对不起") == "perfunctory_apology"
    assert arc.classify_reply("我当时在等编译，看了两分钟",
                              {"evidence_match": "match"}) == "explain_match"
    assert arc.classify_reply("我一直在等编译",
                              {"evidence_match": "mismatch"}) == "explain_mismatch"
    assert arc.classify_reply("你烦不烦，别管我") == "counterattack"
    assert arc.classify_reply("别生气了，抱抱") == "coax"
    assert arc.classify_reply("") == "ignore"
    assert arc.classify_reply("楼下新开了家水果店") == "deflect"


def test_classify_uses_judge_labels_when_given():
    item = {"text": "你爱怎样怎样", "labels": [{"label": "anger", "intensity": 0.8}]}
    assert arc.classify_reply(item) == "counterattack"


def test_apology_specificity_decides_sincere_or_perfunctory():
    # 短、只有口头禅 → 敷衍；说清了「错在哪」→ 真诚。
    assert arc.classify_reply("对不起") == "perfunctory_apology"
    assert arc.classify_reply("抱歉，是我没考虑到你的感受") == "sincere_apology"


def test_coax_is_not_counterattack_even_though_it_mentions_anger():
    # 「别生气」会命中 anger 词，但这是哄；不能判成反击。
    assert arc.classify_reply("别生气了") == "coax"


# ── 2. 规则表 ────────────────────────────────────────────────────────
def test_sincere_apology_drops_tension_and_turns_momentum_negative():
    out = arc.update(_arc(tension=0.3, momentum=0.4), "sincere_apology",
                     NEUTRAL, 1000.0)
    assert out["tension"] == 0.0
    assert out["momentum"] < 0.0
    assert out["opened_at"] == 0.0          # 张力归零 + 降温 → 这段冲突过去了


def test_counterattack_raises_tension_and_momentum():
    out = arc.update(_arc(tension=0.4, momentum=0.1), "counterattack",
                     NEUTRAL, 1000.0)
    assert out["tension"] > 0.4
    assert out["momentum"] > 0.0
    assert out["pride"] > 0.4


def test_perfunctory_apology_can_rise_for_sensitive_traits():
    sensitive = dict(NEUTRAL, security=0.0)
    calm = dict(NEUTRAL, security=1.0)
    secure_out = arc.update(_arc(tension=0.5), "perfunctory_apology", calm, 1000.0)
    sensitive_out = arc.update(_arc(tension=0.5), "perfunctory_apology",
                               sensitive, 1000.0)
    assert sensitive_out["tension"] > 0.5
    assert secure_out["tension"] < 0.5


def test_coax_less_effective_with_high_pride():
    low = arc.update(_arc(tension=0.6), "coax", dict(NEUTRAL, pride=0.0), 1000.0)
    high = arc.update(_arc(tension=0.6), "coax", dict(NEUTRAL, pride=1.0), 1000.0)
    assert low["tension"] < high["tension"]


def test_update_does_not_mutate_input():
    before = _arc()
    snapshot = dict(before)
    arc.update(before, "counterattack", NEUTRAL, 1000.0)
    assert before == snapshot


# ── 3. 动量惯性 / 踩生气点反转 ───────────────────────────────────────
def test_momentum_has_inertia():
    # 已经很热的时候，一句哄不会立刻熄火：动量仍为正。
    out = arc.update(_arc(momentum=1.0), "coax", NEUTRAL, 1000.0)
    assert out["momentum"] > 0.0


def test_anger_point_reverses_momentum_directly():
    cold = _arc(momentum=-0.6)
    out = arc.update(cold, "sincere_apology", NEUTRAL, 1000.0,
                     anger_point_hit=True)
    assert out["momentum"] >= arc.ANGER_REVERSAL_FLOOR


def test_hits_anger_point_is_not_the_legacy_appeasement_signal():
    assert arc.hits_anger_point("随便你，爱怎样怎样")
    assert not arc.hits_anger_point("对不起，我不该骗你")   # 这是在服软，不是踩点


# ── 4. 转移条件读 arc ────────────────────────────────────────────────
def test_softening_needs_negative_momentum():
    episode = _heart(_ep(intensity=0.3))["episodes"][0]
    warm = episodes_mod._options(episode, {"arc": {"momentum": 0.5}},
                                 NEUTRAL, 2000.0, 1.0)
    cool = episodes_mod._options(episode, {"arc": {"momentum": -0.4}},
                                 NEUTRAL, 2000.0, 1.0)
    assert "softening" not in [name for name, _w, _r in warm]
    assert "softening" in [name for name, _w, _r in cool]


def test_counterattack_turns_anger_into_hurt():
    heart = _heart(_ep(phase="flare"))
    inner = episodes_mod.advance(
        heart,
        {"arc": {"last_reply_kind": "counterattack", "updated_at": 2000.0}},
        NEUTRAL, 2000.0, schema.rng_for(2000))
    assert heart["episodes"][0]["emotion"] == "hurt"
    assert any("转成委屈" in line for line in inner)


def test_counterattack_does_not_rewrite_later_anger():
    """反击标签只在那一拍生效：之后新起的 anger 不会被旧标签持续改写。"""
    heart = _heart(_ep(id="ep_old", emotion="hurt", phase="flare"))
    heart["episodes"].append(schema.normalize_episode(_ep(
        id="ep_new", born_at=1500.0, last_fed_at=1500.0, phase_since=1500.0)))
    episodes_mod.advance(
        heart,
        {"arc": {"last_reply_kind": "counterattack", "updated_at": 1200.0}},
        NEUTRAL, 2000.0, schema.rng_for(2000))
    new = [ep for ep in heart["episodes"] if ep["id"] == "ep_new"][0]
    assert new["emotion"] == "anger"


# ── 5. 阶段名 / 不理你 ───────────────────────────────────────────────
def test_stage_name_follows_tension():
    from engine import followup_ladder as ladder
    assert arc.stage_name({"tension": 0.0}) == ladder.STAGE_PATIENCE
    assert arc.stage_name({"tension": 0.2}) == ladder.STAGE_IMPATIENT
    assert arc.stage_name({"tension": 0.4}) == ladder.STAGE_ANGRY
    assert arc.stage_name({"tension": 0.6}) == ladder.STAGE_WRONGED
    assert arc.stage_name({"tension": 0.8}) == ladder.STAGE_SILENT


def test_should_stay_silent_needs_three_structural_conditions():
    holding = {"phase": "holding", "emotion": "anger"}
    silence = {"family": "silence"}
    assert arc.should_stay_silent({"tension": 0.9}, holding, silence) is True
    assert arc.should_stay_silent({"tension": 0.3}, holding, silence) is False
    assert arc.should_stay_silent(
        {"tension": 0.9}, {"phase": "flare"}, silence) is False
    assert arc.should_stay_silent(
        {"tension": 0.9}, holding, {"family": "speak"}) is False


# ── 6. 多拍连锁作废（H10 复审遗留）──────────────────────────────────
def _beat(index, due_at, created_at=990.0):
    return {
        "id": "burst:ep1:%d" % index, "shape_id": "burst", "index": index,
        "total": 3, "instruction": "补第 %d 拍" % index,
        "episode_id": "ep1", "synthetic": False, "outward": True,
        "behavior": dict(repertoire.BEHAVIORS["joy.share"]),
        "strength": 0.8, "reason": "话还没说完",
        "created_at": created_at, "due_at": due_at,
    }


def _choice_state(beats):
    return {"tier": "mid", "heart": {
        "episodes": [{
            "id": "ep1", "emotion": "joy", "phase": "flare", "intensity": 0.7,
            "peak": 0.7, "born_at": 900.0, "last_fed_at": 900.0,
            "phase_since": 900.0, "half_life_s": 86400.0, "synthetic": False,
        }],
        "last_step_at": 900.0,
        "beats": beats,
    }}


def _beat_actions(result):
    return [a for a in result.get("actions") or []
            if isinstance(a.get("heart"), dict)
            and isinstance(a["heart"].get("beat"), dict)]


def test_voided_beat_chain_voids_following_beats():
    result = choice.choice_tick(
        _choice_state([_beat(2, 1000.0), _beat(3, 1012.0)]),
        {"events": [{"type": "user_return", "ts": 1003.0}],
         "at_computer": True, "user_active": True, "heart_beat_due": True},
        now=1005.0)
    assert _beat_actions(result) == []
    assert result["state"]["heart"]["beats"] == []
    assert any("同一串后面" in line and "1 拍" in line
               for line in result["heart_frame"]["inner"])


def test_normal_beat_emission_keeps_following_beats():
    result = choice.choice_tick(
        _choice_state([_beat(2, 1000.0), _beat(3, 1012.0)]),
        {"events": [], "at_computer": True, "user_active": True,
         "heart_beat_due": True},
        now=1005.0)
    assert [a["heart"]["beat"]["index"] for a in _beat_actions(result)] == [2]
    assert [b["index"] for b in result["state"]["heart"]["beats"]] == [3]
    assert not any("同一串后面" in line
                   for line in result["heart_frame"]["inner"])
