# -*- coding: utf-8 -*-
"""H16 为他着想·推断单测：真实感知推断 / 能力映射 / 权限与合成隔离 / 边沿触发。

覆盖 PLAN 5 H16：
1. 六种需要只从真实感知推断（时段、活动流、情境卡、L4 标签、心情、停留时长）；
2. 探针 / 测试 / 注入的发言一律不参与推断，读不到的字段不臆造；
3. ``plan`` 只映射到现有能力：``speak.heart`` / ``mood.heart`` / ``music.play``
   （有偏好记忆才放歌）/ ``info.*``（权限桥授权才出现）；
4. 每条 spec 都带 ``heart.episode_id`` 与 ``heart.synthetic``；
5. 合成拍 / 合成片段不产出关心候选；同一需要只在刚出现时关心一次（边沿触发）。
"""
from __future__ import annotations

import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for p in (_PLUGIN, _ENGINE):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine import choice  # noqa: E402
from engine.heart import care  # noqa: E402
from engine.heart import step as step_mod  # noqa: E402
from engine.heart.signals import build_signals  # noqa: E402

# 2026-11-14 02:00 本地时间（与离线剧本同一个「凌晨两点」）。
NIGHT = 1_794_592_800.0
CARD = {"app": "Code.exe", "app_category": "work",
        "what_you_do": "engine.py - Visual Studio Code",
        "task_importance": 0.7, "interruptibility": 0.2, "presence": "here"}


def _records(at=NIGHT):
    title = "engine.py - Visual Studio Code"
    return [
        {"ts": at - 7800.0, "app": "Code.exe", "title": title, "idle_s": 0},
        {"ts": at - 3600.0, "app": "Code.exe", "title": title, "idle_s": 0},
        {"ts": at - 420.0, "app": "Code.exe", "title": title, "idle_s": 420},
    ]


def _raw(*, switches=None, mood=None, records=None, facts=None, events=None,
         at=NIGHT):
    return {
        "at_computer": True,
        "user_active": False,
        "gap_seconds": 300.0,
        "mood": {"valence": 0.35, "arousal": 0.45} if mood is None else mood,
        "situation": {
            "at": at,
            "parts": {"screen": {"ok": True, "windows": [
                {"app": "Code.exe", "title": "engine.py - Visual Studio Code",
                 "foreground": True},
            ]}},
            "errors": [],
        },
        "activity_records": _records(at) if records is None else records,
        "memory": {"facts": facts if facts is not None
                   else [{"text": "主人喜欢听《夜曲》这首歌"}]},
        "permissions": {"ok": bool(switches), "tier": "easy",
                        "switches": dict(switches or {})},
        "events": list(events or []),
    }


def _signals(raw=None, *, now=NIGHT, card=CARD, markers=None):
    raw = _raw() if raw is None else raw
    return build_signals(raw, raw, {}, now, markers=markers, situation_card=card)


def _ids(needs):
    return [need["id"] for need in needs]


def _need(needs, need_id):
    return next((need for need in needs if need["id"] == need_id), None)


def _judged_event(text, labels, *, origin="user_text", synthetic=False):
    return {
        "type": "user_message", "text": text, "origin": origin,
        "synthetic": synthetic,
        "judge": {"l4": {"labels": [
            {"label": label, "intensity": intensity}
            for label, intensity in labels
        ]}},
    }


# ── 1. signals：真实感知压成心层可读的东西 ────────────────────────────
def test_signals_exposes_care_inputs():
    sig = _signals(_raw(switches={"windows": True}))
    assert sig["hour"] == time.localtime(NIGHT).tm_hour
    assert sig["situation_detail"]["app"] == "Code.exe"
    assert sig["situation_category"] == "work"
    assert sig["activity"]["count"] == 3
    assert sig["activity"]["span_s"] >= 7200
    assert sig["activity"]["current"]["idle_s"] == 420
    assert sig["music_preference"] == "夜曲"
    assert sig["permissions"]["switches"] == {"windows": True}


def test_music_preference_needs_music_and_like_words():
    no_music = _signals(_raw(facts=[{"text": "主人最近在写引擎"}]))
    assert no_music["music_preference"] == ""
    no_like = _signals(_raw(facts=[{"text": "歌单里有首老歌"}]))
    assert no_like["music_preference"] == ""


# ── 2. 六种需要的推断 ────────────────────────────────────────────────
def test_night_coding_infers_four_needs():
    sig = _signals(_raw(switches={"windows": True}))
    ids = _ids(care.infer_needs(sig))
    assert "late_night" in ids
    assert "stuck" in ids
    assert "tired" in ids
    assert "low_mood" in ids       # valence 0.35 → 有符号 -0.30
    assert "hyper" not in ids      # arousal 0.45 没过中性点
    assert "waiting" not in ids    # 没有提到别人


def test_empty_signals_infer_nothing():
    assert care.infer_needs({}) == []
    assert care.infer_needs({"hour": 2, "at_computer": True,
                             "activity": {"count": 0}}) == []


def test_late_night_needs_a_visible_computer_activity():
    raw = _raw(records=[])
    sig = _signals(raw, card={})
    assert "late_night" not in _ids(care.infer_needs(sig))
    daytime = _signals(_raw(), now=NIGHT + 10 * 3600)
    assert "late_night" not in _ids(care.infer_needs(daytime))


def test_low_mood_from_real_negative_label():
    event = _judged_event("今天好累啊", [("sadness", 0.8)])
    sig = _signals(_raw(switches={}, mood={"valence": 0.5, "arousal": 0.4},
                        events=[event]))
    need = _need(care.infer_needs(sig), "low_mood")
    assert need is not None
    assert any("今天好累啊" in item for item in need["evidence"])


def test_probe_and_synthetic_texts_never_infer():
    probe = {"text": "今天好难过", "origin": "probe", "synthetic": True,
             "judge": {"l4": {"labels": [{"label": "sadness", "intensity": 1.0}]}}}
    raw = _raw(switches={}, mood={"valence": 0.5, "arousal": 0.4},
               events=[probe])
    raw["heart_probe"] = {"active": True, "user_texts": ["今天好难过"]}
    sig = _signals(raw)
    assert sig["synthetic_only"] is True
    ids = _ids(care.infer_needs(sig))
    assert "low_mood" not in ids
    assert "hyper" not in ids


def test_hyper_needs_positive_text_and_arousal():
    excited = _signals(_raw(switches={}, mood={"valence": 0.9, "arousal": 0.8},
                            events=[_judged_event("这版跑通了，太爽了",
                                                  [("excitement", 0.9)])]))
    assert "hyper" in _ids(care.infer_needs(excited))
    # 只有心情偏正面、没有真实发言 → 平静的开心，不是上头
    mood_only = _signals(_raw(switches={},
                              mood={"valence": 0.9, "arousal": 0.8}))
    assert "hyper" not in _ids(care.infer_needs(mood_only))
    # 有正面发言但心情不兴奋 → 也不是上头
    flat = _signals(_raw(switches={}, mood={"valence": 0.9, "arousal": 0.2},
                         events=[_judged_event("这版跑通了，太爽了",
                                               [("excitement", 0.9)])]))
    assert "hyper" not in _ids(care.infer_needs(flat))


def test_waiting_needs_other_mention_and_long_gap():
    raw = _raw(switches={}, mood={"valence": 0.5, "arousal": 0.4},
               events=[_judged_event("他说晚点回我", [])])
    raw["gap_seconds"] = 900.0
    sig = _signals(raw, markers={"other": ("他",)})
    assert sig["other_mention"] == "他"
    assert "waiting" in _ids(care.infer_needs(sig))
    # 刚说完没多久（不足 WAIT_GAP_S）→ 不算在等
    raw["gap_seconds"] = 60.0
    sig = _signals(raw, markers={"other": ("他",)})
    assert "waiting" not in _ids(care.infer_needs(sig))
    # 探针里的「他说…」是测试发言，不制造真实等待
    raw = _raw(switches={}, mood={"valence": 0.5, "arousal": 0.4}, events=[])
    raw["gap_seconds"] = 900.0
    raw["heart_probe"] = {"active": True, "user_texts": ["他说晚点回我"]}
    sig = _signals(raw, markers={"other": ("他",)})
    assert sig["synthetic_only"] is True
    assert "waiting" not in _ids(care.infer_needs(sig))


# ── 3. plan：能力映射 / 权限 / 合成标记 ───────────────────────────────
def test_plan_maps_to_existing_abilities():
    sig = _signals(_raw(switches={"windows": True}))
    needs = care.infer_needs(sig)
    for need in needs:
        need["episode_id"] = ""
        need["synthetic"] = False
    specs = care.plan(needs, {}, {}, None)
    actions = [spec["action"] for spec in specs]
    assert "speak.heart" in actions
    assert "music.play" in actions          # 有偏好记忆才放歌
    assert "info.window.list" in actions    # 授权了才只读看一眼
    music = next(spec for spec in specs if spec["action"] == "music.play")
    assert music["query"] == "夜曲"
    for spec in specs:
        assert spec["source"].startswith("heart:care:")
        assert spec["outward"] == (spec["action"] in ("speak.heart", "music.play"))
        assert "episode_id" in spec["heart"]
        assert "synthetic" in spec["heart"]
        assert spec["heart"]["episode_id"] == ""
        assert spec["heart"]["synthetic"] is False


def test_plan_music_only_with_preference_else_quiet():
    need = {"id": "tired", "evidence": ["连续做了很久"], "music_query": "",
            "info": [], "episode_id": "", "synthetic": False}
    specs = care.plan([need], {}, {}, None)
    assert [spec["action"] for spec in specs] == ["mood.heart"]
    assert specs[0]["outward"] is False
    assert specs[0]["heart"]["episode_id"] == ""

    need["music_query"] = "夜曲"
    specs = care.plan([need], {}, {}, None)
    assert [spec["action"] for spec in specs] == ["music.play"]


def test_info_absent_when_permission_bridge_denies():
    denied = _signals(_raw(switches={}))
    for need in care.infer_needs(denied):
        assert need["info"] == []
    specs = care.plan(care.infer_needs(denied), {}, {}, None)
    assert not [spec for spec in specs if spec["action"].startswith("info.")]

    granted = _signals(_raw(switches={"windows": True}))
    stuck = _need(care.infer_needs(granted), "stuck")
    assert stuck["info"] == ["info.window.list"]


def test_info_for_waiting_uses_presence_switch():
    raw = _raw(switches={"presence_sense": True},
               mood={"valence": 0.5, "arousal": 0.4},
               events=[_judged_event("他说晚点回我", [])])
    raw["gap_seconds"] = 900.0
    sig = _signals(raw, markers={"other": ("他",)})
    waiting = _need(care.infer_needs(sig), "waiting")
    assert waiting["info"] == ["info.presence.status"]


# ── 4. step [S7]：合成隔离 / 边沿触发 ────────────────────────────────
def _care_specs(frame):
    return [spec for spec in frame.get("specs") or []
            if str(spec.get("source") or "").startswith("heart:care:")]


def test_step_emits_care_once_then_holds():
    sig = _signals(_raw(switches={"windows": True}))
    heart, frame = step_mod.heart_step({}, sig, now=NIGHT)
    assert _care_specs(frame)
    assert any("为他着想：熬夜" in line for line in frame["inner"])
    assert any(line.startswith("关心候选：") for line in frame["inner"])
    held = {item["need"] for item in heart["care_held"]}
    assert {"late_night", "stuck", "tired", "low_mood"} <= held

    heart2, frame2 = step_mod.heart_step(heart, sig, now=NIGHT + 60)
    assert _care_specs(frame2) == []
    assert any("已经记在心里" in line for line in frame2["inner"])


def test_step_clears_held_when_need_disappears():
    sig = _signals(_raw(switches={"windows": True}))
    heart, _frame = step_mod.heart_step({}, sig, now=NIGHT)
    assert heart["care_held"]

    calm = _signals(_raw(switches={"windows": True}, records=[],
                         mood={"valence": 0.5, "arousal": 0.3}),
                    now=NIGHT + 12 * 3600)
    heart2, frame2 = step_mod.heart_step(heart, calm, now=NIGHT + 12 * 3600)
    assert heart2["care_held"] == []
    assert _care_specs(frame2) == []


def test_step_synthetic_tick_emits_no_care():
    raw = _raw(switches={"windows": True})
    raw["heart_probe"] = {"active": True, "user_texts": ["今晚熬通宵"]}
    sig = _signals(raw)
    assert sig["synthetic_only"] is True
    _heart, frame = step_mod.heart_step({}, sig, now=NIGHT)
    assert _care_specs(frame) == []


def test_step_synthetic_episode_mutes_care():
    heart = {
        "episodes": [{
            "id": "s1", "emotion": "joy", "phase": "flare",
            "intensity": 1.0, "peak": 1.0, "born_at": NIGHT - 120.0,
            "last_fed_at": NIGHT - 120.0, "phase_since": NIGHT - 120.0,
            "half_life_s": 1200.0, "synthetic": True,
        }],
        "last_step_at": NIGHT - 60.0,
    }
    sig = _signals(_raw(switches={"windows": True}))
    _heart, frame = step_mod.heart_step(heart, sig, now=NIGHT)
    assert _care_specs(frame) == []
    assert any("测试来源的情绪" in line for line in frame["inner"])


# ── 5. 执行门：情景关心没有片段也能说，合成来源仍被拦 ─────────────────
def test_choice_tick_executes_care_speech_without_episode():
    raw = _raw(switches={"windows": True})
    result = choice.choice_tick(None, raw, now=NIGHT)
    actions = result["actions"]
    said = [a for a in actions if a["action"] == "speak.heart"]
    assert said, actions
    tag = said[0]["heart"]
    assert tag["episode_id"] == ""
    assert tag["synthetic"] is False
    assert tag["care"]["need"] == "late_night"


def test_choice_tick_no_info_when_switches_off():
    raw = _raw(switches={})
    result = choice.choice_tick(None, raw, now=NIGHT)
    assert not [a for a in result["actions"] if a["action"].startswith("info.")]
    frame = result.get("heart_frame") or {}
    assert not [spec for spec in frame.get("specs") or []
                if str(spec.get("action") or "").startswith("info.")]


# ── 6. H17 情绪交叉：憋着 / 和好后带出 / 冷战破防 ─────────────────────
def _conflict_heart(phase="holding", *, now=NIGHT, opened=None):
    ep = {
        "id": "ep-cold", "emotion": "anger", "cause": "他说话不算数",
        "target": "owner", "kind": "emotional", "intensity": 0.8, "peak": 0.8,
        "phase": phase, "born_at": now - 600.0, "last_fed_at": now - 600.0,
        "phase_since": now, "half_life_s": 86400.0, "synthetic": False,
    }
    return {
        "episodes": [ep], "last_step_at": now - 60.0,
        "arc": {"tension": 0.5, "momentum": 0.3, "pride": 0.5, "need": 0.4,
                "opened_at": now - 600.0 if opened is None else opened,
                "updated_at": now - 60.0},
    }


def test_conflict_holds_care_instead_of_speaking():
    sig = _signals(_raw(switches={"windows": True}))
    sig["affection"] = 0.10  # 冷淡区：不触发破防
    heart, frame = step_mod.heart_step(_conflict_heart(), sig, now=NIGHT)
    assert _care_specs(frame) == []
    held = [item for item in heart["care_held"] if item["need"] == "late_night"]
    assert held and held[0]["said"] is False
    assert any("冷着，先把关心记在心里：熬夜" in line for line in frame["inner"])


def test_cold_war_breaks_once_with_mono_speak():
    # 夹具用 ruminating：真实冷战态（arc 开着、anger 未软化），行为谱会选 speak/quiet。
    # holding 相位下行为谱选的是 silence，按 A 语义不破防，那是另一条用例的覆盖。
    sig = _signals(_raw(switches={"windows": True}))
    sig["affection"] = 0.75
    heart, frame = step_mod.heart_step(_conflict_heart("ruminating"), sig, now=NIGHT)
    breaks = [spec for spec in frame["specs"]
              if str(spec.get("source") or "").startswith("heart:care:break:")]
    assert len(breaks) == 1, frame["specs"]
    assert breaks[0]["action"] == "speak.heart"
    assert breaks[0]["heart"]["shape"]["id"] == "mono"
    assert heart["care_break_at"] == round(float(heart["arc"]["opened_at"]), 3)
    assert any("破防" in line for line in frame["inner"])
    assert any(item["need"] == "late_night" and item["said"] is True
               for item in heart["care_held"])

    arc_after = dict(heart["arc"])
    heart2, frame2 = step_mod.heart_step(heart, sig, now=NIGHT + 60)
    assert not [spec for spec in frame2["specs"]
                if "break" in str(spec.get("source") or "")]
    assert heart2["arc"]["tension"] == arc_after["tension"]
    assert heart2["arc"]["momentum"] == arc_after["momentum"]


def test_behavior_silence_blocks_cold_war_break():
    # 行为谱选了沉默（H07）：这一拍完全不破防，压制保持，也不占本段冷战的破防额度。
    sig = _signals(_raw(switches={"windows": True}))
    sig["affection"] = 0.75
    heart, frame = step_mod.heart_step(_conflict_heart("holding"), sig, now=NIGHT)
    assert (frame.get("behavior") or {}).get("family") == "silence"
    assert not [spec for spec in frame["specs"]
                if str(spec.get("source") or "").startswith("heart:care:break:")]
    assert frame["suppress_initiative"] is True
    assert "care_break_at" not in heart or not heart["care_break_at"]


def test_silent_until_hit_blocks_cold_war_break():
    # 「不理你」是持续状态：态中即使其余破防条件全满足，也不破防、不松开沉默。
    sig = _signals(_raw(switches={"windows": True}))
    sig["affection"] = 0.75
    sig["silent_until_hit"] = True
    heart, frame = step_mod.heart_step(_conflict_heart(), sig, now=NIGHT)
    assert not [spec for spec in frame["specs"]
                if str(spec.get("source") or "").startswith("heart:care:break:")]
    assert frame["suppress_initiative"] is True
    assert "care_break_at" not in heart or not heart["care_break_at"]


def test_cold_war_break_allows_only_one_per_arc():
    # 同一段冷战（opened_at 相同）破过一次 → 再高的 affection 也不再破。
    heart = _conflict_heart()
    heart["care_break_at"] = round(float(heart["arc"]["opened_at"]), 3)
    sig = _signals(_raw(switches={"windows": True}))
    sig["affection"] = 0.95
    _heart, frame = step_mod.heart_step(heart, sig, now=NIGHT)
    assert not [spec for spec in frame["specs"]
                if "break" in str(spec.get("source") or "")]


def test_afterthought_after_softening_brings_held_care_out():
    now = NIGHT
    ep = {
        "id": "ep-cold", "emotion": "anger", "cause": "他说话不算数",
        "target": "owner", "kind": "emotional", "intensity": 0.8, "peak": 0.8,
        "phase": "aftertaste", "born_at": now - 3600.0,
        "last_fed_at": now - 3600.0, "phase_since": now,
        "half_life_s": 86400.0, "synthetic": False,
    }
    beat = {
        "id": "afterthought:ep-cold:1", "shape_id": "afterthought",
        "behavior": {"id": "anger.aftertaste", "family": "speak",
                     "describe": "话都过去了，又忽然想起一点", "outward": True},
        "episode_id": "ep-cold", "synthetic": False, "due_at": now - 1.0,
        "index": 1, "total": 1, "instruction": "等话题停下来再补一句",
        "strength": 0.5, "reason": "刚才那句还没说完",
    }
    heart = {
        "episodes": [ep], "last_step_at": now - 60.0, "beats": [beat],
        "care_held": [{"need": "late_night", "episode_id": "ep-cold",
                       "first_at": now - 3600.0, "last_at": now - 3600.0,
                       "said": False,
                       "evidence": ["凌晨 2 点还在电脑前"]}],
        "arc": {"tension": 0.4, "momentum": 0.1, "opened_at": now - 3600.0},
    }
    sig = _signals(_raw(switches={"windows": True}))
    sig["beat_due"] = True
    sig["affection"] = 0.10
    new, frame = step_mod.heart_step(heart, sig, now=now)
    assert frame["shape"]["id"] == "afterthought"
    beat_spec = next(spec for spec in frame["specs"]
                     if str(spec.get("source") or "").startswith("heart:beat:"))
    assert "想起之前看到的：凌晨 2 点还在电脑前" in beat_spec["reason"]
    assert any(item["need"] == "late_night" and item["said"] is True
               for item in new["care_held"])
    assert any("和好后带出憋着的关心：熬夜" in line for line in frame["inner"])
