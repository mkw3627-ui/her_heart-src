# -*- coding: utf-8 -*-
"""H12 护栏单测：冷战上限 / 一键和好 / 强度档门 / 两条观察的结构修法。

覆盖 PLAN 5 H12：

1. ``episodes.enforce_cold_limit``：负面片段超过 ``heart.max_cold_hours``（默认 12）
   → 强制 softening，inner 写清原因；没到上限不动；开心片段不适用；0 = 不启用；
2. 求和：真实 ``user_text`` 命中求和标记 → 张力归零、动量到下限、片段转 softening；
   合成 / 探针输入不触发；和好后 softening 不会被随机转回 flare；
3. ``owner_state=working`` 且 ``evidence_match=match`` → 不生成 anger（其它组合照旧）；
4. 观察①：每拍墙钟不再升温，只有真的追问发出时才记一次（choice 落地）；
5. 观察②：真诚道歉 + 动量转负 → 主导片段不必等「淡掉一半」就能松动，
   道歉后的几拍不再抽到 silence 家族；
6. 新入口 ``her_heart_reconcile``：plugin.toml 有登记、只写 ``state["heart"]``。

全部只在内存里跑纯函数 / ``choice_tick``，不连宿主、不放歌、不发消息。
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for _p in (_PLUGIN, _ENGINE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine import choice  # noqa: E402
from engine.heart import arc  # noqa: E402
from engine.heart import episodes as episodes_mod  # noqa: E402
from engine.heart import schema  # noqa: E402
from engine.heart import step as step_mod  # noqa: E402
from engine.heart import traits as traits_mod  # noqa: E402

NEUTRAL = {"grudge": 0.5, "security": 0.5, "pride": 0.5,
           "expressive": 0.5, "volatility": 0.5, "clingy": 0.5}
T0 = 1800000000.0


def _ep(phase="holding", **overrides):
    item = {
        "id": "ep1", "emotion": "anger", "cause": "他骗我", "target": "owner",
        "kind": "emotional", "intensity": 0.8, "peak": 0.8, "phase": phase,
        "born_at": T0 - 600.0, "last_fed_at": T0 - 600.0,
        "phase_since": T0 - 600.0, "half_life_s": 86400.0, "synthetic": False,
    }
    item.update(overrides)
    return item


def _heart(*episodes, arc_state=None):
    data = {"episodes": list(episodes), "last_step_at": T0 - 60.0}
    if arc_state is not None:
        data["arc"] = arc_state
    return schema.normalize_heart(data)


def _apology_arc(**overrides):
    data = {"tension": 0.6, "momentum": -0.4, "pride": 0.5, "need": 0.3,
            "last_reply_kind": "sincere_apology", "updated_at": T0,
            "opened_at": T0 - 900.0}
    data.update(overrides)
    return data


# ── 1. 冷战上限 ──────────────────────────────────────────────────────
def test_cold_limit_forces_softening_after_max_hours():
    # phase_since=now → 本拍不再自然转移；born_at 已经冷了 13 小时。
    ep = _ep(phase="holding", born_at=T0 - 13 * 3600.0,
             last_fed_at=T0 - 13 * 3600.0, phase_since=T0)
    heart = _heart(ep)
    new, frame = step_mod.heart_step(
        heart, {"config": {"max_cold_hours": 12}}, now=T0)
    assert new["episodes"][0]["phase"] == "softening"
    assert any("冷战上限" in line and "12.0" in line for line in frame["inner"])


def test_cold_limit_not_reached_keeps_phase():
    ep = _ep(phase="holding", born_at=T0 - 11 * 3600.0,
             last_fed_at=T0 - 11 * 3600.0, phase_since=T0)
    new, frame = step_mod.heart_step(
        _heart(ep), {"config": {"max_cold_hours": 12}}, now=T0)
    assert new["episodes"][0]["phase"] == "holding"
    assert not any("冷战上限" in line for line in frame["inner"])


def test_cold_limit_default_and_config_parsing():
    assert traits_mod.max_cold_hours({}) == 12.0
    assert traits_mod.max_cold_hours({"max_cold_hours": 3}) == 3.0
    assert traits_mod.max_cold_hours({"max_cold_hours": "bad"}) == 12.0
    assert traits_mod.max_cold_hours({"max_cold_hours": 0}) == 0.0


def test_cold_limit_skips_joy_and_already_soft():
    joy = _ep(id="joy1", emotion="joy", phase="flare", phase_since=T0)
    soft = _ep(id="soft1", phase="softening", phase_since=T0)
    new, frame = step_mod.heart_step(
        _heart(joy, soft), {"config": {"max_cold_hours": 12}}, now=T0)
    phases = {ep["id"]: ep["phase"] for ep in new["episodes"]}
    assert phases["joy1"] == "flare"
    assert phases["soft1"] == "softening"
    assert not any("冷战上限" in line for line in frame["inner"])


def test_cold_limit_disabled_by_zero():
    ep = _ep(phase="holding", phase_since=T0)
    inner = episodes_mod.enforce_cold_limit(_heart(ep), 0.0, T0)
    assert inner == []
    assert _heart(ep)["episodes"][0]["phase"] == "holding"


# ── 2. 和好 ──────────────────────────────────────────────────────────
def test_reconcile_text_closes_arc_and_softens():
    heart = _heart(_ep(phase="holding"), arc_state={
        "tension": 0.9, "momentum": 0.5, "pride": 0.6, "need": 0.5,
        "opened_at": T0 - 900.0})
    sig = {"user_texts": [{"origin": "user_text",
                           "text": "别生气了好不好", "ts": T0}], "config": {}}
    new, frame = step_mod.heart_step(heart, sig, now=T0)
    assert new["arc"]["tension"] == 0.0
    assert new["arc"]["momentum"] == arc.RECONCILE_MOMENTUM
    assert new["arc"]["last_reply_kind"] == arc.RECONCILE_KIND
    assert new["arc"]["opened_at"] == 0.0
    assert new["episodes"][0]["phase"] == "softening"
    assert any("和好" in line for line in frame["inner"])


def test_reconcile_text_ignores_synthetic_and_probe():
    for origin, synthetic in (("probe", True), ("user_text", True)):
        heart = _heart(_ep(phase="holding", phase_since=T0), arc_state={
            "tension": 0.9, "momentum": 0.5, "opened_at": T0 - 900.0})
        sig = {"user_texts": [{"origin": origin, "synthetic": synthetic,
                               "text": "别生气了好不好", "ts": T0}], "config": {}}
        new, frame = step_mod.heart_step(heart, sig, now=T0)
        assert new["arc"]["tension"] == 0.9
        assert new["arc"]["last_reply_kind"] == ""
        assert new["episodes"][0]["phase"] == "holding"
        assert not any("和好" in line for line in frame["inner"])


def test_reconciled_episode_does_not_flare_back():
    heart = _heart(_ep(phase="softening", phase_since=T0), arc_state={
        "tension": 0.0, "momentum": arc.RECONCILE_MOMENTUM, "pride": 0.5,
        "need": 0.3, "last_reply_kind": arc.RECONCILE_KIND,
        "updated_at": T0, "opened_at": 0.0})
    for i in range(1, 6):
        heart, _frame = step_mod.heart_step(
            heart, {"config": {}, "at_computer": True, "user_active": False},
            now=T0 + 60 * i)
        assert heart["episodes"][0]["phase"] == "softening"


def test_reconcile_kind_is_not_a_classification():
    assert arc.RECONCILE_KIND not in arc.KINDS
    assert len(arc.KINDS) == 8
    assert arc.classify_reply("别生气了好不好") == "coax"


# ── 3. 强度档门 ──────────────────────────────────────────────────────
def test_working_plus_match_generates_no_anger():
    new, frame = step_mod.heart_step(
        _heart(), {"owner_state": "working", "evidence_match": "match",
                   "config": {}}, now=T0)
    assert not any(ep["emotion"] == "anger" for ep in new["episodes"])
    assert any("强度档门" in line for line in frame["inner"])


def test_working_plus_mismatch_still_generates_anger():
    new, _frame = step_mod.heart_step(
        _heart(), {"owner_state": "working", "evidence_match": "mismatch",
                   "config": {}}, now=T0)
    assert any(ep["emotion"] == "anger" for ep in new["episodes"])


def test_non_working_plus_mismatch_still_generates_anger():
    new, _frame = step_mod.heart_step(
        _heart(), {"owner_state": "home", "evidence_match": "mismatch",
                   "config": {}}, now=T0)
    assert any(ep["emotion"] == "anger" for ep in new["episodes"])


# ── 4. 观察①：升温跟着追问节拍走 ─────────────────────────────────────
def _pending_state(now, next_at):
    return choice._normalize_state({
        "tick": 1, "affection": 0.75,
        "pending_asks": {"music.practice": {
            "asked_at": now - 600.0, "count": 1, "follow_up_count": 1,
            "next_at": next_at, "stage": "angry", "topic": "练歌",
            "ask_text": "要不要一起练一会儿歌？"}},
        "heart": {"arc": {"tension": 0.4, "momentum": 0.1, "pride": 0.4,
                          "need": 0.3, "opened_at": now - 1200.0},
                  "last_step_at": now - 60.0},
    })


def _perc(now, **kw):
    events = kw.pop("events", None)
    if events is None:
        stamp = kw.pop("ts", now)
        events = [{"type": "music_sing_request", "ts": stamp}]
    data = {"user_active": True, "user_busy": False, "quiet_hours": False,
            "mood": (0.0, 0.5), "events": events,
            "at_computer": True, "gap_seconds": 10.0}
    data.update(kw)
    return data


def test_quiet_tick_no_longer_heats_arc():
    now = 5000000.0
    state = _pending_state(now, next_at=now + 4000.0)
    out = choice.choice_tick(
        state, _perc(now, events=[], user_active=False), now=now + 60.0)
    assert out["state"]["heart"]["arc"]["tension"] == 0.4


def test_follow_up_ask_records_one_heat():
    now = 5000000.0
    out = choice.choice_tick(
        _pending_state(now, next_at=now - 1.0), _perc(now), now=now)
    assert out["state"]["heart"]["arc"]["tension"] == 0.42
    assert any("追问没回" in line for line in out["heart_frame"]["inner"])


def test_first_ask_does_not_record_heat():
    now = 5000000.0
    state = choice._normalize_state({"tick": 1, "affection": 0.75, "heart": {
        "arc": {"tension": 0.4, "momentum": 0.1, "opened_at": now - 1200.0},
        "last_step_at": now - 60.0}})
    out = choice.choice_tick(state, _perc(now), now=now)
    assert any(a.get("action") == "music.practice" and a.get("type") == "ask"
               for a in out["actions"])
    assert out["state"]["heart"]["arc"]["tension"] == 0.4


def test_consecutive_follow_ups_heat_on_real_ladder():
    """AUDIT H12 §7-2：用真实 next_at 推进的连续追问，每次只记一次升温。

    不手动清 ``pending_asks``：每拍发出追问后，从返回的 state 里读下一次
    ``next_at`` 再推进。``ASK_MAX_ASKS=2`` 是既有规则（问满两次这轮就结束），
    所以同一轮里只能有一次追问升温；第二轮由主人之后**新说的一句话**按既有
    重开规则自然发起（``asks_closed`` 时间戳更早才重开），仍然不用手动清挂起。
    """
    now = 5000000.0
    state = _pending_state(now, next_at=now - 1.0)
    step = choice.ladder_mod.ladder_interval_minutes(0) * 60.0 \
        if choice.ladder_mod is not None else 600.0

    # 第一轮：真实 next_at 到点 → 追问一次、记一次升温，随后按 max_asks 收尾。
    out = choice.choice_tick(state, _perc(now), now=now)
    state = out["state"]
    assert any(a.get("action") == "music.practice" and a.get("type") == "ask"
               for a in out["actions"]), out["actions"]
    assert any("追问没回" in line for line in out["heart_frame"]["inner"])
    assert state["heart"]["arc"]["tension"] == 0.42
    assert state["pending_asks"].get("music.practice") is None
    closed = state.get("asks_closed") or {}
    assert closed.get("music.practice", {}).get("reason") == "max_asks"

    # 主人 2.5 分钟后真说了一句（新事件、时间戳更晚）→ 按既有规则重开一轮。
    reopen_at = now + 150.0
    out = choice.choice_tick(state, _perc(reopen_at, ts=reopen_at), now=reopen_at)
    state = out["state"]
    assert any(a.get("action") == "music.practice" and a.get("type") == "ask"
               for a in out["actions"]), out["actions"]
    assert state["heart"]["arc"]["tension"] == 0.42  # 首次问句不再升温
    pending = state["pending_asks"].get("music.practice") or {}
    nxt = float(pending.get("next_at") or 0.0)
    assert nxt == reopen_at + step

    # 第二轮：走到真实的 next_at → 再追问一次，仍然只记一次升温。
    out = choice.choice_tick(state, _perc(nxt), now=nxt)
    state = out["state"]
    assert any(a.get("action") == "music.practice" and a.get("type") == "ask"
               for a in out["actions"]), out["actions"]
    assert any("追问没回" in line for line in out["heart_frame"]["inner"])
    assert state["heart"]["arc"]["tension"] == 0.44
    assert state["pending_asks"].get("music.practice") is None


# ── 5. 观察②：道歉后松动 ─────────────────────────────────────────────
def test_apology_forces_softening_on_its_own_tick():
    ep = _ep(phase="holding", intensity=0.9, peak=0.9, born_at=T0 - 600.0)
    heart = {"episodes": [ep]}
    inner = episodes_mod.advance(
        heart, {"arc": _apology_arc()}, NEUTRAL, T0, schema.rng_for(int(T0)))
    assert ep["phase"] == "softening"
    assert any("真诚道歉" in line and "动量已经转负" in line for line in inner)
    # 动量没转负 → 不松口，仍走原来的阶段转移。
    up = _ep(phase="holding", intensity=0.9, peak=0.9, born_at=T0 - 600.0)
    episodes_mod.advance(
        {"episodes": [up]}, {"arc": _apology_arc(momentum=0.3)}, NEUTRAL, T0,
        schema.rng_for(int(T0)))
    assert up["phase"] != "softening"


def test_apology_keeps_softening_from_flaring():
    ep = _ep(phase="softening", intensity=0.9, peak=0.9)
    options = episodes_mod._options(
        ep, {"arc": _apology_arc()}, NEUTRAL, T0)
    assert "flare" not in {item[0] for item in options}


def test_silence_family_disappears_after_sincere_apology():
    heart = _heart(_ep(phase="holding", intensity=0.9, peak=0.9), arc_state={
        "tension": 0.7, "momentum": 0.5, "pride": 0.5, "need": 0.4,
        "opened_at": T0 - 900.0})
    sig = {"user_texts": [{"origin": "user_text",
                           "text": "对不起，我不该骗你说加班，是我的错",
                           "ts": T0}], "config": {}}
    heart, _frame = step_mod.heart_step(heart, sig, now=T0)
    families = []
    for i in range(1, 7):
        heart, frame = step_mod.heart_step(
            heart, {"config": {}, "at_computer": True, "user_active": True},
            now=T0 + 60 * i)
        families.append(str((frame.get("behavior") or {}).get("family") or ""))
    assert "silence" not in families


# ── 6. 新入口 ────────────────────────────────────────────────────────
def _plugin_class():
    from test_heart_host_wiring import _plugin_class as loader
    return loader()


def test_reconcile_entry_registered_in_plugin_toml():
    with open(os.path.join(_PLUGIN, "plugin.toml"), "r", encoding="utf-8") as handle:
        text = handle.read()
    assert 'id = "her_heart_reconcile"' in text
    assert "her_heart_reconcile" in open(
        os.path.join(_PLUGIN, "__init__.py"), "r", encoding="utf-8").read()
    assert _plugin_class().her_heart_reconcile is not None


def test_reconcile_entry_changes_only_heart(tmp_path):
    cls = _plugin_class()
    obj = object.__new__(cls)
    obj._lock = threading.RLock()
    obj._state = {
        "tick": 7, "affection": 0.42, "doubts": [{"id": "d1"}],
        "heart": {
            "arc": {"tension": 0.8, "momentum": 0.4, "pride": 0.6,
                    "need": 0.5, "opened_at": T0 - 600.0},
            "episodes": [_ep(phase="holding", born_at=1.0, last_fed_at=1.0,
                             phase_since=1.0)],
            "last_step_at": T0 - 60.0,
        },
    }
    state_file = tmp_path / "state.json"
    obj._state_file = state_file
    before_rest = copy.deepcopy({k: v for k, v in obj._state.items() if k != "heart"})
    result = asyncio.run(obj.her_heart_reconcile())
    result = getattr(result, "value", result)
    assert result["ok"] is True
    assert result["actions"] == [] and result["outward"] == []
    assert result["arc"]["tension"] == 0.0
    assert result["arc"]["momentum"] == arc.RECONCILE_MOMENTUM
    assert "softening" in " ".join(result["softened"])
    after = json.loads(state_file.read_text(encoding="utf-8"))
    assert {k: v for k, v in after.items() if k != "heart"} == before_rest
    assert after["heart"]["episodes"][0]["phase"] == "softening"
    assert after["heart"]["arc"]["last_reply_kind"] == arc.RECONCILE_KIND
