# -*- coding: utf-8 -*-
"""内心活动日志（inner log）—— 把 her_heart 每一轮"私底下"的动静全部落盘。

用户要求：明面上她只说一句话，但**明面看不到的念头、观察、心境、记忆、
被丢掉的出口、内部参考原文，事后都要能查**。所以本模块只做两件事：

1. ``make_record(...)``：把一次 tick 的全部上下文整理成**字段稳定、中文可读**的一条记录；
2. ``log_inner(path, record)``：append-only 写一行 JSONL。

硬约束：
- **绝不抛异常**：日志是旁路，写失败只能返回 ``False``，不能影响决策主流程；
- **append-only**：只 ``open("a")``，不读改、不截断、不删除；
- 只写插件自己的 ``data/inner_log.jsonl``，不碰记忆库任何文件；
- 以后所有新功能都必须调 ``log_inner`` 记一条（见 README「内心日志」章节）。
"""

from __future__ import annotations

import json
import threading
from datetime import datetime

__all__ = [
    "SILENT_REASONS",
    "build_note",
    "log_inner",
    "make_record",
    "pending_delta",
    "silent_reason",
]

_WRITE_LOCK = threading.Lock()

# 动作口径只维护一处：能开口的动作来自 outlet.SPEAK_ACTIONS，能执行的动作来自
# outlet.EXECUTABLE_ACTIONS；quiet_tick / info 家族判定直接复用 choice 的实现。
# 日志层曾经自己抄了一份（只有 speak.greet / music.play），后来新增的
# speak.comment.* 没跟上，导致真实原因被写成「执行上限 / 已有一句开口」。
try:  # 包内导入（插件运行时 / 以包路径跑测试）
    from .choice import _is_hidden, _is_info, _is_speech, _signal_only
    from .outlet import EXECUTABLE_ACTIONS, SPEAK_ACTIONS
except Exception:  # 兜底：以顶层模块导入（单测把 engine 目录直接放进 sys.path）
    try:
        from choice import _is_hidden, _is_info, _is_speech, _signal_only
        from outlet import EXECUTABLE_ACTIONS, SPEAK_ACTIONS
    except Exception:  # 日志是旁路：引擎缺席也不能让本模块导入失败
        _is_info = None
        _is_hidden = None
        _is_speech = None
        _signal_only = None
        EXECUTABLE_ACTIONS = frozenset(("music.play",))
        SPEAK_ACTIONS = frozenset((
            "speak.greet",
            "speak.comment.music",
            "speak.comment.video",
            "speak.ask.context",
        ))

# 引擎放行的「素材驱动的发言」集合（speak.comment.* / speak.ask.*）：quiet_tick、
# owner.sleeping、owner.working 三道门都靠它区分「回应型」和「评价型」。
# 引擎有这个判定就用它；早期方案的 _is_comment 也兼容；两者都没有时退回「一律按
# 回应型处理」的旧口径（与旧版引擎的实际行为一致，不会凭空放行）。
try:
    from .choice import _is_material_speak as _engine_is_material_speak
except Exception:
    try:
        from choice import _is_material_speak as _engine_is_material_speak
    except Exception:
        try:
            from .choice import _is_comment as _engine_is_material_speak
        except Exception:
            try:
                from choice import _is_comment as _engine_is_material_speak
            except Exception:
                _engine_is_material_speak = None

# 引擎产出、但宿主没有原生执行器的动作：出口层沉默，日志里要写明为什么。
SILENT_REASONS = {
    "music.practice": "宿主没有「练歌」执行器，只在心里想，不出声",
    "memory.organize": "宿主没有「整理记忆」执行器，只在心里记下",
    "mood.reflect": "只是自己理一理心情，不打扰主人",
    "goal.plan": "只在自己心里排计划，不打扰主人",
    # H07 行为谱的「安静」家族：有情绪，但这拍只想在心里收一收。
    "mood.heart": "只是把心里的动静收一收，不出声、不打扰主人",
}
_SILENT_DEFAULT = "该动作没有宿主原生执行器，沉默处理"
# 能开口 / 能执行的动作；它们没出现在 delivered 里，只可能是被「每 tick 一句」的上限丢掉。
# 口径直接取自 outlet（能开口 = SPEAK_ACTIONS，能执行 = EXECUTABLE_ACTIONS），不另抄一份。
_VOICE_ACTIONS = frozenset(SPEAK_ACTIONS) | frozenset(EXECUTABLE_ACTIONS)
_CAP_REASON = "本 tick 已有一句开口，本句被丢弃（不排队、不复读）"
# quiet_tick（只有活跃信号、主人一个字没说）的执行门：真因如实写出来，
# 不再借用「执行上限 / 已有一句开口」的文案。
_QUIET_REASON = "主人这一拍没说话（只有活跃信号），安静拍只放行只读收集，留到下一拍"
_QUIET_REASON_SPEECH = "主人这一拍没说话（只有活跃信号），安静拍不主动开口，留到下一拍"
# 主人状态门（与引擎执行门同序）：说了要睡 / 在上班，引擎会主动压住明面动作。
_SLEEPING_REASON = "主人说过要睡了，这一拍不出声（只留心里的记账）"
_WORKING_REASON = "主人说过在上班 / 在忙，这一拍不闲聊"


def _pred(fn, name, fallback):
    """优先用引擎的判定函数；引擎缺席时退回一个同义的前缀判断。"""
    if fn is not None:
        try:
            return bool(fn(name))
        except Exception:
            pass
    return fallback(name)


def _is_info_name(name):
    return _pred(_is_info, name, lambda x: x.startswith("info."))


def _is_hidden_name(name):
    return _pred(_is_hidden, name, lambda x: x.split(".", 1)[0] in ("memory", "mood", "goal"))


def _is_speech_name(name):
    return _pred(_is_speech, name, lambda x: x.startswith("speak."))


def _quiet_tick_of(perceptions):
    """这一拍是不是 quiet_tick（只有活跃 / 安静信号，主人一个字都没说）。

    判定直接复用引擎的 ``choice._signal_only``（同一份实现，不另抄规则）；
    引擎缺席或事件形状异常时返回 ``None``（无法判定 → 保持旧的归因口径）。
    """
    if _signal_only is None:
        return None
    events = perceptions.get("events") if isinstance(perceptions, dict) else None
    if not isinstance(events, list):
        events = []
    try:
        return bool(_signal_only(events))
    except Exception:
        return None


def _is_material_speak_name(name):
    if _engine_is_material_speak is None:
        return False
    try:
        return bool(_engine_is_material_speak(name))
    except Exception:
        return False


def _quiet_skips(action: str) -> bool:
    """quiet_tick 的执行门会不会跳过这条动作（与引擎分支一一对应）。

    引擎执行门的顺序是：quiet_tick → 只放行只读收集（info.*）和素材驱动的发言
    （``_is_material_speak``：speak.comment.* / speak.ask.*）。这些家族一律不算
    quiet_tick 的账，免得两边口径漂移后把「执行上限 / 主人睡了」错记成安静拍。
    """
    name = str(action or "")
    if _is_info_name(name):
        return False
    return not _is_material_speak_name(name)


def _sleeping_skips(action: str) -> bool:
    """主人说了要睡时，引擎只放行暗地记账 / 只读收集 / 素材驱动的评价。

    与 choice.py 的 sleeping 门对齐（P0 遗留修复）：sleeping 只压「回应型」，
    speak.comment.* / speak.ask.* 照常放行，不能把它没执行的原因记成「主人睡了」。
    """
    name = str(action or "")
    if _is_info_name(name) or _is_hidden_name(name):
        return False
    return not _is_material_speak_name(name)


def _working_skips(action: str) -> bool:
    """主人说了在上班 / 在忙时，引擎只压「回应型」说话，素材驱动发言放行。"""
    name = str(action or "")
    return _is_speech_name(name) and not _is_material_speak_name(name)


def _quiet_reason(action: str) -> str:
    return _QUIET_REASON_SPEECH if _is_speech_name(str(action or "")) else _QUIET_REASON


def _iso_local(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return ""


def silent_reason(action: str, action_type: str = "", message: str = "") -> str:
    """一条没有出口的动作，为什么没出声（中文可读）。"""
    action = str(action or "")
    if action_type == "log":
        text = "仅在心里记下"
        if message:
            text += "：%s" % str(message)[:80]
        return text
    return SILENT_REASONS.get(action) or _SILENT_DEFAULT


def pending_delta(before, after) -> dict:
    """对比 tick 前后的 ``pending_asks``，记下挂起 / 退避 / 解除。"""
    old = before.get("pending_asks") if isinstance(before, dict) else None
    new = after.get("pending_asks") if isinstance(after, dict) else None
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}

    added = []
    for action in sorted(new):
        if action not in old:
            item = new.get(action) or {}
            added.append(
                {
                    "action": action,
                    "count": item.get("count"),
                    "next_at": item.get("next_at"),
                }
            )
    cleared = []
    for action in sorted(old):
        if action not in new:
            cleared.append({"action": action, "previous_count": (old.get(action) or {}).get("count")})
    extended = []
    for action in sorted(set(old) & set(new)):
        prev_until = float((old.get(action) or {}).get("next_at") or 0)
        next_until = float((new.get(action) or {}).get("next_at") or 0)
        if next_until > prev_until:
            extended.append(
                {
                    "action": action,
                    "count": (new.get(action) or {}).get("count"),
                    "next_at": next_until,
                }
            )
    last_speech = None
    if isinstance(after, dict) and after.get("last_speech_at"):
        last_speech = after.get("last_speech_at")
    return {
        "added": added,
        "extended": extended,
        "cleared": cleared,
        "active_count": len(new),
        "last_speech_at": last_speech,
    }


def build_note(actions, outlet, error: str = "") -> str:
    """一句话中文摘要，方便用户扫日志。"""
    if error:
        return "出错了：%s" % str(error)[:120]
    spoken = [item for item in (outlet or {}).get("voices") or []]
    silent = [item for item in (outlet or {}).get("silent") or []]
    parts = []
    if spoken:
        parts.append("开口/执行 %d 条（%s）" % (
            len(spoken), "、".join(str(item.get("action")) for item in spoken)
        ))
    if silent:
        parts.append("沉默 %d 条（%s）" % (
            len(silent), "、".join(str(item.get("action")) for item in silent)
        ))
    if not parts:
        return "这一轮什么也没做，保持安静"
    return "；".join(parts)


def _heart_block(heart, state) -> dict:
    """心流层这一拍的摘要（PLAN 5 H02）。

    没有心帧（心层缺席 / 旧调用方）就写 ``{}``，记录形状与旧版一致。
    ``arc`` 从 state 里取 —— 弧线是持久状态，不是每拍现算的帧字段。
    ``behavior`` 是行为谱这一拍选中的那条（H07：``speak.heart`` / ``mood.heart`` /
    沉默），出口动作名与它对应；日志里能直接看出「她为什么是这个样子」。
    """
    if not isinstance(heart, dict) or not heart:
        return {}
    data = heart
    state_heart = state.get("heart") if isinstance(state.get("heart"), dict) else {}
    arc = state_heart.get("arc") if isinstance(state_heart.get("arc"), dict) else {}
    return {
        "dominant": data.get("dominant"),
        "blend": [item for item in (data.get("blend") or []) if isinstance(item, dict)],
        "behavior": data.get("behavior") if isinstance(data.get("behavior"), dict) else None,
        "shape": data.get("shape") if isinstance(data.get("shape"), dict) else None,
        # 性格参数与强度档（2026-11-14 H03）：本片的消费者，H04/H07/H09 也读它。
        "traits": dict(data.get("traits") or {}) if isinstance(
            data.get("traits"), dict) else {},
        "tier": str(data.get("tier") or "real"),
        "arc": {key: arc.get(key) for key in (
            "tension", "momentum", "pride", "need", "last_reply_kind")},
        "inner": [str(line) for line in (data.get("inner") or [])],
    }


def make_record(
    *,
    now: float,
    cycle: int,
    trigger: str,
    persona: str,
    perceptions,
    mood,
    memory,
    state,
    actions,
    delivered,
    outlet_detail,
    state_before,
    error: str = "",
    speech=None,
    decision_log: str = "decision_log.jsonl",
    growth=None,
    causal=None,
    heart=None,
) -> dict:
    """把一次 tick 的所有上下文整理成一条可读 JSONL 记录。"""
    perceptions = perceptions if isinstance(perceptions, dict) else {}
    state = state if isinstance(state, dict) else {}
    actions = [item for item in (actions or []) if isinstance(item, dict)]
    delivered = [item for item in (delivered or []) if isinstance(item, dict)]
    outlet_detail = [item for item in (outlet_detail or []) if isinstance(item, dict)]

    detail_by_action = {}
    for item in outlet_detail:
        detail_by_action.setdefault(str(item.get("action") or ""), item)

    voices = []
    for receipt in delivered:
        action = str(receipt.get("action") or "")
        detail = detail_by_action.get(action) or {}
        voices.append(
            {
                "action": action,
                "kind": receipt.get("kind"),
                "ok": bool(receipt.get("ok")),
                "intent_text": str(detail.get("intent_text") or ""),
                "query": str(detail.get("query") or ""),
                "receipt": receipt.get("receipt"),
            }
        )

    silent = []
    voiced_actions = {str(item.get("action") or "") for item in delivered}
    # 断链 P3-17：被出口闸门拦下的真实原因优先（speech_meta.gate.reason），
    # 不再一律盖成「执行上限 / 已有一句开口」——否则事后查不到她为什么没开口。
    gate_meta = speech.get("gate") if isinstance(speech, dict) else None
    gate_reason = ""
    if isinstance(gate_meta, dict) and gate_meta.get("allow") is False:
        gate_reason = str(gate_meta.get("reason") or "").strip()
    for action in actions:
        name = str(action.get("action") or "")
        if name in voiced_actions:
            continue
        if name in _VOICE_ACTIONS:
            reason = gate_reason or _CAP_REASON
        else:
            reason = silent_reason(name, str(action.get("type") or ""), str(action.get("message") or ""))
        silent.append(
            {
                "action": name,
                "type": action.get("type"),
                "reason": reason,
            }
        )

    thoughts = []
    for intent in state.get("intents") or []:
        if not isinstance(intent, dict):
            continue
        thoughts.append(
            {
                "action": intent.get("action"),
                "source": intent.get("source"),
                "status": intent.get("status"),
                "score": intent.get("score"),
                "reason": intent.get("reason"),
            }
        )
    for action in actions:
        thoughts.append(
            {
                "action": action.get("action"),
                "source": "this-tick",
                "status": "executed" if str(action.get("action") or "") in voiced_actions else "gated",
                "score": None,
                "reason": action.get("reason"),
            }
        )

    # 已经 committed、却没能出本轮的意图：把真实原因（quiet_tick / 主人状态 /
    # 挂起 / 开口间隔 / 上限）写清楚。前几项按引擎执行门的顺序归因，和引擎分支一致。
    action_names = {str(action.get("action") or "") for action in actions}
    pending = state.get("pending_asks") if isinstance(state.get("pending_asks"), dict) else {}
    last_speech = float(state.get("last_speech_at") or 0.0)
    quiet_tick = _quiet_tick_of(perceptions)
    owner = state.get("owner") if isinstance(state.get("owner"), dict) else {}
    owner_state = str(owner.get("state") or "")
    blocked = []
    for intent in state.get("intents") or []:
        if not isinstance(intent, dict) or intent.get("status") != "committed":
            continue
        name = str(intent.get("action") or "")
        if not name or name in action_names:
            continue
        hold = pending.get(name)
        if quiet_tick and _quiet_skips(name):
            reason = _quiet_reason(name)
        elif owner_state == "sleeping" and _sleeping_skips(name):
            reason = _SLEEPING_REASON
        elif owner_state == "working" and _working_skips(name):
            reason = _WORKING_REASON
        elif isinstance(hold, dict) and now < float(hold.get("next_at") or 0):
            reason = "问过还没回应，挂起中，%d 秒后才允许再问" % max(
                int(float(hold.get("next_at") or 0) - now), 0
            )
        elif name.startswith("speak.") and last_speech and now - last_speech < 900:
            reason = "开口间隔未到，还要 %d 秒" % max(int(900 - (now - last_speech)), 0)
        elif name in _VOICE_ACTIONS:
            reason = _CAP_REASON
        else:
            reason = "被本 tick 的执行上限拦下"
        blocked.append({"action": name, "reason": reason, "score": intent.get("score")})

    outlet = {
        "voices": voices,
        "silent": silent,
        "private_note": " ".join(
            item.get("intent_text") or "" for item in voices if item.get("intent_text")
        ).strip(),
        "delivered_count": len(delivered),
    }

    mood_block = dict(mood) if isinstance(mood, dict) else {}
    mood_block["source"] = mood_block.get("source") or perceptions.get("mood_source") or ""
    used_mood = perceptions.get("mood")
    mood_block["used_mood"] = used_mood
    if isinstance(used_mood, dict) and used_mood.get("mixed_phrase"):
        # 复合情绪措辞已进语气参考，这里留一份便于核对；没有就不新增字段（旧记录不变）。
        mood_block["mixed_phrase"] = used_mood.get("mixed_phrase")

    note = build_note(actions, outlet, error)
    if blocked:
        note += "；被拦下 %d 条（%s）" % (
            len(blocked), "、".join(str(item.get("action")) for item in blocked)
        )

    # 因果来由层：只在确实有东西（新事件 / 反思 / 候选）时落字段；空值不加键，旧记录不变。
    causal_block = {}
    if isinstance(causal, dict) and causal:
        reflections = [item for item in (causal.get("reflections") or []) if isinstance(item, dict)]
        causal_block = {
            "added": [str(item) for item in (causal.get("added") or [])],
            "reflections": [
                {
                    "text": str(item.get("text") or ""),
                    "action": str(item.get("action") or ""),
                    "evidence": list(item.get("evidence") or []),
                    "importance": item.get("importance"),
                }
                for item in reflections
            ],
            "candidates": [
                {
                    "action": str(item.get("action") or ""),
                    "reason": str(item.get("reason") or ""),
                    "cause": str(item.get("cause") or ""),
                }
                for item in (causal.get("candidates") or []) if isinstance(item, dict)
            ],
            "trigger": causal.get("trigger") if isinstance(causal.get("trigger"), dict) else {},
            "nodes": causal.get("nodes"),
        }
        if reflections:
            note += "；因果反思 %d 条（%s）" % (
                len(reflections), "、".join(str(item.get("action") or "—") for item in reflections)
            )

    record = {
        "ts": round(float(now), 3),
        "at": _iso_local(now),
        "cycle": cycle,
        "trigger": trigger,
        "persona": persona,
        "note": note,
        "observation": {
            "user_active": perceptions.get("user_active"),
            "user_busy": perceptions.get("user_busy"),
            "quiet_hours": perceptions.get("quiet_hours"),
            "gap_seconds": perceptions.get("gap_seconds"),
            "last_human_text": perceptions.get("last_human_text"),
            "events": perceptions.get("events") or [],
            "event_types": perceptions.get("event_types") or [],
            "memory_query": perceptions.get("memory_query"),
            "memory_hits": perceptions.get("memory_hits"),
            "errors": perceptions.get("errors") or [],
        },
        "mood": mood_block,
        # 心流层（2026-11-14 H02）：这一拍心里在想什么。没有心帧就是 {}。
        "heart": _heart_block(heart, state),
        "memory": memory if isinstance(memory, dict) else {},
        "thoughts": thoughts,
        "decision": {
            "actions": actions,
            "silent": silent,
            "blocked": blocked,
            "action_count": len(actions),
            # 这一拍是不是 quiet_tick（只有活跃信号）。无法判定时为 null。
            "quiet_tick": quiet_tick,
            # 主人状态（sleeping / working / home / ""），归因直接依据。
            "owner_state": owner_state,
        },
        "outlet": outlet,
        "pending_asks": pending_delta(state_before, state),
        "growth": growth if isinstance(growth, dict) else {},
        "error": error,
        "links": {"decision_log": decision_log, "cycle": cycle},
    }
    if causal_block:
        record["causal"] = causal_block
    return record


def log_inner(path, record) -> bool:
    """append 一行 JSONL。任何异常都吞掉并返回 ``False``，绝不影响主流程。"""
    if not isinstance(record, dict) or not record:
        return False
    try:
        line = json.dumps(record, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return False
    try:
        with _WRITE_LOCK:
            with open(path, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")
        return True
    except Exception:
        return False
