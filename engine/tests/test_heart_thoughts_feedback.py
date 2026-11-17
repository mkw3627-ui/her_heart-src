# -*- coding: utf-8 -*-
"""H15 心思回灌单测：喂 / 削弱 / 三档外漏 / 原话可追溯。

覆盖 PLAN H15：

1. ``episodes.apply_thoughts``：strengthen / mismatch 喂养，weaken / match 削弱；
   显式 verdict 优先，缺省时按结果种类与片段结构细判；
2. ``mismatch + holding`` 当拍转 flare（憋不住），同拍 [S5] 不再抽转移；
3. ``frame["evidence"]`` 只收 recall.chat / recall.timeline 里 source=chat/timeline
   的真实条目；imagine / self.check / diary / replay 永不进 evidence，也永不进 spec；
4. 外漏三档：只记心里 / 下一句带一句（写进 speak 的 reason）/ 立刻触发；
5. ``shape.py`` 能读 ``{"quote","ts","source"}`` 形状的 evidence，空时仍降级短句。

全部只在内存里跑纯函数 / ``heart_step``，不连宿主、不写真实数据、不放歌。
"""
from __future__ import annotations

import os
import sys
import types

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for _p in (_PLUGIN, _ENGINE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine.heart import episodes  # noqa: E402
from engine.heart import repertoire as repertoire_mod  # noqa: E402
from engine.heart import schema  # noqa: E402
from engine.heart import shape as shape_mod  # noqa: E402
from engine.heart import step as step_mod  # noqa: E402

T0 = 1800000000.0
MISMATCH = "signal@evidence_mismatch|timeline:evidence_match=mismatch"


def _ep(emotion="anger", phase="ruminating", intensity=0.5, **overrides):
    item = {
        "id": "ep1", "emotion": emotion, "cause": "他说的和看到的对不上",
        "target": "owner", "kind": "emotional", "intensity": intensity,
        "peak": intensity, "phase": phase, "born_at": T0 - 600.0,
        "last_fed_at": T0 - 600.0, "phase_since": T0 - 600.0,
        "half_life_s": 86400.0, "synthetic": False, "evidence": [],
    }
    item.update(overrides)
    return item


def _heart(*episodes_, **overrides):
    data = {"episodes": list(episodes_), "last_step_at": T0 - 60.0}
    data.update(overrides)
    return schema.normalize_heart(data)


def _result(kind="recall.chat", items=None, verdict="neutral", ok=True,
            req_id="th:recall-chat:ep1", **overrides):
    item = {
        "req_id": req_id, "kind": kind, "ok": ok,
        "items": list(items or []), "verdict": verdict, "error": "",
    }
    item.update(overrides)
    return item


def _chat(text, ts=1000.0, source="chat"):
    return {"text": text, "ts": ts, "source": source}


def _quotes(out):
    return [item.get("quote") for item in out.get("evidence") or []]


# ── 1. 喂养 / 削弱 ───────────────────────────────────────────────────
def test_strengthen_feeds_episode_and_peak():
    episode = _ep(intensity=0.5, peak=0.5)
    heart = _heart(episode)
    out = episodes.apply_thoughts(
        heart, [_result(verdict="strengthen", items=[_chat("你昨晚说在加班")])], T0)
    got = heart["episodes"][0]
    assert got["intensity"] == 0.675
    assert got["peak"] == 0.675
    assert got["last_fed_at"] == T0
    assert any("strengthen" in line and "喂了一口" in line for line in out["inner"])


def test_weaken_lowers_episode_without_going_negative():
    heart = _heart(_ep(intensity=0.5, peak=0.5))
    episodes.apply_thoughts(
        heart, [_result(verdict="weaken", items=[_chat("只是想起来了")])], T0)
    assert heart["episodes"][0]["intensity"] == 0.325

    bottom = _heart(_ep(intensity=0.02, peak=0.5))
    episodes.apply_thoughts(
        bottom, [_result(verdict="weaken", items=[_chat("其实还好")])], T0)
    assert bottom["episodes"][0]["intensity"] == 0.0


def test_unrelated_chat_does_not_turn_flare():
    # 返工 3-A：片段只是「对不上」起的还不够，翻到的记录得和片段记着的原话相关；
    # 「今天天气不错」与这段情绪无关 → 只按普通真实记录加强，阶段不动、不憋不住。
    episode = _ep(phase="holding", phase_since=T0, intensity=0.5,
                  evidence=[MISMATCH])
    heart, frame = step_mod.heart_step(
        _heart(episode),
        {"config": {}, "thought_results": [_result(
            items=[_chat("今天天气不错")])]},
        now=T0)
    got = heart["episodes"][0]
    assert got["phase"] == "holding"
    assert got["intensity"] == 0.675
    assert not any("憋不住了" in line for line in frame["inner"])
    assert not any("立刻转 flare" in line for line in frame["inner"])


def test_related_quote_on_mismatch_episode_feeds_and_turns_flare():
    # 返工 3-A 选定的 (a)：mismatch 起源 + 翻到片段原话 = 确认对不上 → 喂养并转 flare。
    episode = _ep(phase="holding", phase_since=T0 - 60.0, intensity=0.5,
                  evidence=[MISMATCH, "chat@1000.000|chat:今晚加班，晚点聊"])
    heart, frame = step_mod.heart_step(
        _heart(episode),
        {"config": {}, "thought_results": [_result(
            items=[_chat("今晚加班，晚点聊")])]},
        now=T0)
    got = heart["episodes"][0]
    assert got["phase"] == "flare"
    assert got["phase_since"] == T0
    assert got["intensity"] == 0.675
    assert any("立刻转 flare" in line for line in frame["inner"])


def test_unrelated_timeline_does_not_turn_flare():
    # 返工第二轮：活动记录也必须有相关性前提。片段只是「对不上」起的还不够，
    # 「他在打游戏」与片段 cause 无重叠、也不在片段诞生前的时间窗内 → 只加强，
    # 阶段不动、不憋不住。
    episode = _ep(phase="holding", phase_since=T0, intensity=0.5,
                  evidence=[MISMATCH])
    heart, frame = step_mod.heart_step(
        _heart(episode),
        {"config": {}, "thought_results": [_result(
            kind="recall.timeline", req_id="th:recall-timeline:ep1",
            items=[{"text": "他在打游戏", "ts": 1200.0, "source": "timeline"}])]},
        now=T0)
    got = heart["episodes"][0]
    assert got["phase"] == "holding"
    assert got["intensity"] == 0.675
    assert not any("憋不住了" in line for line in frame["inner"])
    assert not any("立刻转 flare" in line for line in frame["inner"])


def test_related_timeline_recheck_on_mismatch_episode_turns_flare():
    # 返工第二轮：活动标题与片段 cause 有连续两字重叠（「他说」）→ 与这段情绪
    # 相关，mismatch 起源的片段重翻它 → 确认对不上 → 憋不住。
    episode = _ep(phase="holding", phase_since=T0 - 60.0, intensity=0.5,
                  evidence=[MISMATCH])
    heart, frame = step_mod.heart_step(
        _heart(episode),
        {"config": {}, "thought_results": [_result(
            kind="recall.timeline", req_id="th:recall-timeline:ep1",
            items=[{"text": "窗口：他说要加班，晚点聊", "ts": 1200.0,
                    "source": "timeline"}])]},
        now=T0)
    got = heart["episodes"][0]
    assert got["phase"] == "flare"
    assert got["phase_since"] == T0
    assert got["intensity"] == 0.675
    assert any("立刻转 flare" in line for line in frame["inner"])


def test_timeline_from_mismatch_moment_turns_flare():
    # 返工第二轮：时间相关——记录发生在片段诞生之前、且在一个半衰期内，
    # 就是「当初对不上时看到的那条记录」，哪怕文本对不上也确认对不上。
    episode = _ep(phase="holding", phase_since=T0 - 60.0, intensity=0.5,
                  born_at=T0 - 600.0, half_life_s=86400.0,
                  evidence=[MISMATCH])
    heart, frame = step_mod.heart_step(
        _heart(episode),
        {"config": {}, "thought_results": [_result(
            kind="recall.timeline", req_id="th:recall-timeline:ep1",
            items=[{"text": "他在打游戏", "ts": T0 - 1800.0,
                    "source": "timeline"}])]},
        now=T0)
    got = heart["episodes"][0]
    assert got["phase"] == "flare"
    assert got["intensity"] == 0.675
    assert any("立刻转 flare" in line for line in frame["inner"])


def test_derived_match_weakens_when_original_words_are_found():
    episode = _ep(intensity=0.6, evidence=["chat@1000.000|chat:你昨晚说在加班"])
    heart = _heart(episode)
    out = episodes.apply_thoughts(
        heart, [_result(items=[_chat("你昨晚说在加班")])], T0)
    # 没有 mismatch 标记 + 翻到的就是片段记着的那句 → match（松开），不是 strengthen。
    assert heart["episodes"][0]["intensity"] < 0.6
    assert any("match" in line for line in out["inner"])


def test_mismatch_feed_beats_matching_quote():
    # 这段情绪本来就是「说法和看到的不一致」起的：翻到原话反而确认了对不上。
    episode = _ep(intensity=0.5, evidence=[
        MISMATCH, "chat@1000.000|chat:今晚加班，晚点聊"])
    heart = _heart(episode)
    out = episodes.apply_thoughts(
        heart, [_result(items=[_chat("今晚加班，晚点聊")])], T0)
    assert heart["episodes"][0]["intensity"] > 0.5
    assert any("mismatch" in line for line in out["inner"])


def test_replay_negative_strengthens_and_positive_matches():
    negative = _result(kind="replay", items=[{
        "text": "你烦不烦", "ts": 0.0, "source": "replay",
        "labels": {"l4": {"labels": [{"label": "annoyance", "intensity": 0.9}]}},
    }])
    heart = _heart(_ep(intensity=0.5))
    episodes.apply_thoughts(heart, [negative], T0)
    assert heart["episodes"][0]["intensity"] > 0.5

    positive = _result(kind="replay", items=[{
        "text": "谢谢你", "ts": 0.0, "source": "replay",
        "labels": {"l4": {"labels": [{"label": "gratitude", "intensity": 0.8}]}},
    }])
    heart2 = _heart(_ep(intensity=0.5))
    episodes.apply_thoughts(heart2, [positive], T0)
    assert heart2["episodes"][0]["intensity"] < 0.5


# ── 2. mismatch + holding → flare ────────────────────────────────────
def test_mismatch_holding_turns_flare_on_the_same_tick():
    episode = _ep(phase="holding", phase_since=T0 - 60.0,
                  intensity=0.5,
                  evidence=[MISMATCH, "chat@1000.000|chat:今晚加班，晚点聊"])
    heart, frame = step_mod.heart_step(
        _heart(episode),
        {"config": {}, "thought_results": [_result(
            items=[_chat("今晚加班，晚点聊")], req_id="th:recall-chat:ep1")]},
        now=T0)
    got = heart["episodes"][0]
    assert got["phase"] == "flare"
    assert got["phase_since"] == T0
    assert (frame.get("dominant") or {}).get("phase") == "flare"
    assert any("立刻转 flare" in line for line in frame["inner"])
    assert any("憋不住了" in line for line in frame["inner"])


def test_mismatch_outside_holding_only_feeds_the_episode():
    episode = _ep(phase="ruminating", phase_since=T0,
                  intensity=0.5,
                  evidence=[MISMATCH, "chat@1000.000|chat:今晚加班，晚点聊"])
    heart, frame = step_mod.heart_step(
        _heart(episode),
        {"config": {}, "thought_results": [_result(
            items=[_chat("今晚加班，晚点聊")])]},
        now=T0)
    got = heart["episodes"][0]
    assert got["phase"] == "ruminating"
    assert got["intensity"] > 0.5
    assert any("还不到憋不住的时候" in line for line in frame["inner"])


def test_cold_limit_does_not_override_a_fresh_thought_flare():
    # 冷战上限本来会把它压回 softening；但这一拍 [S4] 刚因 mismatch 转 flare，
    # 新信息优先，[S5] 的冷战规则不再改写这一拍。
    episode = _ep(phase="holding", phase_since=T0 - 60.0,
                  born_at=T0 - 13 * 3600.0, intensity=0.5,
                  evidence=[MISMATCH, "chat@1000.000|chat:今晚加班，晚点聊"])
    heart, _frame = step_mod.heart_step(
        _heart(episode),
        {"config": {"max_cold_hours": 12},
         "thought_results": [_result(items=[_chat("今晚加班，晚点聊")])]},
        now=T0)
    assert heart["episodes"][0]["phase"] == "flare"


# ── 3. evidence 只收真实原话 ─────────────────────────────────────────
def test_evidence_only_from_chat_and_timeline():
    heart = _heart(_ep())
    results = [
        _result(kind="recall.chat", items=[
            _chat("今晚加班，晚点聊"), _chat("记忆里的说法", source="memory")]),
        _result(kind="recall.timeline", req_id="th:recall-timeline:ep1", items=[
            {"text": "QQ：和阿哲的聊天", "ts": 1200.0, "source": "timeline"}]),
        _result(kind="recall.diary", req_id="th:recall-diary:ep1", items=[
            {"text": "日记：今天有点想他", "ts": 1300.0, "source": "diary"}]),
        _result(kind="replay", req_id="th:replay:ep1", items=[
            {"text": "你烦不烦", "ts": 0.0, "source": "replay"}]),
        _result(kind="imagine", req_id="th:imagine:ep1", items=[
            {"text": "想象：他以后会解释", "ts": 1400.0, "source": "imagine"}]),
        _result(kind="self.check", req_id="th:self-check:ep1", items=[
            {"text": "自问：我是不是太敏感", "ts": 1500.0, "source": "self.check"}]),
    ]
    out = episodes.apply_thoughts(heart, results, T0)
    assert _quotes(out) == ["今晚加班，晚点聊", "QQ：和阿哲的聊天"]
    assert {item["source"] for item in out["evidence"]} == {"chat", "timeline"}
    assert all("想象" not in quote and "日记" not in quote
               and "自问" not in quote for quote in _quotes(out))
    assert out["note"] == "刚翻了以前的聊天"


def test_imagine_and_self_check_only_stay_in_inner():
    heart = _heart(_ep())
    out = episodes.apply_thoughts(heart, [
        _result(kind="imagine", req_id="th:imagine:ep1", items=[
            {"text": "想象：他说不定只是忘了", "ts": 1.0, "source": "imagine"}]),
        _result(kind="self.check", req_id="th:self-check:ep1", items=[
            {"text": "自问：我是不是太敏感", "ts": 2.0, "source": "self.check"}]),
    ], T0)
    assert out["evidence"] == []
    assert out["note"] == ""
    assert heart["episodes"][0]["intensity"] == 0.5
    assert any("没有改变这段情绪" in line for line in out["inner"])


def test_evidence_is_deduplicated_and_capped():
    items = [_chat("同一句原话")] + [
        _chat("第 %d 句原话" % index, ts=1000.0 + index) for index in range(1, 10)]
    out = episodes.apply_thoughts(
        _heart(_ep()), [_result(items=items)], T0)
    assert len(out["evidence"]) == schema.MAX_EVIDENCE
    keys = [(item["source"], item["quote"]) for item in out["evidence"]]
    assert len(keys) == len(set(keys))


def test_synthetic_results_never_feed_or_enter_evidence():
    heart = _heart(_ep())
    out = episodes.apply_thoughts(heart, [_result(
        items=[_chat("测试用原话")], synthetic=True)], T0)
    assert heart["episodes"][0]["intensity"] == 0.5
    assert out["evidence"] == []
    assert out["note"] == ""


# ── 4. 落点：episode_id / req_id / 主导片段回退 ──────────────────────
def test_results_target_their_own_episode_then_fall_back_to_strongest():
    weak = _ep(id="ep_weak", emotion="anger", intensity=0.4)
    strong = _ep(id="ep_strong", emotion="hurt", intensity=0.8)
    heart = _heart(weak, strong)
    episodes.apply_thoughts(heart, [_result(
        req_id="th:recall-chat:ep_weak",
        items=[_chat("一句真实原话")], verdict="strengthen")], T0)
    by_id = {ep["id"]: ep for ep in heart["episodes"]}
    assert by_id["ep_weak"]["intensity"] > 0.4
    assert by_id["ep_strong"]["intensity"] == 0.8

    # 没带来处（旧结果 / 手工结果）→ 落到最强的一段真实片段。
    episodes.apply_thoughts(heart, [_result(
        req_id="", items=[_chat("另一句")], verdict="strengthen")], T0 + 1.0)
    by_id = {ep["id"]: ep for ep in heart["episodes"]}
    assert by_id["ep_strong"]["intensity"] > 0.8


# ── 5. 外漏档 2：写进 speak 的 reason，不是念搜索结果 ────────────────
def test_next_line_note_goes_into_speak_reason(monkeypatch):
    behavior = dict(repertoire_mod.BEHAVIORS["anger.question"])
    monkeypatch.setattr(
        repertoire_mod, "pick", lambda *args, **kwargs: dict(behavior))
    monkeypatch.setattr(
        shape_mod, "select_with_notes",
        lambda *args, **kwargs: ({"id": "short", "beats": 1,
                                  "instruction": "一句话说完"}, []))
    episode = _ep(phase="ruminating", phase_since=T0, intensity=0.6)
    _heart_state, frame = step_mod.heart_step(
        _heart(episode),
        {"config": {}, "user_active": True, "at_computer": True,
         "thought_results": [_result(items=[_chat("今晚加班，晚点聊")])]},
        now=T0)
    speech = [spec for spec in frame["specs"]
              if spec.get("action") == "speak.heart"]
    assert speech
    assert "刚翻了以前的聊天" in speech[0]["reason"]
    assert any(item["quote"] == "今晚加班，晚点聊"
               for item in frame["evidence"])
    assert any("外漏档：下一句带一句" in line for line in frame["inner"])


def test_tier_one_keeps_inner_only(monkeypatch):
    behavior = dict(repertoire_mod.BEHAVIORS["anger.question"])
    monkeypatch.setattr(
        repertoire_mod, "pick", lambda *args, **kwargs: dict(behavior))
    monkeypatch.setattr(
        shape_mod, "select_with_notes",
        lambda *args, **kwargs: ({"id": "short", "beats": 1,
                                  "instruction": "一句话说完"}, []))
    episode = _ep(phase="ruminating", phase_since=T0, intensity=0.6)
    _heart_state, frame = step_mod.heart_step(
        _heart(episode),
        {"config": {}, "user_active": True, "at_computer": True,
         "thought_results": [_result(kind="imagine", req_id="th:imagine:ep1",
                                     items=[{"text": "想象：他也许会解释",
                                             "ts": 1.0, "source": "imagine"}])]},
        now=T0)
    assert frame["evidence"] == []
    for spec in frame["specs"]:
        assert "刚翻了以前的聊天" not in str(spec.get("reason") or "")
    assert any("只记心里" in line for line in frame["inner"])


# ── 6. 真机 diary 时间戳（ISO / 秒 / 毫秒）────────────────────────────
def test_recall_chat_ignores_ai_replies():
    """返工应补 ③：recent_<persona>.json 同时有 human / ai，evidence 只能收 human。"""
    from test_heart_host_wiring import _plugin_class

    obj = object.__new__(_plugin_class())
    obj._persona_name = lambda: "示例角色"
    obj._main_client = lambda: types.SimpleNamespace(
        recent_messages=lambda persona: ("fp", [
            {"type": "ai", "data": {"content": "她自己的回复"}},
            {"type": "human", "data": {"content": "主人说的"}},
        ]))
    obj._memory_client = lambda persona: types.SimpleNamespace(
        query=lambda *args, **kwargs: {"results": []})
    got = obj._execute_heart_thoughts([
        {"id": "th:recall-chat:ep1", "kind": "recall.chat", "query": "",
         "episode_id": "ep1"}])
    assert got[0]["ok"] is True
    assert [item["text"] for item in got[0]["items"]] == ["主人说的"]
    assert all(item["source"] == "chat" for item in got[0]["items"])


def test_memory_results_use_real_timestamp_field():
    """返工应补 ①：真机记忆字段是 created_at / event_start_at，不是 ts。"""
    from test_heart_host_wiring import _plugin_class

    obj = object.__new__(_plugin_class())
    obj._persona_name = lambda: "示例角色"
    obj._main_client = lambda: types.SimpleNamespace(
        recent_messages=lambda persona: ("fp", [
            {"type": "human", "data": {"content": "主人说的"}}]))
    obj._memory_client = lambda persona: types.SimpleNamespace(
        query=lambda *args, **kwargs: {"results": [
            {"text": "记忆：他说过会早点回来",
             "created_at": "2026-11-13T12:32:53.593404+00:00"}]})
    got = obj._execute_heart_thoughts([
        {"id": "th:recall-chat:ep1", "kind": "recall.chat", "query": "早点回来",
         "episode_id": "ep1"}])
    memory = [item for item in got[0]["items"] if item["source"] == "memory"]
    assert memory
    assert memory[0]["ts"] > 0.0


def test_diary_iso_timestamp_is_parsed_not_soft_failed():
    """真机 get_diary 的 ts 是 ISO 字符串；H14 的 float() 会让整条结果软失败。"""
    from test_heart_host_wiring import _plugin_class

    obj = object.__new__(_plugin_class())
    obj._call_entry = lambda *args, **kwargs: {
        "items": [{"quote": "日记：今天有点想他",
                   "ts": "2026-11-13T12:32:53.593404+00:00"}]}
    got = obj._execute_heart_thoughts([
        {"id": "th:recall-diary:ep1", "kind": "recall.diary", "query": "想他"}])
    assert got[0]["ok"] is True
    assert got[0]["items"][0]["source"] == "diary"
    assert got[0]["items"][0]["ts"] > 0.0


# ── 6. shape 读 evidence（dict 形状 / 空时降级）─────────────────────
def test_shape_reads_dict_evidence_and_keeps_short_fallback():
    frame = {
        "dominant": {"phase": "flare", "emotion": "anger"},
        "evidence": [{"quote": "今晚加班，晚点聊", "ts": 1.0, "source": "chat"}],
        "tier": "real",
    }
    assert shape_mod.evidence_quotes(frame) == ["今晚加班，晚点聊"]
    assert shape_mod._evidence_blocked("quote", frame) is False

    empty = {"dominant": {"phase": "flare", "emotion": "anger"},
             "evidence": [], "tier": "real"}
    assert shape_mod._evidence_blocked("quote", empty) is True
    shape, notes = shape_mod.select_with_notes(
        empty, {"id": "anger.old_grievances"}, {}, "real",
        schema.rng_for(1, "shape"))
    assert shape["id"] == "short"
    assert any("没有原话" in line for line in notes)

    shape2, notes2 = shape_mod.select_with_notes(
        frame, {"id": "anger.evidence"}, {}, "real",
        schema.rng_for(1, "shape"))
    assert shape2["id"] in shape_mod.SHAPES
    assert not any("没有原话" in line for line in notes2)
