# -*- coding: utf-8 -*-
"""内心日志单测：每路径都写、字段齐全、失败不影响主流程。"""

import json
import os
import sys

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

import innerlog  # noqa: E402


def build(**overrides):
    kwargs = dict(
        now=1000.0,
        cycle=7,
        trigger="periodic",
        persona="示例角色",
        perceptions={
            "user_active": True,
            "user_busy": False,
            "quiet_hours": False,
            "gap_seconds": 123.4,
            "last_human_text": "我想听歌",
            "events": [{"type": "music_request", "text": "我想听歌"}],
            "event_types": ["music_request"],
            "memory_query": "我想听歌",
            "memory_hits": 4,
            "errors": [],
        },
        mood={"ok": True, "emotion": "happy", "confidence": 0.9, "mood": {"valence": 0.7, "arousal": 0.6}},
        memory={"ok": True, "query": "我想听歌", "hits": 4, "priors": {"music.play": 0.09}},
        state={
            "tick": 7,
            "pending_asks": {"music.play": {"asked_at": 1000.0, "count": 1, "next_at": 2800.0}},
            "last_speech_at": 1000.0,
            "intents": [
                {"action": "music.practice", "source": "memory:recall", "status": "desire",
                 "score": 0.5, "reason": "记忆命中"}
            ],
        },
        actions=[
            {"type": "do", "action": "music.practice", "message": None, "redline": False, "reason": "想练歌"},
            {"type": "ask", "action": "music.play", "message": "主人，我可以放一首歌吗？", "redline": False,
             "reason": "敏感动作先问"},
        ],
        delivered=[
            {"kind": "ask_voice", "action": "music.play", "ok": True,
             "receipt": {"submitted": True}},
        ],
        outlet_detail=[
            {"action": "music.play", "kind": "ask_voice", "query": "", "intent_text": "【插件内部参考】想放歌"},
        ],
        state_before={
            "pending_asks": {},
            "last_speech_at": 0.0,
        },
    )
    kwargs.update(overrides)
    return innerlog.make_record(**kwargs)


# ── 1. 每条路径都能写：append-only JSONL、UTF-8 中文可读 ──
def test_log_inner_appends_one_json_line_per_record(tmp_path):
    path = tmp_path / "inner_log.jsonl"
    assert innerlog.log_inner(path, build()) is True
    assert innerlog.log_inner(path, build(cycle=8)) is True

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["cycle"] == 7
    assert "想放歌" in lines[0]  # ensure_ascii=False，中文原样
    assert json.loads(lines[1])["cycle"] == 8


# ── 2. 写失败只返回 False，绝不抛异常影响主流程 ──
def test_log_inner_swallows_write_errors(tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("not a dir", encoding="utf-8")
    assert innerlog.log_inner(blocker / "inner_log.jsonl", build()) is False
    assert innerlog.log_inner(blocker / "inner_log.jsonl", {}) is False
    assert innerlog.log_inner(blocker / "inner_log.jsonl", None) is False


# ── 3. 字段完整：观察 / 心境 / 记忆 / 念头 / 决策 / 出口 / 退避 ──
def test_record_contains_all_inner_fields():
    record = build()
    for key in ("ts", "at", "cycle", "trigger", "persona", "note",
                "observation", "mood", "memory", "thoughts", "decision",
                "outlet", "pending_asks", "error", "links"):
        assert key in record

    obs = record["observation"]
    assert obs["last_human_text"] == "我想听歌"
    assert obs["events"][0]["type"] == "music_request"
    assert obs["gap_seconds"] == 123.4
    assert record["mood"]["emotion"] == "happy"
    assert record["memory"]["priors"] == {"music.play": 0.09}

    actions = {item["action"] for item in record["thoughts"]}
    assert {"music.practice", "music.play"} <= actions

    outlet = record["outlet"]
    assert outlet["private_note"] == "【插件内部参考】想放歌"
    assert outlet["voices"][0]["action"] == "music.play"
    assert outlet["voices"][0]["ok"] is True
    # 没有原生执行器的动作要写清沉默原因
    silent = {item["action"]: item["reason"] for item in outlet["silent"]}
    assert "练歌" in silent["music.practice"]

    assert record["pending_asks"]["added"][0]["action"] == "music.play"
    assert record["error"] == ""


# ── 4. 异常路径也写：error 字段 + 决策为空 ──
def test_error_record_is_written_with_reason():
    record = build(
        actions=[],
        delivered=[],
        outlet_detail=[],
        error="engine not ready: KeyError",
    )
    assert record["error"].startswith("engine not ready")
    assert "出错了" in record["note"]
    assert record["decision"]["action_count"] == 0


# ── 5. pending_asks 挂起 / 退避 / 解除都要能看出来 ──
def test_pending_delta_tracks_extension_and_clear():
    delta = innerlog.pending_delta(
        {"pending_asks": {"music.play": {"count": 1, "next_at": 1000.0}}},
        {"pending_asks": {"music.play": {"count": 2, "next_at": 3000.0}}},
    )
    assert delta["extended"][0]["count"] == 2
    assert delta["active_count"] == 1

    cleared = innerlog.pending_delta(
        {"pending_asks": {"music.play": {"count": 2, "next_at": 3000.0}}},
        {"pending_asks": {}},
    )
    assert cleared["cleared"][0]["action"] == "music.play"
    assert cleared["active_count"] == 0


# ── 6. 已承诺却没执行：必须写清被拦下的真实原因 ──
def test_blocked_committed_intent_has_reason():
    record = build(
        actions=[],
        delivered=[],
        outlet_detail=[],
        state={
            "tick": 7,
            "pending_asks": {"music.play": {"asked_at": 1000.0, "count": 1, "next_at": 2800.0}},
            "last_speech_at": 0.0,
            "intents": [
                {"action": "music.play", "status": "committed", "score": 0.8,
                 "source": "event:music_request", "reason": "想放歌"}
            ],
        },
    )
    blocked = record["decision"]["blocked"]
    assert blocked and blocked[0]["action"] == "music.play"
    assert "挂起" in blocked[0]["reason"]
    assert "被拦下 1 条" in record["note"]


# ── 7. log 类动作只记账，不当作开口 ──
def test_log_action_is_silent_not_spoken():
    record = build(
        actions=[{"type": "log", "action": "memory.organize", "message": "（心里记下）"}],
        delivered=[],
        outlet_detail=[],
    )
    assert record["outlet"]["silent"][0]["reason"].startswith("仅在心里记下")
    assert record["outlet"]["voices"] == []


# ── 8. quiet_tick 归因：只有活跃信号的一拍，真因如实写 ──
# 主人安静放视频 / 听歌、不聊天时，引擎的 quiet_tick 执行门会跳过动作；
# blocked 理由必须写 quiet_tick，不能再张冠李戴成「执行上限 / 已有一句开口」。
QUIET_PERCEPTIONS = {
    "user_active": True,
    "user_busy": False,
    "quiet_hours": False,
    "gap_seconds": 12.0,
    "last_human_text": "",
    "events": [{"type": "user_return", "text": ""}],
    "event_types": ["user_return"],
    "memory_query": "",
    "memory_hits": 0,
    "errors": [],
}


def test_quiet_tick_attributes_intents_to_quiet_tick():
    record = build(
        actions=[],
        delivered=[],
        outlet_detail=[],
        perceptions=QUIET_PERCEPTIONS,
        state={
            "tick": 7,
            "pending_asks": {},
            "last_speech_at": 0.0,
            "intents": [
                {"action": "speak.greet", "status": "committed", "score": 0.71},
                {"action": "music.practice", "status": "committed", "score": 0.75},
            ],
        },
    )
    blocked = {item["action"]: item["reason"] for item in record["decision"]["blocked"]}
    assert set(blocked) == {"speak.greet", "music.practice"}
    for reason in blocked.values():
        assert "没说话" in reason
        assert "执行上限" not in reason
        assert "已有一句开口" not in reason
    assert record["decision"]["quiet_tick"] is True


def test_quiet_tick_does_not_claim_material_speak():
    # P0（2026-11-11）之后 quiet_tick 不再压素材驱动的发言（speak.comment.* /
    # speak.ask.*）：它们没执行的原因是别的分支，日志不能反过来记到安静拍头上。
    record = build(
        actions=[],
        delivered=[],
        outlet_detail=[],
        perceptions=QUIET_PERCEPTIONS,
        state={
            "tick": 7,
            "pending_asks": {},
            "last_speech_at": 0.0,
            "intents": [
                {"action": "speak.comment.video", "status": "committed", "score": 0.62},
                {"action": "speak.ask.context", "status": "committed", "score": 0.36},
            ],
        },
    )
    assert record["decision"]["quiet_tick"] is True
    for item in record["decision"]["blocked"]:
        assert "没说话" not in item["reason"]


def test_quiet_tick_info_intent_is_not_misattributed():
    # 只读收集是 quiet_tick 唯一放行的家族：它没执行的原因不是 quiet_tick。
    record = build(
        actions=[],
        delivered=[],
        outlet_detail=[],
        perceptions=QUIET_PERCEPTIONS,
        state={
            "tick": 7,
            "pending_asks": {},
            "last_speech_at": 0.0,
            "intents": [{"action": "info.window.list", "status": "committed", "score": 0.9}],
        },
    )
    reason = record["decision"]["blocked"][0]["reason"]
    assert "没说话" not in reason


def test_quiet_tick_false_when_owner_said_something():
    # 主人这一拍说过话 → 不是 quiet_tick，不能用 quiet 归因。
    record = build(
        actions=[],
        delivered=[],
        outlet_detail=[],
        state={
            "tick": 8,
            "pending_asks": {},
            "last_speech_at": 0.0,
            "intents": [{"action": "speak.comment.video", "status": "committed", "score": 0.62}],
        },
    )
    assert record["decision"]["quiet_tick"] is False
    assert record["decision"]["blocked"][0]["reason"] == innerlog._CAP_REASON


# ── 8b. 主人状态门：说了「要睡了 / 在上班」被压住时，也要写真实分支 ──
# 实测 2026-11-11 10:03:48 那一拍（主人 6 小时前说过晚安、之后没再说话）：
# observation.events=[] → quiet_tick=False，真正压住 6 条候选的是 owner.sleeping，
# 旧日志却全写成「执行上限 / 已有一句开口」。这里锁定主人状态门的归因。
# 2026-11-11 复审后两道门都收窄为：素材驱动的评价（speak.comment.* / speak.ask.*）
# 照常放行，只压回应型（greet / 放歌）——归因必须跟着这个新门序走。
def test_sleeping_owner_attributes_intents():
    record = build(
        actions=[],
        delivered=[],
        outlet_detail=[],
        state={
            "owner": {"state": "sleeping"},
            "tick": 13,
            "pending_asks": {},
            "last_speech_at": 0.0,
            "intents": [
                {"action": "speak.greet", "status": "committed", "score": 0.71},
                {"action": "music.practice", "status": "committed", "score": 0.75},
                {"action": "memory.organize", "status": "committed", "score": 0.4},
                {"action": "info.window.list", "status": "committed", "score": 0.47},
            ],
        },
    )
    blocked = {item["action"]: item["reason"] for item in record["decision"]["blocked"]}
    assert "睡了" in blocked["speak.greet"]
    assert "睡了" in blocked["music.practice"]
    # 暗地记账 / 只读收集是主人睡下时引擎仍放行的两族：不能归因成「主人睡了」。
    assert "睡了" not in blocked["memory.organize"]
    assert "睡了" not in blocked["info.window.list"]
    assert record["decision"]["owner_state"] == "sleeping"


def test_sleeping_owner_releases_material_speak():
    # sleeping 门收窄后，素材驱动的评价/探问照常放行：它们没执行的原因是别的门
    # （这里没有别的门 → 落到上限口径），不能再写「主人睡了」。
    record = build(
        actions=[],
        delivered=[],
        outlet_detail=[],
        state={
            "owner": {"state": "sleeping"},
            "tick": 13,
            "pending_asks": {},
            "last_speech_at": 0.0,
            "intents": [
                {"action": "speak.comment.video", "status": "committed", "score": 0.62},
                {"action": "speak.comment.music", "status": "committed", "score": 0.67},
                {"action": "speak.ask.context", "status": "committed", "score": 0.36},
            ],
        },
    )
    for item in record["decision"]["blocked"]:
        assert "睡了" not in item["reason"]
        assert item["reason"] == innerlog._CAP_REASON


def test_working_owner_only_suppresses_small_talk():
    record = build(
        actions=[],
        delivered=[],
        outlet_detail=[],
        state={
            "owner": {"state": "working"},
            "tick": 14,
            "pending_asks": {},
            "last_speech_at": 0.0,
            "intents": [
                {"action": "speak.greet", "status": "committed", "score": 0.71},
                {"action": "music.practice", "status": "committed", "score": 0.75},
            ],
        },
    )
    blocked = {item["action"]: item["reason"] for item in record["decision"]["blocked"]}
    assert "上班" in blocked["speak.greet"]
    assert "上班" not in blocked["music.practice"]
    assert record["decision"]["owner_state"] == "working"


def test_working_owner_releases_material_speak():
    # working 门同样只压回应型说话：评价型发言不写「在上班」归因。
    record = build(
        actions=[],
        delivered=[],
        outlet_detail=[],
        state={
            "owner": {"state": "working"},
            "tick": 14,
            "pending_asks": {},
            "last_speech_at": 0.0,
            "intents": [
                {"action": "speak.comment.music", "status": "committed", "score": 0.67},
                {"action": "speak.ask.context", "status": "committed", "score": 0.36},
            ],
        },
    )
    for item in record["decision"]["blocked"]:
        assert "上班" not in item["reason"]
        assert item["reason"] == innerlog._CAP_REASON


# ── 9. 真被「每 tick 一句」上限丢掉时，文案仍是上限口径（口径不能反向漂移）──
def test_voice_intent_over_cap_keeps_cap_reason():
    record = build(
        actions=[{"type": "do", "action": "info.window.list", "message": None,
                  "redline": False, "reason": "只读收集"}],
        delivered=[],
        outlet_detail=[],
        state={
            "tick": 9,
            "pending_asks": {},
            "last_speech_at": 0.0,
            "intents": [{"action": "speak.comment.music", "status": "committed", "score": 0.66}],
        },
    )
    blocked = record["decision"]["blocked"]
    assert blocked[0]["action"] == "speak.comment.music"
    assert blocked[0]["reason"] == innerlog._CAP_REASON


def test_voice_actions_follow_outlet_declarations():
    # 动作口径只维护一处：日志层直接引用 outlet 的声明，避免再次漂移。
    import outlet  # noqa: PLC0415

    assert innerlog._VOICE_ACTIONS == frozenset(outlet.SPEAK_ACTIONS) | frozenset(
        outlet.EXECUTABLE_ACTIONS
    )
    assert "speak.comment.video" in innerlog._VOICE_ACTIONS
    assert "speak.comment.music" in innerlog._VOICE_ACTIONS
    assert "speak.ask.context" in innerlog._VOICE_ACTIONS


def test_silent_speak_comment_uses_cap_reason():
    # 动作进了本轮 actions 却没进 delivered：真实原因就是「每 tick 一句」上限。
    record = build(
        actions=[{"type": "do", "action": "speak.comment.video", "message": "想评价",
                  "redline": False, "reason": "视频深素材"}],
        delivered=[],
        outlet_detail=[],
    )
    silent = {item["action"]: item["reason"] for item in record["outlet"]["silent"]}
    assert silent["speak.comment.video"] == innerlog._CAP_REASON
