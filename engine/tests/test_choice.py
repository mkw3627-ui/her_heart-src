# -*- coding: utf-8 -*-
"""选着引擎确定性单测：python -m pytest engine/tests -q

覆盖任务书 a~f，另加确定性、冷却、白名单三项守卫。
全部用固定 now 值，不依赖真实时间。
"""

import json
import os
import sys

import pytest

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from choice import (  # noqa: E402
    ASK_BACKOFF_BASE,
    ASK_BACKOFF_MAX,
    COOLDOWN_BY_FAMILY,
    SPEECH_REFLECTION_GAP,
    choice_tick,
)


def perc(**overrides):
    base = {
        "user_active": True,
        "user_busy": False,
        "quiet_hours": False,
        "mood": None,
        "events": [],
    }
    base.update(overrides)
    return base


def ev(event_type, text="", ts=1000.0, **extra):
    item = {"type": event_type, "text": text, "ts": ts}
    item.update(extra)
    return item


def types_of(result):
    return [action["type"] for action in result["actions"]]


def actions_of(result):
    return [action["action"] for action in result["actions"]]


# H07 起心层会按情绪追加自己的动作（speak.heart / mood.heart）。下面这些老用例
# 断言的是「旧引擎的动作清单逐字不变」，所以只看心层之外的动作；心层行为本身
# 由 test_heart_repertoire.py 覆盖。
HEART_ACTIONS = ("speak.heart", "mood.heart")


def legacy_actions_of(result):
    return [a["action"] for a in result["actions"] if a["action"] not in HEART_ACTIONS]


def legacy_types_of(result):
    return [a["type"] for a in result["actions"] if a["action"] not in HEART_ACTIONS]


# ── a) mid 档：放歌按主人信任默认 do，唱歌先问，暗地动作直接做 ──
# 2026-11-11 主人明确「放歌不要问、非常相信」；但唱歌（music.practice，出声）
# 改回「先问、真实手打同意才唱」。user_return 只是活跃信号，不再触发任何动作；
# praise / idle 才是这一拍的议程。
def test_mid_daily_does_visible_and_hidden():
    out = choice_tick(
        {"tier": "mid"},
        perc(events=[ev("user_return"), ev("praise", "唱得真好"), ev("idle", "安静")]),
        now=1000.0,
    )
    assert legacy_actions_of(out) == ["music.practice", "memory.organize"]
    # 2026-11-11 主人改规矩：唱歌先问（music.practice → ask）；暗地整理仍直接 do。
    assert legacy_types_of(out) == ["ask", "do"]
    # 心层追加的动作只能是它自己的两类（不篡改旧引擎的排序与类型）。
    assert set(actions_of(out)) - set(legacy_actions_of(out)) <= set(HEART_ACTIONS)
    # 唱歌那一条是 ask，不再未经同意就开口唱。
    assert [a["action"] for a in out["actions"] if a["type"] == "ask"] == ["music.practice"]


# ── b) 红线任何档位必 ask、从不 do（白名单也不例外）──
@pytest.mark.parametrize("tier", ["low", "mid", "high"])
@pytest.mark.parametrize("whitelist", [[], ["cost.purchase", "file.delete"]])
def test_redline_always_asks_never_does(tier, whitelist):
    out = choice_tick(
        {"tier": tier, "whitelist": whitelist},
        perc(events=[ev("payment_request"), ev("delete_request")]),
        now=1000.0,
    )
    assert len(out["actions"]) == 2          # 两条红线各自 ask；D7 起每 tick 允许 3 条 ask
    assert types_of(out) == ["ask", "ask"]
    assert all(a["redline"] is True for a in out["actions"])
    assert "do" not in types_of(out)


# ── c) low 档非红线动作全部只出 log ──
def test_low_tier_logs_only():
    out = choice_tick(
        {"tier": "low"},
        perc(events=[ev("user_greet", "在吗"), ev("idle", "安静")]),
        now=1000.0,
    )
    assert legacy_actions_of(out) == ["speak.greet", "memory.organize"]
    assert legacy_types_of(out) == ["log", "log"]


# ── d) busy / quiet → deferred 落库；时机转好 → 恢复执行 ──
def test_busy_defers_then_resumes():
    events = [ev("critique", "上次副歌唱砸了")]
    first = choice_tick({"tier": "mid"}, perc(user_busy=True, events=events), now=1000.0)
    assert first["actions"] == []
    pending = [i for i in first["state"]["intents"] if i["action"] == "music.practice"]
    assert len(pending) == 1
    assert pending[0]["status"] == "deferred"

    second = choice_tick(first["state"], perc(events=[]), now=1030.0)
    assert actions_of(second) == ["music.practice"]
    # 2026-11-11 主人改规矩：唱歌先问（时机恢复后也是先问一句，不再直接开唱）。
    assert types_of(second) == ["ask"]


def test_quiet_hours_defers_visible_but_keeps_hidden_bookkeeping():
    # D2（2026-11-11）：安静时段只压会打扰主人的动作；暗地整理照做，
    # 放歌问句仍然延后（半夜不先问一嘴「要不要放歌」）。
    events = [ev("idle"), ev("music_request")]
    first = choice_tick({"tier": "mid"}, perc(quiet_hours=True, events=events), now=1000.0)
    assert actions_of(first) == ["memory.organize"]
    assert types_of(first) == ["do"]
    assert [i["status"] for i in first["state"]["intents"]
            if i["action"] == "music.play"] == ["deferred"]

    second = choice_tick(first["state"], perc(events=[]), now=1100.0)
    assert actions_of(second) == ["music.play"]
    # 安静时段过去后直接放（主人已明确授权放歌），不再先问一句。
    assert types_of(second) == ["do"]


# ── e) 被拒行为降级：reject 后同类先 ask，被接受后恢复 do ──
# 用非明面的 speak.greet 验降级本身（明面动作本来就一律 ask，看不出降级）。
def test_rejected_action_degrades_to_ask():
    events = [ev("user_greet", "在吗")]  # → speak.greet，mid 档日常动作，正常是 do

    baseline = choice_tick({"tier": "mid"}, perc(events=events), now=1000.0)
    assert legacy_types_of(baseline) == ["do"]

    once = choice_tick({"tier": "mid", "rejects": {"speak.greet": 1}}, perc(events=events), now=2000.0)
    assert legacy_types_of(once) == ["ask"]

    twice = choice_tick({"tier": "mid", "rejects": {"speak.greet": 2}}, perc(events=events), now=3000.0)
    assert legacy_types_of(twice) == ["ask"]  # 再拒保持 ask，不会消失

    accepted = choice_tick({"tier": "mid", "rejects": {}}, perc(events=events), now=4000.0)
    assert legacy_types_of(accepted) == ["do"]  # 宿主接受后清空 rejects → 恢复正常


# ── f) 心境改变候选强度排序 ──
def test_mood_changes_ranking():
    events = [ev("praise"), ev("idle")]  # music.practice 0.60 / memory.organize 0.40

    neutral = choice_tick({"tier": "mid"}, perc(events=events), now=1000.0)
    assert actions_of(neutral) == ["music.practice", "memory.organize"]

    happy = choice_tick(
        {"tier": "mid"},
        perc(events=events, mood={"valence": 0.9, "arousal": 0.8}),
        now=1000.0,
    )
    assert actions_of(happy)[0] == "music.practice"
    assert "memory.organize" not in actions_of(happy)

    sad = choice_tick(
        {"tier": "mid"},
        perc(events=events, mood={"valence": -0.9, "arousal": 0.2}),
        now=1000.0,
    )
    assert actions_of(sad)[0] == "memory.organize"
    assert "music.practice" not in actions_of(sad)


# ── 守卫 1：同输入同输出（含 id）──
def test_deterministic_for_same_input():
    state = {
        "tier": "mid",
        "ledger": {"music.practice": {"success": 2, "fail": 1}},
        "rejects": {"music.play": 1},
        "whitelist": ["speak"],
        "cooldowns": {},
    }
    perceptions = perc(events=[ev("praise"), ev("idle"), ev("music_request"), ev("user_return")])
    first = choice_tick(state, perceptions, now=1000.0)
    second = choice_tick(state, perceptions, now=1000.0)
    assert json.dumps(first, sort_keys=True, ensure_ascii=False) == json.dumps(
        second, sort_keys=True, ensure_ascii=False
    )


# ── 守卫 2：冷却期内不重复执行，冷却到期恢复 ──
# 用暗地动作 memory.organize：它不产生 ask，冷却才是唯一拦住它的东西
# （明面动作会被挂起问句一起拦住，测不出冷却本身）。
def test_cooldown_blocks_repeat_until_expiry():
    events = [ev("idle", "安静")]
    first = choice_tick({"tier": "mid"}, perc(events=events), now=1000.0)
    assert actions_of(first) == ["memory.organize"]

    cooling = choice_tick(first["state"], perc(events=events), now=1001.0)
    assert cooling["actions"] == []
    assert [i["status"] for i in cooling["state"]["intents"] if i["action"] == "memory.organize"] == ["cooling"]

    expired = choice_tick(
        cooling["state"], perc(events=events),
        now=1000.0 + COOLDOWN_BY_FAMILY["memory"] + 1,
    )
    assert actions_of(expired) == ["memory.organize"]


# ── 守卫 3：music.* 按主人授权默认 do（白名单不再是必要条件）──
def test_music_runs_without_asking_by_owner_trust():
    events = [ev("music_request", "想听歌")]  # music.play：主人已明确「放歌不要问」
    direct = choice_tick({"tier": "mid"}, perc(events=events), now=1000.0)
    assert types_of(direct) == ["do"]

    allowed = choice_tick({"tier": "mid", "whitelist": ["music"]}, perc(events=events), now=1000.0)
    assert types_of(allowed) == ["do"]  # 白名单不影响：本来就是 do


# ── 守卫 4：反馈事件闭环（reject / accept / outcome 走 events 通道）──
def test_feedback_events_update_priors():
    first = choice_tick({"tier": "mid"}, perc(events=[ev("praise")]), now=1000.0)
    rejected = choice_tick(first["state"], perc(events=[ev("reject", "music.practice")]), now=2000.0)
    assert rejected["state"]["rejects"]["music.practice"] == 1
    assert rejected["state"]["ledger"].get("music.practice", {}).get("fail", 0) == 0

    accepted = choice_tick(
        rejected["state"],
        # G5：同意必须是主人真实聊天原话（origin=user_text + evidence），合成事件不解锁。
        perc(events=[ev("accept", "music.practice", origin="user_text",
                        evidence="好呀", msg_id="m-accept")]),
        now=3000.0,
    )
    assert "music.practice" not in accepted["state"]["rejects"]

    outcome = choice_tick(accepted["state"], perc(events=[ev("outcome", "music.practice:ok")]), now=4000.0)
    assert outcome["state"]["ledger"]["music.practice"]["success"] == 1


# ── 守卫 6：问过没回应 → 挂起 + 指数退避；问满 2 次进入终态（B5）──
def test_ask_never_repeats_within_backoff():
    # 用红线 cost.purchase 验问句机制（music.* 已按主人授权默认 do，不再 ask）。
    # 2026-11-13：重问间隔改成追问阶梯（10/20/30/40 分钟），不再用 60 秒基数。
    from engine.followup_ladder import ladder_interval_minutes
    first_gap = ladder_interval_minutes(0) * 60.0
    events = [ev("payment_request")]

    first = choice_tick({"tier": "mid"}, perc(events=events), now=1000.0)
    assert types_of(first) == ["ask"]
    pending = first["state"]["pending_asks"]["cost.purchase"]
    assert pending["count"] == 1
    assert pending["next_at"] == 1000.0 + first_gap  # 问过之后先隔一个阶梯档再重问

    # 退避期内（宿主事件窗口仍会重复投递同一批事件）：一句都不许再说
    second = choice_tick(first["state"], perc(events=events),
                         now=1000.0 + first_gap - 1)
    assert second["actions"] == []

    # 退避到期才允许再问一次；这是第 2 次 → 立即进入终态，不再挂起
    third = choice_tick(second["state"], perc(events=events),
                        now=1000.0 + first_gap + 1)
    assert legacy_types_of(third) == ["ask"]
    assert "cost.purchase" not in third["state"]["pending_asks"]
    assert third["state"]["asks_closed"]["cost.purchase"]["count"] == 2

    # 终态之后，旧事件继续重复投递也绝不再问第 3 次
    fourth = choice_tick(third["state"], perc(events=events), now=50000.0)
    assert fourth["actions"] == []


def test_user_reject_ends_pending_ask():
    first = choice_tick({"tier": "mid"}, perc(events=[ev("payment_request")]), now=1000.0)
    assert types_of(first) == ["ask"]

    replied = choice_tick(
        first["state"],
        perc(events=[ev("reject", "cost.purchase", ts=1100.0)]),
        now=1100.0,
    )
    # B5：主人明确拒绝 → 立即解除挂起并记终态，不再重问。
    assert "cost.purchase" not in replied["state"]["pending_asks"]
    assert replied["state"]["asks_closed"]["cost.purchase"]["reason"] == "reject"
    assert replied["actions"] == []

    # 同一批旧事件（ts 更早）不能重新发起问话
    later = choice_tick(replied["state"], perc(events=[ev("payment_request")]), now=1200.0)
    assert later["actions"] == []


# ── 守卫 7：开口类动作至少隔一个 SPEECH_REFLECTION_GAP 才复读 ──
# user_return 是纯信号、不再触发开口；用真实的打招呼事件验复读间隔。
def test_speech_is_not_repeated_within_gap():
    events = [ev("user_greet", "在吗")]

    first = choice_tick({"tier": "mid"}, perc(events=events), now=1000.0)
    assert legacy_actions_of(first) == ["speak.greet"]

    repeated = choice_tick(first["state"], perc(events=events),
                           now=1000.0 + SPEECH_REFLECTION_GAP - 1)
    assert repeated["actions"] == []

    again = choice_tick(repeated["state"], perc(events=events),
                        now=1000.0 + SPEECH_REFLECTION_GAP + 1)
    assert legacy_actions_of(again) == ["speak.greet"]


# ── 拆闸验收：主动开口不再被「15 分钟间隔 / 日上限」压到每天 1 条 ──
def test_proactive_speech_is_not_daily_capped():
    """连续 10 拍（每 31 秒一次新招呼）都应能开口：没有 15 分钟冷却、没有日上限。

    H07 起这一拍开口的不一定是 speak.greet —— 心层可以挑一条「心里的话」
    （speak.heart）占掉这一拍的唯一出声位。这里只验「每一拍都能开口」这一结构，
    具体说哪一句由 test_heart_repertoire.py 管。
    """
    state = {"tier": "mid"}
    spoke = 0
    now = 1000.0
    for _ in range(10):
        out = choice_tick(state, perc(events=[ev("user_greet", "在吗", ts=now)]), now=now)
        if any(name.startswith("speak.") for name in actions_of(out)):
            spoke += 1
        state = out["state"]
        now += SPEECH_REFLECTION_GAP + 1
    assert spoke == 10


# ── 感知闸门：情境素材能穿过引擎变成开口候选（2026-11-11 打开）──
def test_situation_material_reaches_speak_candidate():
    situation = {
        "at": 1000.0,
        "errors": [],
        "parts": {
            "presence": {"ok": True, "state": "chatting"},
            "audio": {"ok": True, "available": True, "title": "晴天",
                      "artist": "周杰伦", "scene_kind": "music", "fresh": True},
        },
    }
    out = choice_tick({"tier": "mid"}, perc(events=[], situation=situation), now=1000.0)
    assert "speak.comment.music" in actions_of(out)
    got = [a for a in out["actions"] if a["action"] == "speak.comment.music"][0]
    assert got["reason_code"] == "L7.situation.music"
    assert got["redline"] is False

    # 同一首歌的下一拍不再复读（fresh 指纹已被消费掉由 _situation 负责；
    # 引擎这边至少要有「不重复开口」的硬约束：同素材强度不足时不再选它）。
    second = choice_tick(out["state"], perc(events=[], situation=situation), now=1010.0)
    assert [a["action"] for a in second["actions"]] == []


# ── 守卫 8：红线动作的 ask 必须带 redline 标记（出口据此强调只问不做）──
def test_redline_flag_is_marked():
    redline = choice_tick({"tier": "mid"}, perc(events=[ev("payment_request")]), now=1000.0)
    assert redline["actions"][0]["redline"] is True

    normal = choice_tick({"tier": "mid"}, perc(events=[ev("music_request")]), now=1000.0)
    assert normal["actions"][0]["redline"] is False


# ── 守卫 5：纯函数，不修改入参 ──
def test_does_not_mutate_inputs():
    state = {
        "tier": "mid",
        "ledger": {"music.practice": {"success": 1}},
        "rejects": {"music.play": 1},
        "cooldowns": {"idle": 1300.0},
        "intents": [{"action": "music.play", "status": "deferred"}],
    }
    perceptions = perc(events=[ev("reject", "music.practice"), ev("praise")])
    state_before = json.loads(json.dumps(state))
    perceptions_before = json.loads(json.dumps(perceptions))

    choice_tick(state, perceptions, now=1000.0)

    assert state == state_before
    assert perceptions == perceptions_before


# ── 守卫 9：music.* 被拒过也不再回 ask（开关即授权，2026-11-11 删尾巴）──
def test_music_after_reject_still_runs_not_ask():
    """主人拒绝过一次 ≠ 以后每次都要再点头：music.* 永远默认 do。

    低自主度档仍然只记账（这是自主度底线，不是询问），但绝不退回 ask。
    """
    events = [ev("music_request", "想听歌")]
    mid = choice_tick({"tier": "mid", "rejects": {"music.play": 3}},
                      perc(events=events), now=1000.0)
    assert actions_of(mid) == ["music.play"]
    assert types_of(mid) == ["do"]

    low = choice_tick({"tier": "low", "rejects": {"music.play": 3}},
                      perc(events=events), now=2000.0)
    assert actions_of(low) == ["music.play"]
    assert types_of(low) == ["log"]
