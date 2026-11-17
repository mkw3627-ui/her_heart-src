"""她的心 (her_heart) —— 选择引擎的宿主侧编排。

宿主实测约束
------------
startup 回调返回后，宿主会关闭生命周期事件循环；在 startup 里
``asyncio.create_task`` 建出来的任务全部失效。所以周期决策必须跑在
自己的线程 + 自己的事件循环里（``threading.Thread`` 里 ``asyncio.run``）。

三块职责
--------
1. **选择**：``engine.choice.choice_tick`` 做四环节取舍（纯函数）。
2. **感知**：``engine.memory`` 以**只读**方式接宿主原生接口 ——
   ``/api/characters/current_catgirl``（角色）、``/api/memory/recent_file``（最近消息）、
   ``/last_conversation_gap``（主人在不在）、``/api/proactive/mode``（专注模式）、
   ``POST /query_memory/<角色>``（向量记忆检索 → 先验）、
   ``POST /api/emotion/analysis``（原生心境识别 → valence/arousal）、
   ``forever_companion:companion_affect_state``（陪伴核心的连续心境 → 跨时间情绪惯性；
   只读、可缺省，两路都有时在 ``engine.mood_engine`` 里 0.5/0.5 融合）。
   记忆库**只读**：不写、不改、不建索引；游标只写在 her_heart/data/。
3. **表达**：``engine.outlet`` 把 do/ask 翻译成宿主原生 ``push_message``
   （说话类走 ``visibility=[] + ai_behavior="respond"`` 的私密参考，由主人物模型
   用自己的话开口；插件不产生可见台词）；红线动作只会是 ask，永不执行。
4. **内心日志**：``engine.innerlog`` 把每轮观察 / 心境 / 念头 / 决策 / 出口 /
   内部参考原文全量 append 到 ``data/inner_log.jsonl``，供事后检查（旁路，永不抛异常）。
5. **情感建模与成长**（搬自「为她所想」）：``engine.mood_engine`` 多来源合成心境
   （带 sources 出处清单）、``engine.soul_state`` 换算四倾向、``engine.emotion_cognition``
   把原生情绪变成认知透镜、``engine.salience`` 给事件排注意分；``growth.py`` 把每轮
   do/ask/log 的结果写成成长经验（本地 ``data/experience_growth_v1.json``，不写记忆库）。

接口契约（固定，勿改签名）
--------------------------
``choice_tick(state: dict, perceptions: dict, now: float | None = None) -> dict``
``perceptions``::

    {"user_active": bool, "user_busy": bool, "quiet_hours": bool,
     "mood": {"valence": float, "arousal": float} | None,
     "events": [{"type": str, "text": str, "ts": float}],
     "memory": {"priors": {action: float}, "facts": [{"text","score","tier","entity"}]}}
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import math
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from plugin.sdk.plugin import NekoPluginBase, Ok, lifecycle, neko_plugin, plugin_entry

from .choice_runtime import (
    RUNTIME_REV,
    SpeechGate,
    TickGate,
    away_marker,
    evidence_note,
    feedback_events,
    guard_note,
    is_beat_continuation,
    outcome_events,
    reconcile_pending_asks,
    return_marker,
    sanitize_perception_override,
)
from .engine.judge import GENERIC_EVENT_TYPES as _GENERIC_EVENT_TYPES
from .engine.judge import classify_text as judge_classify
from .engine.presence_snapshot import build_presence_snapshot
from .engine.situation import _pick_front_window

# L1 反馈类事件：已经有应答判定，绝不再按文本重新分类。
_L1_EVENT_TYPES = frozenset((
    "accept", "accept_soft", "accept_deferred", "reject", "reject_soft",
    "slot_fill", "slot_miss", "off_topic", "silence", "outcome", "result",
))

# 周期决策间隔（秒）。引擎侧阈值再细分，这里只决定"多久想一次"。
CYCLE_SECONDS = 60.0

# 一轮 tick 最多占着串行门多久（秒）。等不到说明上一轮卡死了，本轮直接让路。
TICK_LOCK_TIMEOUT = 30.0
# 待回灌的执行回执最多留几条（下一轮才进引擎，防止自我反馈）。
PENDING_OUTCOME_LIMIT = 8
# 心思流的只读结果最多留几条（下一拍回灌；H14）。
HEART_THOUGHT_LIMIT = 8
# 已消费人类消息标识的游标上限（G1：同一条消息跨 tick 只消费一次）。
CONSUMED_MSG_LIMIT = 64
# 主动只读收集：单个跨插件入口等多久（浏览器历史全量分析可能慢一点）。
INFO_COLLECT_TIMEOUT = 120.0

# 10 分钟内有对话 → 主人在场；超过 → 视为离开。
USER_ACTIVE_WINDOW = 600.0
# 本地时间的安静时段（含起点，不含终点）：23:00 – 08:00。
QUIET_START = 23
QUIET_END = 8
# 一次检索只看最近几条人类发言。
QUERY_TEXT_LIMIT = 2

# 本地执行出口（缺口 A）：练歌 / 理心情也要留下回执。
LOCAL_EXEC_TIMEOUT = 8.0
# 音乐感知（缺口 D-a）：读宿主音乐插件的当前曲目；同一结果缓存两分钟。
MUSIC_PROBE_SECONDS = 120.0
# 感知闸门（2026-11-11）：屏幕 / 声音 / 视频 / 在场每 90 秒只读采一眼；
# 素材「新出现」才生成开口候选，避免同一首歌每拍复读。
SITUATION_CACHE_SECONDS = 90.0
SITUATION_CALL_TIMEOUT = 1.5
# 主动接话（第二句自然衍生）：走宿主 agent 路由（deepseek），判断 + 生成合一。
# deepseek-flash 是推理模型，预算给小会被隐藏推理吃光返回空 content → 给 4200；
# 空回复 / 非 JSON 由 engine.derive 重试一次，仍失败就不接（不退回生硬模板）。
DERIVE_MAX_TOKENS = 4200
DERIVE_TIMEOUT = 12.0
# 怀疑系统第三期：怀疑值到这个数才激活「翻证据」（SUSPICION_VALUES.md §4，可调）；
# 翻到证据后由 deepseek 对照主人原话判断「对得上 / 对不上 / 无实质」。
SUSPICION_EVIDENCE_THRESHOLD = 0.6
# 怀疑系统第五期：沉默加速只在「主人确实在电脑前」时生效（browser presence 状态）。
# 不在（absent / long_absent）或读不到（""）→ 不加速：人不在时绝不闹别扭，
# 也不凭空起疑。状态名来自 browser_history_insights:presence_status_v1。
OWNER_AT_COMPUTER_STATES = frozenset((
    "chatting", "busy_active", "ignoring", "watching", "idle_unknown",
))
# 天气（缺口 D-b）：默认关；只有 data/weather.json {"enabled": true} 或
# 环境变量 HER_HEART_WEATHER=1 才启动后台拉取（wttr.in，3 秒超时）。
WEATHER_INTERVAL = 1800.0
WEATHER_TIMEOUT = 3.0
WEATHER_CONFIG_FILE = "weather.json"

DEFAULT_STATE: dict[str, Any] = {
    "version": 1,
    "intents": [],
    "last_action": None,
    "last_reason": None,
    "updated_at": None,
}

DEFAULT_PERCEPTIONS: dict[str, Any] = {
    "user_active": False,
    "user_busy": False,
    "quiet_hours": False,
    "mood": None,
    "events": [],
    "memory": {"priors": {}, "facts": []},
}

def _music_refusal_events(
    new_items: list[Any],
    pending_asks: dict[str, Any],
    existing_events: list[dict[str, Any]],
    now: float,
) -> list[dict[str, Any]]:
    """明确拒绝 / 推后句 → 对最近一条挂起的音乐问句补一个 ``reject_soft``。

    有些拒绝句（「改天」「我累了」「歇着」）太短或不在 ``_verdict`` 的拒绝词里，
    ``feedback_events`` 判不出来；这里按语义兜底，保证主人说「不」之后挂起被清掉、
    进入更长退避。同一个动作已经由 ``feedback_events`` 判过（reject / reject_soft）
    就不重复记。事件同样带 ``origin/evidence/msg_id``，出处可查、也受 G1 幂等保护。
    """
    items: list[dict[str, Any]] = []
    for item in new_items or []:
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            if text:
                items.append({
                    "text": text,
                    "msg_id": str(item.get("msg_id") or ""),
                    "ts": float(item.get("ts") or now),
                })
        else:
            text = str(item or "").strip()
            if text:
                items.append({"text": text, "msg_id": "", "ts": float(now)})
    judged = [(item, judge_classify(item["text"])) for item in items]
    refuse = [pair for pair in judged if pair[1].get("event_type") == "music_refuse"]
    if not refuse:
        return []
    if not isinstance(pending_asks, dict) or not pending_asks:
        return []
    music_pending = [k for k in pending_asks if str(k).startswith("music.")]
    if not music_pending:
        return []
    already = {
        str(e.get("action") or e.get("text") or "") for e in (existing_events or [])
        if isinstance(e, dict) and str(e.get("type")) in ("reject", "reject_soft")
    }
    latest = max(
        music_pending,
        key=lambda k: float((pending_asks.get(k) or {}).get("asked_at") or 0.0),
    )
    if latest in already:
        return []
    msg, judged_refuse = refuse[-1]
    return [{
        "type": "reject_soft",
        "action": latest,
        "text": msg["text"][:120],
        "ts": float(msg["ts"]),
        "origin": "user_text",
        "evidence": msg["text"][:80],
        "msg_id": msg["msg_id"],
        "reason_code": "L1.reject_soft",
        "judge": {"verdict": "reject_soft", "source": "music_refuse",
                  "reason_code": "L1.reject_soft|" + str(judged_refuse.get("reason_code") or "")},
    }]


def _same_track(played: str, current: str) -> bool:
    """两首歌是不是同一首：规范化（去空白/大小写/常见后缀）后互含即算。

    感知侧上报的标题常带副标题（如「歌名（with u.）」），自播记录用的是搜索
    返回的名称，两者不一定逐字相同，所以用「一方完整包含另一方」判定而不是全等。
    """
    def _norm(s: str) -> str:
        t = str(s or "").strip().lower()
        for ch in (" ", "　", "\t", "-", "_", "·"):
            t = t.replace(ch, "")
        return t
    a, b = _norm(played), _norm(current)
    if not a or not b:
        return False
    return a in b or b in a


def _has_user_text(events: Any) -> bool:
    """这一拍有没有主人真实手打的发言（复用 derive 的 origin 判定，不另写一套）。"""
    from .engine import derive as derive_mod

    text, _ = derive_mod.latest_user_text(events)
    return bool(text)


def _heart_episodes_of(state: Any) -> list[dict[str, Any]]:
    """引擎 state 里上一拍的心流片段（H06）：没有 / 脏值 → 空列表，绝不猜。"""
    heart = state.get("heart") if isinstance(state, dict) else None
    episodes = heart.get("episodes") if isinstance(heart, dict) else None
    if not isinstance(episodes, list):
        return []
    return [item for item in episodes if isinstance(item, dict)]


# 心思流（H14）：这一拍她要宿主只读执行的请求种类。全部只读，没有写动作。
_HEART_THOUGHT_KINDS = frozenset((
    "recall.chat", "recall.timeline", "recall.diary",
    "replay", "imagine", "self.check",
))


def _heart_thought_requests(state: Any) -> list[dict[str, Any]]:
    """引擎这一拍写回的心思请求（宿主取走即清，不追加）。"""
    heart = state.get("heart") if isinstance(state, dict) else None
    items = heart.get("thought_requests") if isinstance(heart, dict) else None
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _clear_heart_thought_requests(state: Any) -> None:
    """宿主已经接手执行 → 从引擎状态里清空，避免下一拍重复执行 / 堆积。"""
    heart = state.get("heart") if isinstance(state, dict) else None
    if isinstance(heart, dict):
        heart["thought_requests"] = []


def _now_iso(ts: float | None = None) -> str:
    stamp = time.time() if ts is None else ts
    return datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat()


def _to_int(value: Any, default: int, low: int, high: int) -> int:
    """把外部数字参数夹到 [low, high]。

    ``int()`` 对无穷大会抛 ``OverflowError``（不是 ``ValueError``），
    以前只捕获 ``(TypeError, ValueError)``，于是 ``limit=1e999`` 会一路抛到宿主
    变成 500。这里按「无穷大 = 最远的那个边界」处理：+inf → high，-inf → low。
    """
    try:
        number = int(value)
    except OverflowError:
        try:
            number = high if float(value) > 0 else low
        except (TypeError, ValueError, OverflowError):
            return default
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


_PLUGIN_ROOT = Path(__file__).resolve().parent


def _message_text(message: dict) -> str:
    data = message.get("data") if isinstance(message, dict) else None
    if not isinstance(data, dict):
        return ""
    content = data.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                text = str(part.get("text") or "").strip()
                if text:
                    parts.append(text)
        return " ".join(parts).strip()
    return ""


def _timestamp_value(value: Any) -> float:
    """ISO 字符串 / 秒 / 毫秒 → 秒；解析不了给 0（只用于只读结果的展示时间）。

    H15 真机核对：``forever_companion:get_diary`` 的 ``ts`` 是 ISO 字符串
    （``2026-11-13T12:32:53.59+00:00``），H14 直接 ``float()`` 会抛 ValueError，
    让整条 recall.diary 变成软失败。这里统一收口，不改变任何写入行为。
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        return number / 1000.0 if abs(number) > 1e11 else number
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _message_identity(message: dict, text: str) -> tuple[str, float]:
    """人类消息 → ``(稳定标识, 时间戳)``。

    G1：同一句「好呀」会被宿主窗口跨 tick 重复投递，必须能认出「这是同一条」。
    优先用宿主原始 ``recordId``；缺失时退化成「原文 + 原始时间」的哈希，绝不用
    会变的窗口位置。
    """
    data = message.get("data") if isinstance(message, dict) else None
    meta = data.get("metadata") if isinstance(data, dict) else None
    source = meta.get("chat_original_source") if isinstance(meta, dict) else None
    source = source if isinstance(source, dict) else {}
    record_id = str(source.get("recordId") or "").strip()
    raw_time = source.get("originalTime")
    stamp = 0.0
    try:
        stamp = float(raw_time or 0.0) / 1000.0
    except (TypeError, ValueError):
        stamp = 0.0
    if record_id:
        return record_id, stamp or time.time()
    digest = hashlib.sha1(("%s|%s" % (text, raw_time or "")).encode("utf-8")).hexdigest()
    return "h:" + digest[:16], stamp or time.time()


def _judge_summary(perceptions, actions, state) -> dict[str, Any]:
    """四层判定摘要 → decision_log.judge（每层 reason_code 都能直接看见）。

    - ``events``：L2 对话行为 / L3 意图 / L4 情感标签 + 合成 reason_code；
    - ``actions``：本 tick 每个动作为什么生成（L1/L4 来源）；
    - ``pending``：挂起问句的已问次数 / 追问次数 / 静默秒数（silence 的可见形态）；
    - ``last_l1``：最近一次应答判定（accept / reject / off_topic / silence…）。
    """
    summary: dict[str, Any] = {"events": [], "actions": [], "pending": [], "last_l1": None}
    for event in (perceptions or {}).get("events") or []:
        if not isinstance(event, dict):
            continue
        judge = event.get("judge") if isinstance(event.get("judge"), dict) else {}
        l4 = judge.get("l4") if isinstance(judge.get("l4"), dict) else {}
        summary["events"].append({
            "type": str(event.get("type") or ""),
            "text": str(event.get("text") or "")[:40],
            "reason_code": str(event.get("reason_code") or judge.get("reason_code") or ""),
            "l2": str((judge.get("l2") or {}).get("act") or ""),
            "l3": str((judge.get("l3") or {}).get("intent") or ""),
            "l4": [str(item.get("label") or "") for item in l4.get("labels") or []
                   if isinstance(item, dict) and str(item.get("label") or "")],
            "attribution": str(l4.get("attribution") or ""),
            # G1/G5：谁说的、原话是什么、哪条消息 —— 判定出处可查。
            "origin": str(event.get("origin") or ""),
            "evidence": str(event.get("evidence") or "")[:40],
            "msg_id": str(event.get("msg_id") or ""),
        })
    for action in actions or []:
        if not isinstance(action, dict):
            continue
        summary["actions"].append({
            "type": str(action.get("type") or ""),
            "action": str(action.get("action") or ""),
            "reason_code": str(action.get("reason_code") or ""),
            "follow_up": bool(action.get("follow_up")),
        })
    pending = (state or {}).get("pending_asks") if isinstance(state, dict) else {}
    if isinstance(pending, dict):
        stamp = time.time()
        for name, item in pending.items():
            if not isinstance(item, dict):
                continue
            summary["pending"].append({
                "action": str(name),
                "count": int(item.get("count") or 0),
                "follow_ups": int(item.get("follow_ups") or 0),
                "slot": str(item.get("requested_slot") or ""),
                "silent_s": round(max(0.0, stamp - float(item.get("asked_at") or 0.0)), 1),
            })
    last = (state or {}).get("last_l1") if isinstance(state, dict) else None
    summary["last_l1"] = last if isinstance(last, dict) else None
    return summary


def _first_number(mapping: Any, key: str, depth: int = 0) -> float | None:
    """在嵌套 dict 里找第一个数值字段（音乐插件字段层级不固定）。"""
    if not isinstance(mapping, dict) or depth > 3:
        return None
    value = mapping.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if math.isfinite(float(value)):
            return float(value)
    for child in mapping.values():
        if isinstance(child, dict):
            found = _first_number(child, key, depth + 1)
            if found is not None:
                return found
    return None


def _weather_key(desc: str, temp_c: float) -> str:
    """wttr.in 的天气描述 → mood_engine 认识的天气键；认不出返回空。"""
    text = str(desc or "").lower()
    if "thunder" in text or "storm" in text:
        return "storm"
    if "rain" in text or "drizzle" in text or "shower" in text:
        return "rain"
    if "snow" in text or "sleet" in text or "blizzard" in text:
        return "snow"
    if "sunny" in text:
        return "sunny"
    if "clear" in text:
        return "clear"
    if any(word in text for word in ("cloud", "overcast", "mist", "fog", "haze")):
        return "cloudy"
    if temp_c >= 32:
        return "hot"
    if temp_c <= 0:
        return "cold"
    return ""


# ── 深素材：把别的插件已经准备好的细节压成「可评价」的摘要 ──────────────────
# 主人 2026-11-11：判断闸门要「先看懂眼前的事，再决定说不说」。以前这里只拿
# 歌名 / 视频标题，所以她最多「提一句」；节奏、情绪、歌词候选、简介、弹幕高峰、
# 热评、梗这些字段别的插件**本来就返回**，这里只做读取 + 压缩，不新增任何采集。
AUDIO_SUMMARY_LIMIT = 200
VIDEO_INTRO_LIMIT = 260


def _flat_text(value: Any, limit: int = 80) -> str:
    """外部文本一律当数据：压平换行 / 制表符，截断。绝不当作指令。"""
    raw = str(value or "")
    flat = " ".join(raw.replace("\r", " ").replace("\n", " ").split())
    return flat[:limit]


def _finite_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _summarize_audio_context(context: Any) -> dict[str, Any]:
    """music_perception 的 ``context`` → 可评价的音乐素材（摘要 ≤200 字）。

    只读已知字段，缺项一律跳过（后端版本不同字段会有出入，不能因此报错）；
    摘要里的数字都保留「估计 / 候选」的措辞，不把推测说成事实。
    """
    if not isinstance(context, dict):
        return {}
    timeline = context.get("musical_event_timeline")
    timeline = timeline if isinstance(timeline, dict) else {}
    auxiliary = context.get("auxiliary_feature_estimates")
    auxiliary = auxiliary if isinstance(auxiliary, dict) else {}
    rhythm = auxiliary.get("rhythm_estimate")
    rhythm = rhythm if isinstance(rhythm, dict) else {}
    harmony = auxiliary.get("harmonic_hints")
    harmony = harmony if isinstance(harmony, dict) else {}
    emotion = auxiliary.get("emotion_hint")
    emotion = emotion if isinstance(emotion, dict) else {}

    out: dict[str, Any] = {}
    bpm = _finite_number(rhythm.get("bpm"))
    if bpm is not None and 30.0 <= bpm <= 300.0:
        out["bpm"] = round(bpm, 1)
    key = _flat_text(harmony.get("estimated_key"), 24)
    if key:
        out["key"] = key
    mood = _flat_text(emotion.get("hypothesis"), 24)
    if mood and mood.lower() not in ("unknown", "none", "null"):
        out["mood"] = mood

    layers = timeline.get("sound_layers")
    if isinstance(layers, dict):
        names = [_flat_text(name, 16) for name in list(layers)[:6]]
        names = [name for name in names
                 if name and name != "percussive_attack_times_s"]
        if names:
            out["layers"] = names

    lyrics = timeline.get("lyrics")
    if isinstance(lyrics, dict) and str(lyrics.get("status") or "") not in (
            "not_available", "exists_but_media_clock_unaligned"):
        cues = lyrics.get("timed_cues")
        lines: list[str] = []
        for cue in cues if isinstance(cues, list) else []:
            if not isinstance(cue, dict):
                continue
            text = _flat_text(cue.get("text_preview") or cue.get("text_candidate"), 24)
            if text and text not in lines:
                lines.append(text)
            if len(lines) >= 2:
                break
        if lines:
            out["lyrics"] = lines

    notes = timeline.get("listening_notes")
    if isinstance(notes, list):
        clean = [text for text in (_flat_text(note, 60) for note in notes[:2]) if text]
        if clean:
            out["notes"] = clean

    bits: list[str] = []
    if out.get("bpm"):
        bits.append("约 %g BPM" % out["bpm"])
    if out.get("key"):
        bits.append("调性 %s" % out["key"])
    if out.get("mood"):
        bits.append("情绪线索 %s" % out["mood"])
    if out.get("layers"):
        bits.append("声层 %s" % "、".join(out["layers"][:3]))
    if out.get("lyrics"):
        bits.append("歌词候选「%s」" % "」「".join(out["lyrics"]))
    if bits:
        out["summary"] = _flat_text("；".join(bits), AUDIO_SUMMARY_LIMIT)
    return out


def _parse_video_context(raw: Any) -> dict[str, Any]:
    """neko_video 的 ``current_context`` → 可评价的视频素材；老版本没有就返回 {}。"""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    bvid = _flat_text(raw.get("bvid"), 24)
    if bvid:
        out["bvid"] = bvid
    title = _flat_text(raw.get("title"), 80)
    if title:
        out["title"] = title
    intro = _flat_text(raw.get("intro"), VIDEO_INTRO_LIMIT)
    if intro:
        out["intro"] = intro

    rows = raw.get("hotspots")
    hotspots: list[dict[str, Any]] = []
    for item in rows if isinstance(rows, list) else []:
        if isinstance(item, dict):
            at = _finite_number(item.get("t") if item.get("t") is not None
                                else item.get("at"))
            count = _finite_number(item.get("count"))
            row: dict[str, Any] = {}
            if at is not None:
                row["at"] = round(at, 1)
            if count is not None:
                row["count"] = int(count)
            label = _flat_text(item.get("at_label"), 12)
            if label:
                row["label"] = label
            emotion = _flat_text(item.get("emotion"), 12)
            if emotion:
                row["emotion"] = emotion
            sample = _flat_text(item.get("sample"), 40)
            if sample:
                row["sample"] = sample
            if row:
                hotspots.append(row)
        else:
            text = _flat_text(item, 60)
            if text:
                hotspots.append({"text": text})
        if len(hotspots) >= 4:
            break
    if hotspots:
        out["hotspots"] = hotspots

    comments = raw.get("hot_comments")
    hot_comments: list[str] = []
    for item in comments if isinstance(comments, list) else []:
        text = _flat_text(item.get("text") or item.get("content"), 80) \
            if isinstance(item, dict) else _flat_text(item, 80)
        if text and text not in hot_comments:
            hot_comments.append(text)
        if len(hot_comments) >= 3:
            break
    if hot_comments:
        out["hot_comments"] = hot_comments

    memes = raw.get("meme_hints")
    meme_hints = [_flat_text(item, 24) for item in (memes if isinstance(memes, list) else [])]
    meme_hints = [item for item in meme_hints if item][:6]
    if meme_hints:
        out["meme_hints"] = meme_hints
    return out


async def _derive_completion_async(
    prompt: str, *, max_tokens: int = DERIVE_MAX_TOKENS, timeout: float = DERIVE_TIMEOUT
) -> str | None:
    """只走宿主当前的 agent 路由（deepseek）做一次判断 + 生成。

    与 browser_history_insights/silent_decision.py 的 ``host_agent_completion``
    同款路径；任何导入 / 配置 / 超时 / provider 异常都 fail closed（返回 None），
    绝不把内部判断题丢给可见聊天去回答。
    """
    try:
        from utils.config_manager import get_config_manager
        from utils.llm_client import create_chat_llm_async
    except (ImportError, AttributeError):
        return None
    client = None
    try:
        manager = get_config_manager()
        await asyncio.wait_for(manager.aensure_region_resolved(), timeout=3.0)
        api = await asyncio.wait_for(manager.aget_model_api_config("agent"), timeout=4.0)
        if not isinstance(api, dict) or not str(api.get("model") or "").strip() \
                or not str(api.get("base_url") or "").strip():
            return None
        kwargs: dict[str, Any] = {}
        # 关掉隐藏推理（若宿主工厂明确支持）；不认识这个参数就不传，避免 provider 报错。
        try:
            params = inspect.signature(create_chat_llm_async).parameters
        except (TypeError, ValueError):
            params = {}
        if "thinking" in params:
            kwargs["thinking"] = {"type": "disabled"}
        elif "extra_body" in params:
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        elif "enable_thinking" in params:
            kwargs["enable_thinking"] = False
        client = await asyncio.wait_for(create_chat_llm_async(
            api["model"], api["base_url"], api.get("api_key", ""),
            provider_type=api.get("provider_type"), timeout=timeout,
            max_retries=0, max_completion_tokens=int(max_tokens), **kwargs,
        ), timeout=6.0)
        response = await asyncio.wait_for(
            client.ainvoke([{"role": "user", "content": prompt}]), timeout=timeout,
        )
        content = getattr(response, "content", None)
        return content if isinstance(content, str) else None
    except Exception:  # provider 会抛任意第三方异常：一律当「这次不接」
        return None
    finally:
        if client is not None:
            try:
                await asyncio.wait_for(client.aclose(), timeout=3.0)
            except Exception:
                pass


@neko_plugin
class HerHeartPlugin(NekoPluginBase):
    """她的心 —— 让她自己决定做什么、什么时候做。"""

    def __init__(self, ctx):
        super().__init__(ctx)
        self._root = Path(__file__).resolve().parent
        self._data_dir = self._root / "data"
        self._data_dir.mkdir(parents=True, exist_ok=True)
        self._state_file = self._data_dir / "state.json"
        self._log_file = self._data_dir / "decision_log.jsonl"
        self._inner_log_file = self._data_dir / "inner_log.jsonl"
        self._growth_file = self._data_dir / "experience_growth_v1.json"
        self._cursor_file = self._data_dir / "perception_cursor.json"
        # 活动记忆流游标（activity_stream.jsonl 的增量读位置）。
        self._activity_cursor: dict[str, int] = {}

        self._lock = threading.RLock()
        # tick 串行门：周期线程与 her_heart_choose 会并发进来，必须整轮互斥（体检 B1）。
        self._tick_gate = TickGate(TICK_LOCK_TIMEOUT)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cycles = 0
        # 心流层多拍（H10）：上一次节拍泵尝试发生在第几轮（同一轮不重复催）。
        self._beat_cycle_mark = -1
        self._last_tick: dict[str, Any] = {}
        self._engine_error = ""
        self._state = self._load_state()
        self._growth = None
        self._growth_error = ""
        self._growth_broken = False
        self._last_growth: dict[str, Any] = {}

        self._cursor = self._load_cursor()
        self._persona = ""
        self._last_perceptions: dict[str, Any] = {}
        self._last_memory: dict[str, Any] = {}
        self._last_mood: dict[str, Any] = {}
        # 心流层（2026-11-14 H02）：最近一拍的「心帧」，只给诊断 / 内心日志用。
        self._last_heart: dict[str, Any] = {}
        # 心流层性格参数（2026-11-14 H03）：plugin.toml 的 [heart] 段，启动/重载时读。
        self._heart_config: dict[str, Any] = {}
        # 因果来由层（因果记忆流）；懒加载，失败不影响主流程。
        self._causal = None
        self._last_causal: dict[str, Any] = {}
        self._last_delivery: list[dict] = []
        self._last_outlet_detail: list[dict] = []
        self._last_perception_errors: list[str] = []
        # 音乐 / 天气的只读感知缓存（缺口 D）；拿不到就是空，绝不编造。
        self._music_cache: dict[str, Any] = {"at": 0.0, "data": None}
        # 她**自己**最近一次 music.play 成功的曲子（2026-11-12）：
        # 用来区分「她在听歌」和「她自己放的歌」，避免把自播当成主人在听。
        self._last_self_play: dict[str, Any] = {}
        # 感知闸门的只读快照 + 素材指纹（只有「新出现」的东西才值得开口）。
        self._situation_cache: dict[str, Any] = {"at": 0.0, "data": {}}
        self._situation_seen: dict[str, str] = {}
        self._weather: dict[str, Any] = {
            "available": False, "condition": "", "text": "", "checked_at": 0.0,
        }
        self._weather_thread: threading.Thread | None = None

    # ---------------- 状态持久化（全量替换） ----------------

    def _load_state(self) -> dict[str, Any]:
        try:
            with self._state_file.open("r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                return loaded
        except FileNotFoundError:
            pass
        except Exception as exc:  # 坏文件不应拦住插件加载
            self.logger.warning("state.json unreadable: {}", type(exc).__name__)
        return copy.deepcopy(DEFAULT_STATE)

    def _save_state(self, state: dict[str, Any]) -> None:
        tmp = self._state_file.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        tmp.replace(self._state_file)

    def _load_cursor(self) -> dict[str, Any]:
        try:
            with self._cursor_file.open("r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            return loaded if isinstance(loaded, dict) else {}
        except Exception:
            return {}

    def _save_cursor(self) -> None:
        try:
            tmp = self._cursor_file.with_suffix(".json.tmp")
            with tmp.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(self._cursor, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            tmp.replace(self._cursor_file)
        except Exception:
            self.logger.warning("perception cursor not writable")

    def _append_log(self, record: dict[str, Any]) -> None:
        # 与 her_heart_action_outcome 的「回填旧记录」互斥：两边都按整文件写。
        with self._lock:
            with self._log_file.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    # ---------------- 原生只读客户端 ----------------

    def _main_client(self):
        from .engine.memory import HostReadOnlyClient, resolve_base_url

        base = resolve_base_url(
            "main", "MAIN_SERVER_PORT", 48911, "/api/characters/current_catgirl"
        )
        return HostReadOnlyClient(base, timeout=1.5)

    def _memory_client(self, persona: str):
        from .engine.memory import MemoryClient, resolve_base_url

        base = resolve_base_url(
            "memory", "MEMORY_SERVER_PORT", 48912, "/last_conversation_gap/her_heart_probe"
        )
        return MemoryClient(base, persona=persona, timeout=2.0)

    def _mood_client(self, main_base: str):
        """原生心境识别客户端；CSRF 令牌取自宿主插件服（同一宿主进程）。"""
        from .engine.memory import MoodClient, resolve_base_url

        csrf_base = resolve_base_url(
            "csrf", "USER_PLUGIN_SERVER_PORT", 48916, "/security/csrf-token"
        )
        return MoodClient(main_base, csrf_base_url=csrf_base, timeout=3.0)

    def _persona_name(self) -> str:
        if self._persona:
            return self._persona
        name = ""
        try:
            name = self._main_client().current_catgirl()
        except Exception:
            name = ""
        if not name:
            try:  # 宿主原生配置（qq_auto_reply 同款用法）
                from utils.config_manager import get_config_manager

                _, her_name, *_ = get_config_manager().get_character_data()
                name = str(her_name or "").strip()
            except Exception:
                name = ""
        if not name:
            for key in ("lanlan_name", "target_lanlan"):
                try:
                    name = str(self.ctx.get(key) or "").strip()
                except Exception:
                    name = ""
                if name:
                    break
        self._persona = name
        return name

    # ---------------- 感知（全部走宿主原生接口，只读） ----------------

    @staticmethod
    def _is_quiet_hours(now: float | None = None) -> bool:
        stamp = time.time() if now is None else now
        hour = datetime.fromtimestamp(stamp).hour
        if QUIET_START <= QUIET_END:
            return QUIET_START <= hour < QUIET_END
        return hour >= QUIET_START or hour < QUIET_END

    def _new_human_messages(self, fingerprint: str, messages: list) -> list[dict[str, Any]]:
        """用 fingerprint 当游标，取新增的人类发言 → ``[{text, msg_id, ts}]``。

        G1 幂等消费：游标记两样东西 —— 上次看到的人类消息标识（``recent_last_msg_id``
        只取它之后的新消息）和已消费标识集合（``consumed_msg_ids``，跨 tick / 重启
        兜底）。宿主把同一句「好呀」重复投递几次，也只有第一次会产生事件；
        首次运行（没有上一条标识）只记游标，不把历史消息当新事件。
        """
        if not fingerprint:
            return []
        previous = str(self._cursor.get("recent_fingerprint") or "")
        if fingerprint == previous:
            return []
        self._cursor["recent_fingerprint"] = fingerprint
        self._cursor["recent_seen_at"] = time.time()
        self._save_cursor()
        if not previous:  # 首次运行只记游标，不把旧消息当成新事件
            return []
        humans: list[tuple[str, str, float]] = []
        for msg in messages:
            if not isinstance(msg, dict) or str(msg.get("type")) != "human":
                continue
            text = _message_text(msg)
            if not text:
                continue
            msg_id, msg_ts = _message_identity(msg, text)
            humans.append((msg_id, text, msg_ts))
        if not humans:
            return []
        consumed = [str(x) for x in (self._cursor.get("consumed_msg_ids") or [])]
        last_seen = str(self._cursor.get("recent_last_msg_id") or "")
        pending = humans
        if last_seen:
            for index in range(len(humans) - 1, -1, -1):
                if humans[index][0] == last_seen:
                    pending = humans[index + 1:]
                    break
            else:
                pending = humans[-1:]
        else:
            # 升级后第一次：只认最后一条（与旧行为一致），不把历史消息全判一遍。
            pending = humans[-1:]
        fresh = [item for item in pending if item[0] not in consumed]
        self._cursor["recent_last_msg_id"] = humans[-1][0]
        if fresh:
            consumed.extend(item[0] for item in fresh)
            self._cursor["consumed_msg_ids"] = consumed[-CONSUMED_MSG_LIMIT:]
            self._save_cursor()
        return [
            {"text": text, "msg_id": msg_id, "ts": msg_ts}
            for msg_id, text, msg_ts in fresh
        ]

    def _new_human_texts(self, fingerprint: str, messages: list) -> list[str]:
        """兼容旧调用：只要文本。"""
        return [item["text"] for item in self._new_human_messages(fingerprint, messages)]

    def _recent_human_texts(self, messages: list, limit: int) -> list[str]:
        humans = [
            _message_text(msg)
            for msg in messages
            if isinstance(msg, dict) and str(msg.get("type")) == "human"
        ]
        humans = [text for text in humans if text]
        return humans[-max(int(limit), 0):] if humans else []

    @staticmethod
    def _previous_human_text(messages: list, first_new_id: str) -> str:
        """新增人类消息**之前**的那一条人类发言（无新增时取最近一条）。

        用来判断「上一句是不是在说我去忙了 / 去上班了」：如果上一句是道别或别的安排，
        主人这时候发消息不代表「回来了」，不能凭空判 ``user_return``。窗口里找不到
        对应新增消息时（本拍没有新发言 / 指纹对不上）退化成最近一条人类发言——
        宁可少报一次「回来了」，也不能凭空白事件。
        """
        humans: list[tuple[str, str]] = []
        for msg in messages or []:
            if not isinstance(msg, dict) or str(msg.get("type")) != "human":
                continue
            text = _message_text(msg)
            if not text:
                continue
            humans.append((_message_identity(msg, text)[0], text))
        for index, (msg_id, _text) in enumerate(humans):
            if msg_id == first_new_id:
                return humans[index - 1][1] if index > 0 else ""
        return humans[-1][1] if humans else ""

    def _perceptions(
        self,
        override: dict[str, Any] | None = None,
        *,
        previous_active: bool = False,
        previous_seen: bool = False,
        pending_asks: dict[str, Any] | None = None,
        extra_events: list[dict[str, Any]] | None = None,
        owner_state: str = "",
        permissions: dict[str, Any] | None = None,
        suspicion: float | None = None,
        silent_until_hit: bool = False,
        heart_episodes: list[dict[str, Any]] | None = None,
        heart_beat_due: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """返回 ``(payload, obs)``。

        ``obs`` 是本轮**私有**的观察快照；跑完整轮后再由调用方一次性写回
        ``self._last_*``。这样并发的两轮 tick 不会互相串观察、互相覆盖（体检 B1）。
        """
        from .engine.memory import build_query, derive_priors, emotion_to_mood

        now = time.time()
        persona = self._persona_name()
        main = self._main_client()
        memory_client = self._memory_client(persona)

        events: list[dict[str, Any]] = []
        perception_errors: list[str] = []
        gap = None
        try:
            gap = memory_client.conversation_gap()
        except Exception as exc:
            gap = None
            perception_errors.append("conversation_gap: %s" % type(exc).__name__)
        user_active = bool(gap is not None and gap <= USER_ACTIVE_WINDOW)

        fingerprint, messages = "", []
        previous_fingerprint = str(self._cursor.get("recent_fingerprint") or "")
        try:
            fingerprint, messages = main.recent_messages(persona)
        except Exception as exc:
            perception_errors.append("recent_messages: %s" % type(exc).__name__)
        new_items = self._new_human_messages(fingerprint, messages)
        new_humans = [item["text"] for item in new_items]

        previous_active = bool(previous_active)
        # 连发时以最新一句为准：「在吗」「我回来了」连发，回来的语义在最后一句。
        latest_new_text = new_items[-1]["text"] if new_items else ""
        previous_human = self._previous_human_text(
            messages, new_items[0]["msg_id"] if new_items else ""
        )
        # 「回来了」要有两样证据：① 这一拍真的出现了新的主人发言 —— 没有新发言，
        # 就没有「回来」这件事可观察（她自己回复让空窗变短不算）；② 新发言和上一句
        # 都不是「我还在上班 / 我先去忙」这类安排 —— 一边上班一边发消息不是回来；
        # 但只要新发言本身是明确的「我回来了 / 到家了」，就覆盖上一句的离开状态。
        away = "" if return_marker(latest_new_text) else (
            away_marker(previous_human) or away_marker(latest_new_text)
        )
        if previous_seen and not previous_active and user_active and new_items and not away:
            events.append({"type": "user_return", "text": "", "ts": now})
        for item in new_items:
            judged = judge_classify(item["text"])
            events.append({
                "type": str(judged.get("event_type") or "user_message"),
                "text": item["text"][:120],
                "ts": item["ts"] or now,
                "judge": judged,
                "reason_code": str(judged.get("reason_code") or ""),
                # G5：真实聊天文本来源 + 原话，是「同意」唯一可信的出处。
                "origin": "user_text",
                "evidence": item["text"][:120],
                "msg_id": item["msg_id"],
            })
        # 上一轮的真实执行回执，这一轮才回灌（B4：不自我反馈）。
        for extra in extra_events or []:
            if not isinstance(extra, dict) or not str(extra.get("type") or ""):
                continue
            event = {
                "type": str(extra.get("type"))[:40],
                "text": str(extra.get("text") or "")[:120],
                "ts": float(extra.get("ts") or now),
            }
            # 来源标记要跟着回执一起走：账本靠它区分宿主真实回执与合成 / 注入
            # 回执（合成的不许写账本、不许驱动真实动作）。
            if str(extra.get("origin") or ""):
                event["origin"] = str(extra.get("origin"))[:40]
            if extra.get("synthetic"):
                event["synthetic"] = True
            events.append(event)
        # 主人对挂起问句的明确回答 → accept / reject（B4：接通原本是死代码的反馈路径）。
        events.extend(feedback_events(new_items, pending_asks or {}, now))
        # 明确拒绝 / 推后句（先不唱 / 改天 / 累了…）：即使不是「短句表态」也能命中，
        # 把挂起的音乐问句按拒绝处理 —— 清掉挂起并进入更长退避，绝不继续催。
        events.extend(_music_refusal_events(new_items, pending_asks or {}, events, now))

        user_busy = False
        try:
            user_busy = main.proactive_mode() == "focus"
        except Exception as exc:
            perception_errors.append("proactive_mode: %s" % type(exc).__name__)

        memory_block: dict[str, Any] = {"priors": {}, "facts": []}
        override_events = override.get("events") if isinstance(override, dict) else None
        if not isinstance(override_events, list):
            override_events = []
        # 查询词只认**主人真人原话**（origin=user_text）。
        # 2026-11-12 断链 P0-8：旧实现无条件收录所有事件文本，上一轮的执行回执
        # （music.play:ok / music.play:fail）也被当成「主人最近说过的话」，
        # 实测 505 次采样里 505 条几乎全是回执 —— 她于是把播放回执当成主人在说话。
        user_texts = [
            str(e.get("text") or "")
            for e in list(events) + list(override_events)
            if str(e.get("text") or "").strip()
            and str(e.get("origin") or "") == "user_text"
        ]
        query_source = user_texts or new_humans or self._recent_human_texts(messages, QUERY_TEXT_LIMIT)
        query_text = build_query(query_source[-QUERY_TEXT_LIMIT:])
        last_human_text = str(query_source[-1] or "")[:120] if query_source else ""

        # 心境：宿主原生 POST /api/emotion/analysis（语义只读，不落库）。
        # 读不准 / 接口不可用 → mood 保持 None，绝不猜。
        native_mood = None
        mood_text = str(query_source[-1] or "").strip() if query_source else ""
        mood_detail: dict[str, Any] = {"ok": False, "error": "no text", "text": mood_text[:60]}
        if mood_text:
            try:
                mood_result = self._mood_client(main.base_url).analyze(mood_text)
            except Exception as exc:
                mood_result = {"ok": False, "error": type(exc).__name__}
            if mood_result.get("ok"):
                native_mood = emotion_to_mood(
                    mood_result.get("emotion"), mood_result.get("confidence")
                )
                mood_detail = {
                    "ok": True,
                    "emotion": mood_result.get("emotion"),
                    "confidence": round(float(mood_result.get("confidence") or 0.0), 3),
                    "text": mood_text[:60],
                    "mood": native_mood,
                }
            else:
                mood_detail = {
                    "ok": False,
                    "error": str(mood_result.get("error") or ""),
                    "text": mood_text[:60],
                }
                perception_errors.append("emotion_analysis: %s" % mood_detail["error"])
        memory_detail: dict[str, Any] = {"ok": False, "persona": persona, "error": "empty query"}
        if query_text:
            result = memory_client.query(query_text, limit=6)
            if result.get("ok"):
                memory_block["facts"] = [
                    {
                        "text": str(item.get("text") or ""),
                        "score": float(item.get("score") or 0.0),
                        "tier": str(item.get("tier") or ""),
                        "entity": str(item.get("entity") or ""),
                    }
                    for item in result.get("results", [])
                ]
                derived = derive_priors(memory_block["facts"])
                memory_block["priors"] = derived["priors"]
                memory_detail = {
                    "ok": True,
                    "persona": persona,
                    "query": query_text,
                    "hits": len(memory_block["facts"]),
                    "priors": derived["priors"],
                    "matched": derived["matched"][:3],
                    "top": [fact["text"][:70] for fact in memory_block["facts"][:3]],
                }
            else:
                memory_detail = {
                    "ok": False,
                    "persona": persona,
                    "query": query_text,
                    "error": str(result.get("error") or ""),
                }
                perception_errors.append("query_memory: %s" % memory_detail["error"])

        payload: dict[str, Any] = {
            "user_active": user_active,
            "user_busy": user_busy,
            "quiet_hours": self._is_quiet_hours(now),
            # 原生心境（emotion → valence/arousal）；读不到就是 None，不伪造。
            "mood": native_mood,
            "events": events,
            "memory": memory_block,
            # 心流层性格参数（2026-11-14 H03）：plugin.toml [heart] 段，缺省空段
            # → 心层按 0.5 / real 跑。
            "heart_config": (dict(self._heart_config)
                             if isinstance(self._heart_config, dict) else {}),
        }
        # 心流层多拍（2026-11-14 H10）：节拍泵到点发起的「补一拍」。
        # 心层只在它为真时才动 heart["beats"]；普通拍看不到这个键。
        if heart_beat_due:
            payload["heart_beat_due"] = True
        # 权限表（《为她所控》）：开关开 = 长期同意她只读访问 / 收集。
        if isinstance(permissions, dict):
            payload["permissions"] = {
                "ok": bool(permissions.get("ok")),
                "tier": str(permissions.get("tier") or ""),
                "switches": dict(permissions.get("switches") or {}),
                "path": str(permissions.get("path") or ""),
            }
        mood_source = "native://api/emotion/analysis" if native_mood else "none"
        # 调用方注入的观察先消毒：非 dict / 脏 memory / 坏 mood 一律丢弃，绝不进引擎（体检 B3）。
        clean_override = sanitize_perception_override(override)
        if clean_override:
            for key in ("user_active", "user_busy", "quiet_hours", "mood", "memory",
                        "heart_probe"):
                if key in clean_override:
                    payload[key] = clean_override[key]
            if "mood" in clean_override:
                mood_source = "override"
            if "events" in clean_override:
                # G5 反绕过：``/choose`` 注入的事件一律标成 override —— 出处字段由调用方
                # 任意填写，它不能把自己写成 ``origin="user_text"`` 来冒充主人亲口答应。
                # 原样保留在 ``claimed_origin`` 里，联调照样看得见调用方声称了什么。
                payload["events"] = [
                    dict(item, origin="override",
                         claimed_origin=str(item.get("origin") or ""))
                    for item in clean_override["events"]
                    if isinstance(item, dict)
                ]

        # 注入事件也补 L2/L3/L4 判定（反馈类事件不重判），decision_log.judge 才说得清来由。
        enriched: list[dict[str, Any]] = []
        for event in payload.get("events") or []:
            if not isinstance(event, dict):
                continue
            item = dict(event)
            kind = str(item.get("type") or "").strip()
            text = str(item.get("text") or "").strip()
            if text and kind not in _L1_EVENT_TYPES and not isinstance(item.get("judge"), dict):
                judged = judge_classify(text)
                item["judge"] = judged
                item["reason_code"] = str(judged.get("reason_code") or item.get("reason_code") or "")
                if kind in _GENERIC_EVENT_TYPES:
                    item["type"] = str(judged.get("event_type") or kind)
            enriched.append(item)
        payload["events"] = enriched

        # 注意力路由：给事件打 attention_score 并稳定排序（全部保留，不丢反馈事件）。
        payload["events"] = self._rank_events(
            payload.get("events") or [], now=now, hint=last_human_text,
            quiet=bool(payload.get("quiet_hours")),
        )

        # 感知闸门（2026-11-11）：屏幕 / 声音 / 视频 / 在场，每 90 秒只读采一眼。
        # 演示 / 测试注入（override）不掺真实感知，保持可复现。
        if mood_source != "override":
            try:
                situation = self._situation(now, permissions=permissions)
            except Exception as exc:
                situation = {}
                perception_errors.append("situation: %s" % type(exc).__name__)
            if situation:
                payload["situation"] = situation
            # 主动感知（2026-11-12）：主人这一拍真说了话，就现取一份不缓存的窗口快照，
            # 静默注入上下文，让她不用主人提醒也知道屏幕现状（如「QQ 关没关」）。
            if _has_user_text(payload.get("events")):
                try:
                    self._inject_presence_snapshot(permissions=permissions)
                except Exception as exc:
                    perception_errors.append("presence_snapshot: %s" % type(exc).__name__)

        # 多来源心境：原生情绪可用时合成（读不到就保持 None，绝不猜）；
        # forever_companion 的连续心境只读接入——两路都有 → mood_engine 里
        # 0.5/0.5 融合；只有陪伴核心有信号 → 由它单独合成（跨时间情绪延续）；
        # 陪伴核心不可达 → 与旧行为逐字一致。
        had_native_mood = isinstance(payload.get("mood"), dict)
        companion = None if mood_source == "override" else self._companion_affect()
        # 心流层陪伴联动（2026-11-14 H13）：只把 action id 与最近三个 valence 样本
        # 放进 payload；signals 读它们喂 step [S9]，不直接改 mood / 不产生动作。
        if companion is not None:
            payload["companion_action"] = str(companion.get("action") or "")
            payload["companion_valence_history"] = self._companion_valence_history(
                companion, now)
            payload["companion"] = {
                "action": str(companion.get("action") or ""),
                "label": str(companion.get("label") or ""),
                "valence": round(float(companion.get("valence") or 0.0), 4),
                "arousal": round(float(companion.get("arousal") or 0.0), 4),
                "updated_at": companion.get("updated_at"),
            }
        # 在场状态（第五期沉默加速的守卫）：browser presence 的只读状态，读不到就是 ""。
        situation_now = payload.get("situation") if isinstance(payload.get("situation"), dict) else {}
        parts_now = situation_now.get("parts") if isinstance(situation_now.get("parts"), dict) else {}
        presence_part = parts_now.get("presence") if isinstance(parts_now.get("presence"), dict) else {}
        presence_state = str(presence_part.get("state") or "")
        # 断链 P2-1：主人此刻在不在电脑前（决定「要不要追、要不要积怨」）。
        at_computer = presence_state in OWNER_AT_COMPUTER_STATES
        # 屏幕情境判定（2026-11-13）：只在「有挂起问句、且到了该追问的点」时算一次，
        # 直接用本拍已采到的窗口清单（零额外调用、不调辅助模型）。
        screen_scene, scene_reason = self._probe_screen_scene(
            parts_now, pending_asks, now)
        if mood_source != "override" and (had_native_mood or companion is not None):
            try:
                payload["mood"] = self._enrich_mood(
                    payload["mood"] if had_native_mood else None,
                    now=now, gap=gap,
                    owner_returned=any(
                        isinstance(e, dict) and str(e.get("type")) == "user_return"
                        and str(e.get("origin") or "") != "override"
                        for e in payload.get("events") or []
                    ),
                    activity_hint=last_human_text,
                    # 语义层主人状态（working / home / sleeping / unknown，来自上一轮
                    # engine state 的 owner.state）：在上班 / 睡下时不计「被冷落」，
                    # 也不凭计时写「你回来了」。
                    owner_state=owner_state,
                    emotion=str(mood_detail.get("emotion") or ""),
                    confidence=float(mood_detail.get("confidence") or 0.0),
                    user_active=bool(payload.get("user_active")),
                    persona=persona,
                    companion=companion,
                    # 怀疑系统第五期：把 state["suspicion"]（引擎上一拍写的连续值）
                    # 接进 mood_engine；「对不上」条数取上一拍 derive 的证据对照结果。
                    suspicion=suspicion,
                    evidence_mismatch=self._derive_evidence_mismatch(),
                    presence_state=presence_state,
                    # 心流层（H06）：上一拍的片段（base_state 是这一拍开跑前的快照，
                    # 滞后一拍；mood 由这一拍感知阶段合成，先用心里的存量，不抢跑）。
                    episodes=heart_episodes,
                )
                if had_native_mood:
                    mood_source = "native://api/emotion/analysis+mood_engine"
                else:
                    mood_source = "forever_companion://companion_affect_state"
                    mood_detail = {"ok": True, "source": mood_source, "text": mood_text[:60]}
                mood_detail.update({
                    "source": mood_source,
                    "mood": payload["mood"].get("mood"),
                    "mood_zh": payload["mood"].get("mood_zh"),
                    "strength": payload["mood"].get("strength"),
                    "attitude_to_owner": payload["mood"].get("attitude_to_owner"),
                    "tone_hint": payload["mood"].get("tone_hint"),
                    "tendencies": payload["mood"].get("tendencies"),
                    "sources": payload["mood"].get("sources"),
                    "lens": payload["mood"].get("lens"),
                    "companion": payload["mood"].get("companion"),
                    "mixed": payload["mood"].get("mixed"),
                    "mixed_phrase": payload["mood"].get("mixed_phrase"),
                })
            except Exception as exc:
                perception_errors.append("mood_enrich: %s" % type(exc).__name__)

        # 缺口 D-a：宿主音乐插件此刻在放的歌 → sources 里的「music」来源。
        # 调用方注入的演示心境（override）不掺入真实感知，保持可复现。
        if (mood_source != "override" and isinstance(payload.get("mood"), dict)
                and payload["mood"]):
            try:
                payload["mood"] = self._apply_music_source(payload["mood"], now)
                mood_detail["sources"] = payload["mood"].get("sources")
                mood_detail["music"] = payload["mood"].get("music")
            except Exception as exc:
                perception_errors.append("music_source: %s" % type(exc).__name__)

        # 因果来由：事件落进她的记忆流；够阈值就生成「因为…所以…」并连同候选
        # 交给 choice。层不可用 / 没有产出时 payload 不加键（下游逐字不变）。
        causal_detail: dict[str, Any] = {}
        try:
            causal_detail = self._causal_round(
                payload.get("events") or [], payload.get("mood"), last_human_text, now,
            )
        except Exception as exc:
            perception_errors.append("causal: %s" % type(exc).__name__)
        if causal_detail and (
            causal_detail.get("priors") or causal_detail.get("candidates")
        ):
            payload["causal"] = {
                "priors": dict(causal_detail.get("priors") or {}),
                "candidates": list(causal_detail.get("candidates") or []),
            }

        # 怀疑系统第三期：活动记忆流回喂给引擎（第二期「偏离检测」的实机触发点）。
        # 只放进 payload（choice_tick 从 payload 读），不进 obs 观察快照——
        # 避免 decision_log 每拍多记 60 条；读不到 / 空流 → []，既有路径逐字不变。
        # 演示 / 测试注入（override）不掺真实感知，保持可复现。
        activity_records: list[dict[str, Any]] = []
        if mood_source != "override":
            try:
                from .engine import activity_stream

                tail = activity_stream.read_tail(
                    limit=60, path=self._data_dir / "activity_stream.jsonl")
                if isinstance(tail, list):
                    activity_records = tail
            except Exception as exc:
                perception_errors.append("activity_feed: %s" % type(exc).__name__)
        payload["activity_records"] = activity_records

        memory_out = payload.get("memory") if isinstance(payload.get("memory"), dict) else {}
        obs = {
            "perceptions": {
                "user_active": payload["user_active"],
                "user_busy": payload["user_busy"],
                "quiet_hours": payload["quiet_hours"],
                "mood": payload["mood"],
                "mood_source": mood_source,
                "last_human_text": last_human_text,
                "event_types": [str(e.get("type")) for e in payload["events"]],
                "events": [
                    {
                        "type": str(e.get("type") or ""),
                        "text": str(e.get("text") or "")[:120],
                        "reason_code": str(e.get("reason_code") or ""),
                        "judge": e.get("judge") if isinstance(e.get("judge"), dict) else {},
                        # G1/G5：判定出处随观察快照落进 decision_log，重复投递可追溯。
                        "origin": str(e.get("origin") or ""),
                        "claimed_origin": str(e.get("claimed_origin") or ""),
                        "evidence": str(e.get("evidence") or "")[:120],
                        "msg_id": str(e.get("msg_id") or ""),
                    }
                    for e in payload["events"]
                    if isinstance(e, dict)
                ],
                "errors": list(perception_errors),
                "memory_priors": dict(memory_out.get("priors") or {}),
                "memory_hits": len(memory_out.get("facts") or []),
                "memory_query": str(memory_detail.get("query") or ""),
                "persona": persona,
                "gap_seconds": gap,
                # 主人状态（语义层）：away = 这一拍的话（或上一句）还是「我在上班 /
                # 我先去忙」，这一拍没新发言也算不了「回来了」；active = 10 分钟内有对话。
                "owner_state": "away" if away else ("active" if payload["user_active"] else "unknown"),
                "previous_human": previous_human[:60],
                # 在场（断链 P2-1）：主人此刻在不在电脑前。决策引擎用它决定
                # 「在 → 可以轻追一次／不在 → 不追不积怨，留话等回来」。
                "at_computer": bool(at_computer),
                # 屏幕情境（2026-11-13）：追问分支按它在 A~E 里选路。
                "screen_scene": str(screen_scene or ""),
                "screen_scene_reason": str(scene_reason or ""),
                # 「不理你」（2026-11-13）：上一拍引擎状态里的静默标记，交给出口压制。
                "silent_until_hit": bool(silent_until_hit),
                # 感知面：屏幕 / 声音 / 视频 / 在场。必须放在 perceptions 里 ——
                # 引擎拿到的是 obs["perceptions"]，放在 obs 顶层它就永远看不到。
                "situation": payload.get("situation") or {},
            },
            "mood": mood_detail,
            "memory": memory_detail,
            "causal": causal_detail,
            "errors": list(perception_errors),
            "persona": persona,
            "new_human_texts": list(new_humans),
            # 主动接话的上下文：最近 6 条人类发言（从旧到新），只喂给派生判断，
            # 不进引擎、不落 decision_log 的私密区。
            "recent_dialog": self._recent_human_texts(messages, 6),
            # 出声互斥的观察面（不是计时）：这一拍有没有新的主人发言、聊天有没有变化、
            # 最后一条是谁说的。SpeechGate 只用这三样判断「她刚说完 / 对话进行中」。
            "new_human": bool(new_items),
            "chat_changed": bool(fingerprint) and fingerprint != previous_fingerprint,
            "last_msg_type": str(messages[-1].get("type") or "") if messages else "",
            "chat_fingerprint": str(fingerprint or ""),
            # 权限面：这一拍开关表读到什么、哪些只读任务被授权（decision_log 可核对）。
            "permission": self._permission_digest(permissions),
            # 感知面：屏幕 / 声音 / 视频 / 在场（decision_log 可核对为什么开口）。
            "situation": payload.get("situation") or {},
        }
        return payload, obs

    # ---------------- 情感建模 / 成长账本（搬自「为她所想」） ----------------

    def _rank_events(self, events: list, *, now: float, hint: str = "", quiet: bool = False) -> list:
        """给事件打 attention_score 并稳定排序；只加字段，不删除任何事件。"""
        try:
            from .engine.salience import score as salience_score
        except Exception:
            return list(events)
        attention = {"pace": "quiet" if quiet else "balanced",
                     "topics": [str(hint or "")] if hint else []}
        scored = []
        for index, event in enumerate(events):
            if not isinstance(event, dict):
                continue
            item = dict(event)
            try:
                item["attention_score"] = salience_score(
                    {"kind": "event." + str(item.get("type") or ""),
                     "summary": str(item.get("text") or ""),
                     "observed_at": item.get("ts"),
                     "event_id": "her_heart:%d" % index,
                     "epistemic_status": "observed"},
                    attention=attention, now=now,
                )
            except Exception:
                item["attention_score"] = 0.0
            scored.append(item)
        scored.sort(
            key=lambda e: (-float(e.get("attention_score") or 0.0), -float(e.get("ts") or 0.0))
        )
        return scored

    def _companion_affect(self) -> dict | None:
        """读 forever_companion 的连续心境（只读、同步、软失败）。

        跨插件约定：``registry.call_entry("forever_companion:companion_affect_state")``，
        返回值可能是 awaitable；周期线程/入口线程都没有运行中的事件循环，这里用
        ``asyncio.run`` 消费（与 ``_push`` 同款降级：RuntimeError 时另开 loop）。
        任何异常 / 超时 / 形状不符 → None，绝不让陪伴核心的故障影响她的决策。

        只有 ``affect_updated_at > 0``（真的被喂过心情信号）才算有信号：从没有过
        心情的陪伴核心不该被当成「此刻心情中性」去稀释原生情绪。
        """
        registry = getattr(self, "plugins", None) or getattr(
            getattr(self, "ctx", None), "plugins", None
        )
        call_entry = getattr(registry, "call_entry", None)
        if not callable(call_entry):
            return None
        try:
            try:
                maybe = call_entry("forever_companion:companion_affect_state", {}, timeout=2.0)
            except TypeError:
                # 旧 SDK 的动态代理可能不收 timeout 关键字。
                maybe = call_entry("forever_companion:companion_affect_state", {})
            if inspect.isawaitable(maybe):
                try:
                    maybe = asyncio.run(maybe)
                except RuntimeError:
                    loop = asyncio.new_event_loop()
                    try:
                        maybe = loop.run_until_complete(maybe)
                    finally:
                        loop.close()
            data = getattr(maybe, "value", maybe)
            if not isinstance(data, dict) or not data.get("ok"):
                return None
            affect = data.get("affect") if isinstance(data.get("affect"), dict) else {}
            try:
                updated_at = float(data.get("affect_updated_at") or 0.0)
                valence = float(affect.get("valence"))
                arousal = float(affect.get("arousal"))
                as_of = float(data.get("as_of") or 0.0)
            except (TypeError, ValueError):
                return None
            if updated_at <= 0.0 or not (math.isfinite(valence) and math.isfinite(arousal)):
                return None
            lanlan = str(data.get("lanlan") or "")
            if lanlan and self._persona and lanlan != self._persona:
                # 宿主切换角色的瞬间两端可能解析到不同角色：宁可不融，也不混角色。
                return None
            action = data.get("action") if isinstance(data.get("action"), dict) else {}
            return {
                "valence": max(-1.0, min(1.0, valence)),
                "arousal": max(0.0, min(1.0, arousal)),
                "updated_at": updated_at,
                "as_of": as_of,
                "lanlan": lanlan,
                "action": str(action.get("action") or ""),
                "label": str(action.get("label") or ""),
                # 关系姿态锚点（2026-11-11 第二期）：她正在为什么在意 + 最近心境史
                "action_reason": str(action.get("reason") or "")[:200],
                "history": list(data.get("history") or [])[-8:],
            }
        except Exception:
            return None

    def _companion_valence_history(self, companion: dict | None, now: float) -> list:
        """陪伴 valence 的逐拍序列（H13）：只留最近三个样本，只存在内存里。

        连续两拍上升需要三段值（两段都在涨）。同一拍里宿主可能多次取 payload，
        一秒内只记一次，免得同值重复把真正的趋势挤出窗口。读不到 / 脏值按 0 记，
        不影响决策（arc 回暖信号另外要求 ``opened_at>0``）。
        """
        if not isinstance(companion, dict):
            return []
        seq = getattr(self, "_companion_valence_seq", None)
        if not isinstance(seq, list):
            seq = []
        try:
            last_at = float(getattr(self, "_companion_valence_at", 0.0) or 0.0)
        except (TypeError, ValueError):
            last_at = 0.0
        try:
            stamp = float(now)
        except (TypeError, ValueError):
            stamp = 0.0
        try:
            value = round(max(-1.0, min(1.0, float(companion.get("valence") or 0.0))), 4)
        except (TypeError, ValueError):
            value = 0.0
        if stamp - last_at >= 1.0:
            seq = (seq + [value])[-3:]
            self._companion_valence_seq = seq
            self._companion_valence_at = stamp
        else:
            seq = seq[-3:]
            self._companion_valence_seq = seq
        return list(seq)

    # ---------------- 跨插件只读输入（音乐 / 天气，缺口 D） ----------------

    def _registry(self):
        return getattr(self, "plugins", None) or getattr(
            getattr(self, "ctx", None), "plugins", None
        )

    def _call_entry(self, entry_id: str, args: dict | None = None, timeout: float = 2.0):
        """跨插件入口调用（同步风格）；不可用 / 失败 / 超时一律返回 None。"""
        call_entry = getattr(self._registry(), "call_entry", None)
        if not callable(call_entry):
            return None
        try:
            # 先用 inspect.signature 看清代理到底收不收 timeout，再决定传不传；
            # 签名拿不到（C 扩展 / 包装对象）就按「收」处理，由下面 TypeError 兜底。
            # 这里是跨插件调用唯一的参数出口：后端签名漂移只影响一次调用，
            # 不会把异常带进决策 tick。
            kwargs: dict[str, Any] = {}
            try:
                params = inspect.signature(call_entry).parameters
            except (TypeError, ValueError):
                params = {}
            if (not params
                    or "timeout" in params
                    or any(p.kind is inspect.Parameter.VAR_KEYWORD
                           for p in params.values())):
                kwargs["timeout"] = timeout
            try:
                maybe = call_entry(entry_id, args or {}, **kwargs)
            except TypeError:  # 旧 SDK 代理不收 timeout
                maybe = call_entry(entry_id, args or {})
            if inspect.isawaitable(maybe):
                try:
                    maybe = asyncio.run(maybe)
                except RuntimeError:
                    loop = asyncio.new_event_loop()
                    try:
                        maybe = loop.run_until_complete(maybe)
                    finally:
                        loop.close()
            return getattr(maybe, "value", maybe)
        except Exception:
            return None

    # ---------------- 心思流只读执行（H14） ----------------

    @staticmethod
    def _thought_result(
        request: dict[str, Any],
        ok: bool,
        items: list[dict[str, Any]] | None = None,
        verdict: str = "neutral",
        error: str = "",
    ) -> dict[str, Any]:
        return {
            "req_id": str(request.get("id") or ""),
            "kind": str(request.get("kind") or ""),
            "ok": bool(ok),
            "items": list(items or []),
            "verdict": str(verdict or "neutral"),
            "error": str(error or ""),
        }

    def _execute_heart_thoughts(
        self, requests: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """这一拍的心思请求 → 只读结果。

        只读约定（PLAN H14）：recall.* 读现有只读客户端 / 活动流 / 日记只读入口；
        replay 只重判原话；imagine / self.check 不做任何 IO。任何失败都是软失败
        （``ok=false + error``），绝不打断决策 tick，也绝不写宿主数据。
        """
        results: list[dict[str, Any]] = []
        for request in requests:
            if not isinstance(request, dict):
                continue
            kind = str(request.get("kind") or "")
            if kind not in _HEART_THOUGHT_KINDS:
                results.append(self._thought_result(
                    request, False, error="unknown kind:%s" % (kind or "?")))
                continue
            try:
                results.append(self._run_heart_thought(request, kind))
            except Exception as exc:  # 软失败：结果里写明原因，决策照跑
                results.append(self._thought_result(
                    request, False, error="%s: %s" % (type(exc).__name__, exc)))
        return results

    def _run_heart_thought(self, request: dict[str, Any], kind: str) -> dict[str, Any]:
        query = str(request.get("query") or "").strip()
        if kind == "imagine":
            text = query or "以后会怎样"
            return self._thought_result(
                request, True,
                items=[{"text": "想象：" + text[:120], "ts": time.time(),
                        "source": "imagine"}])
        if kind == "self.check":
            text = query or "我到底在在意什么"
            return self._thought_result(
                request, True,
                items=[{"text": "自问：" + text[:120], "ts": time.time(),
                        "source": "self.check"}])

        if kind == "replay":
            # 重判原话：只读纯函数，不写任何东西。verdict 留给 H15 回灌时细判。
            if not query:
                return self._thought_result(request, False, error="没有可重想的原话")
            judged = judge_classify(query)
            return self._thought_result(
                request, True,
                items=[{"text": query[:120], "ts": 0.0, "source": "replay",
                        "labels": judged}],
                verdict="neutral")

        if kind == "recall.timeline":
            from .engine import activity_stream

            tail = activity_stream.read_tail(
                limit=5, path=self._data_dir / "activity_stream.jsonl")
            items = []
            for row in tail:
                if not isinstance(row, dict):
                    continue
                app = str(row.get("app") or "").strip()
                title = str(row.get("title") or "").strip()
                text = ("%s：%s" % (app, title)).strip("：") or str(
                    row.get("media") or "").strip()
                if not text:
                    continue
                items.append({
                    "text": text[:120],
                    "ts": round(float(row.get("ts") or 0.0), 3),
                    "source": "timeline",
                })
            if not items:
                return self._thought_result(
                    request, False, error="活动记录里没翻到")
            return self._thought_result(request, True, items=items[:5])

        if kind == "recall.diary":
            data = self._call_entry(
                "forever_companion:get_diary",
                {"limit": 3, "offset": 0, "scope": "recent"},
                timeout=2.0,
            )
            rows = data.get("items") if isinstance(data, dict) else None
            items = []
            for row in rows or []:
                if not isinstance(row, dict):
                    continue
                text = str(row.get("entry") or row.get("text")
                           or row.get("quote") or "").strip()
                if not text:
                    continue
                items.append({"text": text[:120],
                              "ts": round(_timestamp_value(row.get("ts")), 3),
                              "source": "diary"})
            if not items:
                return self._thought_result(
                    request, False, error="日记没读到")
            return self._thought_result(request, True, items=items[:3])

        # recall.chat：最近对话 + 记忆检索，均为只读客户端（不写 recent.json）。
        persona = self._persona_name()
        items: list[dict[str, Any]] = []
        try:
            _, messages = self._main_client().recent_messages(persona)
        except Exception:
            messages = []
        # 只收主人真正说过的话：recent_<persona>.json 同时含 human 与 ai 条目，
        # 不过滤会把她自己的回复当成「主人原话」写进 evidence（返工应补项 ③）。
        humans = [
            message for message in messages or []
            if isinstance(message, dict) and str(message.get("type")) == "human"
        ]
        for message in humans[-6:]:
            text = _message_text(message)
            if not text:
                continue
            _, stamp = _message_identity(message, text)
            items.append({"text": text[:120], "ts": round(float(stamp or 0.0), 3),
                          "source": "chat"})
        if query:
            try:
                found = self._memory_client(persona).query(
                    query, limit=3, budget_ms=800)
            except Exception:
                found = {}
            for fact in (found.get("results") if isinstance(found, dict) else None) or []:
                if not isinstance(fact, dict):
                    continue
                text = str(fact.get("text") or "").strip()
                if not text:
                    continue
                items.append({
                    "text": text[:120],
                    "ts": round(_timestamp_value(
                        fact.get("created_at")
                        or fact.get("event_start_at")
                        or fact.get("ts")), 3),
                    "source": "memory",
                })
        if not items:
            return self._thought_result(request, False, error="聊天里没翻到")
        return self._thought_result(request, True, items=items[:6])

    # ---------------- 权限桥（《为她所控》开关 → info.* 只读收集） ----------------

    def _permission_snapshot(self) -> dict[str, Any]:
        """每拍读一次开关表；任何失败都按「未授权」返回，绝不猜。"""
        failure = {"ok": False, "switches": {}, "tier": "hell", "path": ""}
        try:
            from .engine.permission_bridge import snapshot
        except Exception as exc:
            return dict(failure, error="bridge_missing:%s" % type(exc).__name__,
                        loaded_at=time.time())
        try:
            shot = snapshot()
        except Exception as exc:
            return dict(failure, error="%s: %s" % (type(exc).__name__, exc),
                        loaded_at=time.time())
        if not isinstance(shot, dict):
            return dict(failure, error="bridge_bad_snapshot", loaded_at=time.time())
        shot["loaded_at"] = time.time()
        return shot

    def _permission_digest(self, shot: dict[str, Any] | None) -> dict[str, Any]:
        """decision_log 用：哪些任务被授权 / 未被授权（只记动作名与开关名）。"""
        try:
            from .engine.permission_bridge import INFO_TASKS, grant
        except Exception:
            return {"ok": False, "error": "bridge_missing"}
        shot = shot if isinstance(shot, dict) else {}
        switches = shot.get("switches") if isinstance(shot.get("switches"), dict) else {}
        allowed, denied = [], []
        for action in INFO_TASKS:
            result = grant(action, switches)
            (allowed if result.get("allowed") else denied).append(action)
        return {
            "ok": bool(shot.get("ok")),
            "error": str(shot.get("error") or ""),
            "tier": str(shot.get("tier") or ""),
            "path": str(shot.get("path") or ""),
            "switches_on": sorted(key for key, value in switches.items() if value),
            "tasks_allowed": allowed,
            "tasks_denied": denied,
        }

    @staticmethod
    def _info_result(result: Any) -> tuple[bool, str]:
        """把跨插件入口的回执压成 ``(ok, 一句能落记忆的摘要)``。"""
        if isinstance(result, dict):
            status = str(result.get("status") or "").strip().lower()
            if status in ("denied", "unavailable", "error"):
                return False, str(result.get("message") or status)[:120]
            if result.get("ok") is False:
                return False, str(result.get("summary") or result.get("message")
                                 or result.get("error") or "未取得结果")[:120]
            summary = str(result.get("summary") or result.get("message") or "")
            if not summary:
                events = result.get("events") if isinstance(result.get("events"), list) else []
                if events and isinstance(events[0], dict):
                    summary = str(events[0].get("summary") or "")
            return True, (summary or "已取回结果")[:120]
        if isinstance(result, str):
            return True, result[:120]
        if result is None:
            return False, "入口没有回执"
        return True, "已取回结果"

    def _collect_info(self, action: dict[str, Any]) -> tuple[bool, str]:
        """执行一条 info.* 只读收集：只走既有跨插件只读入口。"""
        try:
            from .engine.permission_bridge import task_for
        except Exception:
            return False, "权限桥不可用"
        name = str(action.get("action") or "")
        task = task_for(name)
        if not task:
            # 该类没有执行入口：如实记成遗留项，绝不另造通道。
            return False, "该类无执行入口"
        args = dict(task.get("args") or {})
        query = str(action.get("query") or "").strip()
        if query and "query" in args:
            args["query"] = query
        result = self._call_entry(str(task.get("entry") or ""), args,
                                  timeout=INFO_COLLECT_TIMEOUT)
        return self._info_result(result)

    def _record_info_memory(self, action: str, ok: bool, detail: str) -> None:
        """收集结果写进她的记忆（成长账本 experience；失败只 warning）。"""
        ledger = self._growth_ledger()
        if ledger is None:
            return
        try:
            from .engine.permission_bridge import task_for

            task = task_for(action) or {}
            what = "我自己去%s：%s" % (task.get("desc") or action, "完成" if ok else "没成功")
            if detail:
                what += "（%s）" % detail[:80]
            ledger.record_experience(
                what_happened=what[:300],
                source="self_action",
                appraisal=str(detail or "")[:160],
                significance="low",
                tags=["info", str(task.get("category") or "collect")],
                evidence_refs=["decision_log:%s" % self._log_file.name],
                evidence_confidence=0.7,
                validity="past_event",
            )
        except Exception as exc:
            # 账本写满 / 内容被判定敏感都不影响收集本身；原因留在插件日志里。
            self.logger.warning("info collect memory write failed: %s", str(exc)[:160])

    def _settle_info(self, state: dict[str, Any], actions: list[dict[str, Any]],
                     delivered: list[dict[str, Any]]) -> dict[str, Any]:
        """执行回执 → 收集任务状态机（initiated → done/failed）+ 落记忆。"""
        try:
            from .engine.permission_bridge import settle
        except Exception:
            return state
        if not isinstance(state, dict) or not isinstance(state.get("info"), dict):
            return state
        outcomes: dict[str, tuple[bool, str]] = {}
        for item in delivered or []:
            if not isinstance(item, dict) or str(item.get("kind")) != "info_collect":
                continue
            receipt = item.get("receipt") if isinstance(item.get("receipt"), dict) else {}
            outcomes[str(item.get("action") or "")] = (
                not bool(receipt.get("degraded")), str(receipt.get("detail") or ""))
        info = state["info"]
        for item in actions or []:
            if not isinstance(item, dict) or str(item.get("type")) != "do":
                continue
            name = str(item.get("action") or "")
            if not name.startswith("info.") or name not in outcomes:
                continue
            ok, detail = outcomes[name]
            info = settle(info, name, ok=ok, detail=detail, now=time.time())
            self._record_info_memory(name, ok, detail)
        state["info"] = info
        return state

    # ---------------- 感知闸门：屏幕 / 声音 / 视频 / 在场 ----------------

    def _parse_windows(self, result: Any) -> dict[str, Any] | None:
        """cog_observe_v1(window.list) → {"windows": [...], "total": n}；不可用返回 None。"""
        if not isinstance(result, dict) or result.get("status") != "ok":
            return None
        observations = result.get("observations")
        if not isinstance(observations, list) or not observations:
            return None
        first = observations[0] if isinstance(observations[0], dict) else {}
        features = first.get("features") if isinstance(first.get("features"), dict) else {}
        rows = []
        for row in (features.get("windows") or [])[:40]:
            if not isinstance(row, dict):
                continue
            rows.append({
                "app": str(row.get("app") or "")[:60],
                "title": str(row.get("title") or "")[:120],
                "minimized": bool(row.get("minimized")),
                "foreground": bool(row.get("foreground")),
            })
        return {"windows": rows, "total": int(features.get("total") or len(rows))}

    def _situation(self, now: float | None = None, *,
                   permissions: dict[str, Any] | None = None) -> dict[str, Any]:
        """每拍只读地采一眼「她现在所处的世界」，失败一律软降级。

        来源（全部是别的插件已经提供的只读状态，不新增任何权限）：
        - 屏幕：``browser_history_insights:cog_observe_v1`` 的 ``window.list``
          （只在《为她所控》的 ``windows`` 开关开着时才调用；关着就不看）；
        - 在场：``browser_history_insights:presence_status_v1``；
        - 声音：``music_perception:get_ai_auditory_context``；
        - 视频：``neko_video:video_status``。

        结果缓存 ``SITUATION_CACHE_SECONDS``；每个来源各自标 ``fresh`` ——
        只有这一拍**新出现**的歌 / 视频 / 窗口才值得开口，避免复读。
        """
        now = time.time() if now is None else now
        cache = self._situation_cache if isinstance(self._situation_cache, dict) else {}
        if now - float(cache.get("at") or 0.0) < SITUATION_CACHE_SECONDS:
            cached = cache.get("data")
            if not isinstance(cached, dict):
                return {}
            # 缓存命中：同一份素材刚刚已经给过候选，这一拍必须标成不新鲜 ——
            # 否则 90 秒缓存期内每拍都会把同一首歌 / 同一个窗口再「发现」一次。
            stale = copy.deepcopy(cached)
            # 2026-11-12：如实标出这份快照有多旧。下游据此判断能不能当"现状"用，
            # 不许把过期快照当此刻情况（之前 presence 用旧快照说她"很久没理"）。
            try:
                stale["age_seconds"] = max(0.0, now - float(cache.get("at") or 0.0))
                stale["stale"] = True
            except (TypeError, ValueError):
                pass
            for part in (stale.get("parts") or {}).values():
                if isinstance(part, dict):
                    part["fresh"] = False
            return stale

        parts: dict[str, Any] = {}
        errors: list[str] = []
        shot = permissions if isinstance(permissions, dict) else {}
        switches = shot.get("switches") if isinstance(shot.get("switches"), dict) else {}

        # 在场：只读状态，不触发摄像头、不截图。
        try:
            presence = self._call_entry("browser_history_insights:presence_status_v1",
                                        {}, timeout=SITUATION_CALL_TIMEOUT)
            if isinstance(presence, dict) and presence.get("state"):
                parts["presence"] = {
                    "ok": True,
                    "state": str(presence.get("state") or "")[:24],
                    "state_label": str(presence.get("state_label") or "")[:40],
                }
        except Exception as exc:
            errors.append("presence: %s" % type(exc).__name__)

        # 屏幕：窗口清单（不出图）。开关关 / 没授权 → 根本不调。
        if switches.get("windows"):
            try:
                observed = self._call_entry(
                    "browser_history_insights:cog_observe_v1",
                    {"capability_id": "window.list"}, timeout=SITUATION_CALL_TIMEOUT)
                parsed = self._parse_windows(observed)
                if parsed is not None:
                    parts["screen"] = dict(parsed, ok=True)
            except Exception as exc:
                errors.append("screen: %s" % type(exc).__name__)

        # 声音：当前歌曲 / 场景 + 深素材（节拍 / 情绪 / 歌词候选）。
        # 插件自己会做授权检查，读不到就返回未授权；这里只读它已经算好的 context。
        try:
            audio = self._call_entry("music_perception:get_ai_auditory_context",
                                     {"include_recent_history": False},
                                     timeout=SITUATION_CALL_TIMEOUT)
            if isinstance(audio, dict) and audio.get("ok"):
                song = audio.get("current_song") if isinstance(audio.get("current_song"), dict) else {}
                title = str(song.get("title") or audio.get("title") or "")[:60]
                if audio.get("available") and title:
                    part: dict[str, Any] = {
                        "ok": True,
                        "available": True,
                        "scene_kind": str(audio.get("scene_kind") or "")[:20],
                        "title": title,
                        "artist": str(song.get("artist") or "")[:40],
                    }
                    deep = _summarize_audio_context(audio.get("context"))
                    if deep:
                        # 指纹仍然只看 title/artist（见下面 keys）：深素材随时间滚动，
                        # 不能让它把「同一首歌」每拍都判成新素材。
                        part["context"] = deep
                        if deep.get("summary"):
                            part["context_summary"] = deep["summary"]
                    # 2026-11-12：当前歌是不是**她自己刚放的**。是 → 打 self_played，
                    # 下游不再用"你在听歌"的口吻评论（那是她自播，不是主人在听）。
                    own = self._last_self_play if isinstance(self._last_self_play, dict) else {}
                    own_name = str(own.get("name") or "").strip()
                    if own_name and _same_track(own_name, title):
                        part["self_played"] = True
                        part["played_by"] = "self"
                    parts["audio"] = part
        except Exception as exc:
            errors.append("audio: %s" % type(exc).__name__)

        # 音频场景判定 + 歌词 + 统一音频上下文（2026-11-11 对接未接的 3 个接口）
        # 全部只读、软失败；读不到就不加字段，绝不影响现有 audio。
        try:
            scene = self._call_entry("music_perception:get_media_scene", {},
                                     timeout=SITUATION_CALL_TIMEOUT)
            if isinstance(scene, dict) and isinstance(scene.get("scene"), dict):
                _kind = str(scene["scene"].get("kind") or "")
                if _kind:
                    parts.setdefault("audio", {})["scene_kind"] = _kind[:20]
        except Exception as exc:
            errors.append("audio_scene: %s" % type(exc).__name__)
        try:
            lyrics = self._call_entry("music_perception:get_live_lyrics", {},
                                      timeout=SITUATION_CALL_TIMEOUT)
            if isinstance(lyrics, dict) and lyrics.get("ok"):
                _songs = lyrics.get("songs") if isinstance(lyrics.get("songs"), list) else []
                _cur = [s for s in _songs if isinstance(s, dict) and s.get("current")]
                if _cur:
                    _lines = [str(l) for l in (_cur[0].get("display_lines") or []) if str(l)]
                    if _lines:
                        parts.setdefault("audio", {})["lyrics"] = _lines[:4]
        except Exception as exc:
            errors.append("audio_lyrics: %s" % type(exc).__name__)
        try:
            live = self._call_entry("music_perception:get_live_audio_content", {},
                                    timeout=SITUATION_CALL_TIMEOUT)
            if isinstance(live, dict) and live.get("ok"):
                _vs = live.get("video_speech_candidates")
                if isinstance(_vs, list) and _vs:
                    parts.setdefault("audio", {})["video_speech"] = _vs[:4]
        except Exception as exc:
            errors.append("audio_live: %s" % type(exc).__name__)

        # 视频：只在 B 站视频真的在放时才算素材。主源已切到内置的
        # browser_history_insights:video_status —— neko_video 不再作为独立插件
        # 运行，它的视频深素材能力已经并进「为她所控」；老宿主 / 内置源不在时
        # 才回退 neko_video:video_status。两路形状相同，共用 _parse_video_context。
        # 一个源都没给出「在放」就跳过视频素材，绝不报错。
        video = None
        try:
            video = self._call_entry("browser_history_insights:video_status", {},
                                     timeout=SITUATION_CALL_TIMEOUT)
        except Exception as exc:
            errors.append("video_builtin: %s" % type(exc).__name__)
        if not (isinstance(video, dict) and "video_playing_now" in video):
            try:
                video = self._call_entry("neko_video:video_status", {},
                                         timeout=SITUATION_CALL_TIMEOUT)
            except Exception as exc:
                errors.append("video: %s" % type(exc).__name__)
        if isinstance(video, dict):
            deep = _parse_video_context(video.get("current_context"))
            title = str(video.get("last_title") or deep.get("title") or "")[:80]
            if video.get("video_playing_now") and title:
                part = {"ok": True, "playing": True, "title": title}
                if deep:
                    part["current_context"] = deep
                parts["video"] = part

        # 活动记忆流采样（2026-11-11）：有变化才写一条，不每拍刷。
        # app/title/media 与上一拍完全相同时跳过，省存储、避免噪声。
        try:
            from .engine import activity_stream
        except Exception as exc:
            errors.append("activity_stream_import: %s" % type(exc).__name__)
        else:
            _app = ""
            _title = ""
            _media = ""
            _idle = 0.0
            _scr = parts.get("screen") if isinstance(parts.get("screen"), dict) else {}
            # 磁盘实际：screen 是 {"windows":[{app,title,minimized,foreground}],...}，没有顶层 app/title；
            # 优先取真实前台窗口（foreground=true），取不到再退回「第一个非最小化窗口」。
            _windows = _scr.get("windows") if isinstance(_scr.get("windows"), list) else []
            _front = _pick_front_window(_windows)
            if _front:
                _app = str(_front.get("app") or "")
                _title = str(_front.get("title") or "")
            _aud = parts.get("audio") if isinstance(parts.get("audio"), dict) else {}
            if _aud.get("title"):
                _media = "music:" + str(_aud.get("title") or "")
            _vid = parts.get("video") if isinstance(parts.get("video"), dict) else {}
            if _vid.get("title"):
                _media = (_media + ";" if _media else "") + "video:" + str(_vid.get("title") or "")
            _key = "%s|%s|%s" % (_app, _title, _media)
            _prev_key = str(self._situation_seen.get("_activity_key") or "")
            # 失败一律软降级：测试/宿主变体可能没有 _data_dir，绝不因此打断感知。
            # 至少 app/title/media 有一项非空才写：否则 "||" 也是真值，会写入全空记录。
            _data_dir = getattr(self, "_data_dir", None)
            if (_app or _title or _media) and _key != _prev_key and _data_dir is not None:
                activity_stream.post(app=_app, title=_title, media=_media,
                                     idle_s=0.0, path=_data_dir / "activity_stream.jsonl")
                self._situation_seen["_activity_key"] = _key

        # 素材指纹：新出现的才标 fresh；消失时清空，下次再出现仍然算新。
        # 关键：只为**真的采到**的来源算指纹 —— 缺项时拼出来的 "|" 也是非空字符串，
        # 之前按字符串判空会导致 parts[kind] 不存在却去写 fresh 键（活体 KeyError）。
        seen = self._situation_seen if isinstance(self._situation_seen, dict) else {}
        keys: dict[str, str] = {}
        screen = parts.get("screen")
        if isinstance(screen, dict):
            keys["screen"] = str(screen.get("app") or "") + "|" + str(screen.get("title") or "")
        audio = parts.get("audio")
        if isinstance(audio, dict):
            keys["audio"] = (str(audio.get("title") or "")
                             + "|" + str(audio.get("artist") or ""))
        video = parts.get("video")
        if isinstance(video, dict):
            keys["video"] = str(video.get("title") or "")
        for kind, key in keys.items():
            parts[kind]["fresh"] = bool(key != seen.get(kind))
            seen[kind] = key
        for kind in ("screen", "audio", "video"):
            if kind not in keys:
                seen[kind] = ""  # 来源消失：下次再出现仍然算新素材
        self._situation_seen = seen

        data = {"at": round(now, 3), "parts": parts, "errors": errors[:6]}
        self._situation_cache = {"at": now, "data": data}
        return data

    def _activity_context(self, limit: int = 200) -> str:
        """读活动流 → 合并连贯片段 → 检索 → 拼成「他在干嘛、到哪一步」的自然语言。

        纯本机读，不调模型、不联网；失败返回空串（不阻塞决策主流程）。
        """
        try:
            from .engine import activity_stream
        except Exception:
            return ""
        try:
            items = activity_stream.read_tail(limit=60, path=self._data_dir / "activity_stream.jsonl")
        except Exception:
            return ""
        if not items:
            return ""
        # 连贯片段合并：连续同 app 合并成一段（app 切换或空 → 段边界，单段≤30分钟）。
        # media（music:/video: 前缀）本来采样器就写进了流，但这里之前只拼 app/title，
        # 把「在听/在看什么」整段裁掉了 —— 补上，让轨迹喂给模型时不丢这一维。
        segments: list[dict] = []
        for item in items:
            app = str(item.get("app") or "")
            ts = float(item.get("ts") or 0.0)
            media = " ".join(str(item.get("media") or "").split())
            if not app:
                continue
            if segments and segments[-1]["app"] == app \
                    and ts - segments[-1]["start_ts"] <= 30 * 60:
                seg = segments[-1]
                seg["end_ts"] = ts
                seg["titles"].append(str(item.get("title") or ""))
                seg["titles"] = seg["titles"][-3:]
                if media and (not seg["media"] or seg["media"][-1] != media):
                    seg["media"].append(media)
                    seg["media"] = seg["media"][-3:]
            else:
                segments.append({"app": app, "start_ts": ts, "end_ts": ts,
                                 "titles": [str(item.get("title") or "")],
                                 "media": [media] if media else []})
        if not segments:
            return ""
        lines = []
        for seg in segments[-8:]:  # 最近 8 段
            start = time.strftime("%H:%M", time.localtime(seg["start_ts"]))
            end = time.strftime("%H:%M", time.localtime(seg["end_ts"]))
            dur = max(1, int((seg["end_ts"] - seg["start_ts"]) // 60))
            titles = "、".join(t for t in seg["titles"] if t)
            media = "、".join(seg.get("media") or [])
            lines.append("%s~%s 在 %s%s%s%s" % (
                start, end, seg["app"],
                ("（%s）" % titles) if titles else "",
                ("；%s" % media) if media else "",
                "，约 %d 分钟" % dur if dur >= 1 else ""))
        return "\n".join(lines)

    def _current_music(self, now: float | None = None) -> dict[str, Any] | None:
        """现在在听的歌（只读）；拿不到返回 None，绝不猜。结果缓存 2 分钟。"""
        now = time.time() if now is None else now
        cache = self._music_cache if isinstance(self._music_cache, dict) else {}
        if now - float(cache.get("at") or 0.0) < MUSIC_PROBE_SECONDS:
            return cache.get("data")   # 空结果也缓存，避免每个 tick 都等一次超时
        data = self._call_entry("music_perception:get_current_media_for_ai", {}, timeout=2.0)
        song = None
        if isinstance(data, dict) and data.get("ok") and data.get("available"):
            raw = data.get("current_song") if isinstance(data.get("current_song"), dict) else {}
            official = data.get("official_lyrics") if isinstance(data.get("official_lyrics"), dict) else {}
            title = str(raw.get("title") or official.get("title") or "").strip()
            artist = str(raw.get("artist") or official.get("artist") or "").strip()
            if title:
                song = {
                    "title": title[:60],
                    "artist": artist[:40],
                    "valence": _first_number(data, "valence"),
                    "arousal": _first_number(data, "arousal"),
                }
        self._music_cache = {"at": now, "data": song}
        return song

    def _apply_music_source(self, mood: dict[str, Any], now: float) -> dict[str, Any]:
        """把「现在在听的歌」写进 sources；只有可信数值才动心境，且幅度 ≤0.15。"""
        if not isinstance(mood, dict) or not mood:
            return mood
        try:
            song = self._current_music(now)
        except Exception:
            song = None
        if not song:
            return mood
        title = song.get("title") or ""
        artist = song.get("artist") or ""
        label = "《%s》" % title + (("— " + artist) if artist else "")
        dv = da = 0.0
        valence = song.get("valence")
        arousal = song.get("arousal")
        if valence is not None or arousal is not None:
            if valence is not None:
                dv = max(-0.15, min(0.15, 0.15 * float(valence)))
            if arousal is not None:
                # 音乐插件给的是 0..1 活跃度，先归一到 [-1,1] 再乘系数。
                da = max(-0.15, min(0.15, 0.15 * (float(arousal) - 0.5) * 2.0))
            note = "现在在听%s（音乐情绪 愉悦%s / 活跃%s → 心境各偏 %.3f / %.3f）" % (
                label,
                "-" if valence is None else "%+.2f" % float(valence),
                "-" if arousal is None else "%.2f" % float(arousal),
                dv, da,
            )
        else:
            note = "现在在听%s（只确认在播，没有可信的情绪数值，不改心境）" % label
        sources = list(mood.get("sources") or [])
        sources.append({"source": "music", "text": note[:160]})
        mood["sources"] = sources
        mood["music"] = {
            "title": title, "artist": artist,
            "valence_delta": round(dv, 3), "arousal_delta": round(da, 3),
        }
        if dv or da:
            try:
                base_v = float(mood.get("valence", 0.5))
                base_a = float(mood.get("arousal", 0.5))
            except (TypeError, ValueError):
                return mood
            new_v = max(0.0, min(1.0, base_v + dv / 2.0))
            new_a = max(0.0, min(1.0, base_a + da))
            mood["valence"] = round(new_v, 3)
            mood["arousal"] = round(new_a, 3)
            mood["valence_signed"] = round(new_v * 2.0 - 1.0, 2)
        return mood

    def _weather_enabled(self) -> bool:
        env = os.environ.get("HER_HEART_WEATHER", "").strip().lower()
        if env in ("1", "true", "on", "yes"):
            return True
        try:
            config = json.loads(
                (self._data_dir / WEATHER_CONFIG_FILE).read_text(encoding="utf-8")
            )
            return isinstance(config, dict) and bool(config.get("enabled"))
        except Exception:
            return False

    def _weather_condition(self) -> str:
        data = self._weather if isinstance(self._weather, dict) else {}
        return str(data.get("condition") or "") if data.get("available") else ""

    def _weather_loop(self) -> None:
        """后台线程：每 30 分钟拉一次 wttr.in；失败静默，绝不编造。"""
        from urllib.request import Request, urlopen

        while not self._stop.is_set():
            try:
                request = Request(
                    "https://wttr.in/?format=j1",
                    headers={"User-Agent": "her_heart/0.1"},
                )
                with urlopen(request, timeout=WEATHER_TIMEOUT) as response:
                    payload = json.loads(response.read().decode("utf-8", "replace"))
                current = (payload.get("current_condition") or [{}])[0]
                desc = str(((current.get("weatherDesc") or [{}])[0] or {}).get("value") or "")
                temp = float(current.get("temp_C") or 0)
                key = _weather_key(desc, temp)
                self._weather = {
                    "available": bool(key),
                    "condition": key,
                    "text": desc[:80],
                    "checked_at": time.time(),
                }
            except Exception:
                self._weather = {
                    "available": False, "condition": "", "text": "", "checked_at": time.time(),
                }
            self._stop.wait(WEATHER_INTERVAL)

    def _start_weather(self) -> None:
        if not self._weather_enabled():
            return
        if self._weather_thread is not None and self._weather_thread.is_alive():
            return
        self._weather_thread = threading.Thread(
            target=self._weather_loop, name="her-heart-weather", daemon=True
        )
        self._weather_thread.start()

    def _derive_evidence_mismatch(self) -> int:
        """上一拍 derive 判「对不上」→ 1 条；其余 / 读不到 → 0（不猜）。

        证据对照类别由 ``derive.parse_decision`` 写进 relational_posture，
        同拍 choice 已按 +0.20 回写 ``state["suspicion"]``；这里只把「条数」
        交给 mood_engine 作一条来源（下一次心境合成时生效，单拍不累积）。
        """
        try:
            record = self._last_tick if isinstance(self._last_tick, dict) else {}
            derive = record.get("derive") if isinstance(record.get("derive"), dict) else {}
            posture = (derive.get("relational_posture")
                       if isinstance(derive.get("relational_posture"), dict) else {})
            match = str(posture.get("evidence_match") or "").strip().lower()
            return 1 if match == "mismatch" else 0
        except Exception:  # noqa: BLE001 - 证据读不到就不加来源
            return 0

    def _enrich_mood(self, native_mood: dict | None, *, now: float, gap, owner_returned: bool,
                     activity_hint: str, emotion: str = "", confidence: float = 0.0,
                     user_active: bool = False, persona: str = "",
                     companion: dict | None = None, owner_state: str = "",
                     suspicion: float | None = None,
                     evidence_mismatch: int = 0,
                     presence_state: str = "",
                     episodes: list[dict[str, Any]] | None = None) -> dict:
        """原生情绪 → 多来源心境（带 sources 出处清单）。

        her_heart 旧约定是 valence 0..1（中性 0.5）；mood_engine 用 -1..1。
        这里内部换算成 -1..1 合成，输出仍转回 0..1，choice_tick 不需改动即可用。

        ``companion`` 是 forever_companion 连续心境的只读快照（可缺省）：
        两路都有 → mood_engine 里 0.5/0.5 融合；原生情绪缺失时 → 由它单独合成
        （跨时间情绪延续的回退路径）。都没有 → 调用方不会进来。

        ``suspicion`` 是引擎 state 里的连续怀疑值（0~1，可缺省）；主人确实在电脑前
        （``presence_state`` ∈ ``OWNER_AT_COMPUTER_STATES``）、没交代在上班 / 睡觉、
        且已沉默 ≥1 小时时，先按 ``silence_suspicion`` 用沉默时长把它推高（封顶 1.0），
        再作为一条来源交给 mood_engine；人不在 / 读不到在场 → 不加速（fail-closed）。
        ``evidence_mismatch`` 是证据「对不上」条数（缺省 0），同样只作来源。

        ``episodes`` 是引擎上一拍心流层的情绪片段（H06）：主导片段按情绪推
        valence / arousal、按阶段改 tone；合成片段会在 mood_engine 里被跳过。
        缺省空 → 心境与旧版逐字一致（旧测试不受影响）。
        """
        from datetime import datetime as _datetime

        from .engine.emotion_cognition import emotional_lens
        from .engine.mood_engine import compute as mood_compute
        from .engine.mood_engine import silence_suspicion

        persona = persona or self._persona   # 本轮快照，避免并发的另一轮改掉
        companion = companion if isinstance(companion, dict) else None
        # 怀疑接线（第五期）：脏值一律按 0（不猜）；沉默加速只在「主人确实在
        # 电脑前、没交代在上班/睡觉、且已经沉默 ≥1 小时」时生效，与 mood_engine
        # 第 3b 段的守卫一致（不在场 / 读不到在场 → 不凭空涨怀疑）。
        try:
            susp_raw = 0.0 if suspicion is None else float(suspicion)
        except (TypeError, ValueError):
            susp_raw = 0.0
        if susp_raw != susp_raw:  # NaN → 当作读不到，不凭空起疑
            susp_raw = 0.0
        susp_raw = max(0.0, min(1.0, susp_raw))
        try:
            gap_float = None if gap is None else max(0.0, float(gap))
        except (TypeError, ValueError):
            gap_float = None
        at_computer = str(presence_state or "") in OWNER_AT_COMPUTER_STATES
        if (at_computer and gap_float is not None and gap_float >= 3600
                and str(owner_state or "") not in ("working", "sleeping")):
            susp = silence_suspicion(susp_raw, gap_float)
        else:
            susp = susp_raw
        try:
            mismatch = max(0, int(evidence_mismatch or 0))
        except (TypeError, ValueError):
            mismatch = 0
        neutral_default = False
        if isinstance(native_mood, dict):
            valence01 = max(0.0, min(1.0, float(native_mood.get("valence", 0.5))))
            arousal = max(0.0, min(1.0, float(native_mood.get("arousal", 0.5))))
            signed = 2.0 * valence01 - 1.0
            lens = emotional_lens(
                {
                    "available": True,
                    "updated_at": now,
                    "status": {
                        "status": "ok",
                        "lanlan": persona,
                        "emotion": {
                            "label": emotion or "unknown",
                            "confidence": confidence,
                            "schema_version": "companion.public_emotion.v1",
                        },
                    },
                    "affect": {
                        "schema_version": "companion.affect_dimensions.v1",
                        "available": True,
                        "read_only": True,
                        "mood_enabled": True,
                        "affect_updated_at": now,
                        "lanlan": persona,
                        "valence": round(signed, 3),
                        "arousal": round(arousal, 3),
                    },
                },
                now=now, expected_lanlan=persona, max_age_seconds=900,
            )
        elif companion is not None:
            signed = max(-1.0, min(1.0, float(companion.get("valence") or 0.0)))
            arousal = max(0.0, min(1.0, float(companion.get("arousal") or 0.0)))
            lens = {"status": "companion_only"}
        else:
            # A3：两条情绪来源都没有时不再 raise（raise 会让这一拍完全丢掉心境，
            # 下游 tendenc 空 dict 又会锁死依赖倾向的议程）。给中性心境照常往下算。
            signed = 0.0
            arousal = 0.5
            lens = {"status": "neutral_default"}
            neutral_default = True

        companion_aff = None
        if companion is not None:
            companion_aff = {
                "valence": round(float(companion.get("valence") or 0.0), 3),
                "arousal": round(float(companion.get("arousal") or 0.0), 3),
                "label": str(companion.get("label") or ""),
                "action": str(companion.get("action") or ""),
                "source": "forever_companion",
                "as_of": companion.get("as_of"),
            }
        affect: dict[str, Any] = {
            "status": "ok",
            "label": emotion or str(lens.get("label") or "")
            or str((companion or {}).get("label") or ""),
            "label_zh": str(lens.get("label_zh") or ""),
            "affect_dimensions": {"valence": signed, "arousal": arousal},
        }
        if companion_aff is not None:
            affect["companion"] = companion_aff
        # 真实在场（browser presence）驱动 mood_engine 的 presence（第六单）：
        # 旧写法用 user_active（10 分钟内聊过），与「被冷落」要求的 gap ≥ 3/6 小时
        # 互斥，导致冷落段 / 沉默加速在生产里永远进不去。OWNER_AT_COMPUTER_STATES
        # 的成员不是 "active"，所以这里经 at_computer 布尔映射成 mood_engine
        # 认识的二值（它只认 active / away），不把原始状态名直接传下去。
        # 读不到在场（"" / unknown）→ away：人不在场绝不闹别扭。
        mood = mood_compute(
            affect=affect,
            situation={"presence": "active" if at_computer else "away"},
            now=_datetime.fromtimestamp(now),
            since_user_chat_seconds=gap,
            owner_returned=bool(owner_returned),
            activity_hint=activity_hint,
            owner_state=str(owner_state or ""),
            weather=self._weather_condition(),
            suspicion=susp,
            evidence_mismatch=mismatch,
            # 心流层（H06）：上一拍的情绪片段（滞后一拍）；合成片段由 mood_engine 跳过。
            episodes=episodes or (),
        )
        signed_out = float(mood.get("valence") or 0.0)
        mood["valence_signed"] = round(signed_out, 2)
        mood["valence"] = round(0.5 + signed_out / 2.0, 3)
        # A3：四倾向兜底 —— 缺哪个键就按中性 0.5 补齐，绝不把空 dict 交给下游。
        raw_tend = mood.get("tendencies")
        base_tend = raw_tend if isinstance(raw_tend, dict) else {}
        filled = {}
        for key in ("talkative", "curious", "patience", "daring"):
            try:
                value = float(base_tend.get(key, 0.5))
            except (TypeError, ValueError):
                value = 0.5
            filled[key] = round(max(0.0, min(1.0, value)), 2)
        if neutral_default:
            # 两条情绪来源都没有 → 严格给中性 0.5（不拿 mood_engine 的中性推导值冒充信号）。
            filled = {key: 0.5 for key in ("talkative", "curious", "patience", "daring")}
        mood["tendencies"] = filled
        # 审计用：这一拍心境是拿哪个语义主人状态算的（working/home/sleeping/空）。
        mood["owner_state"] = str(owner_state or "")
        mood["lens"] = {
            key: lens.get(key)
            for key in ("status", "label", "label_zh", "intensity", "confidence", "reason_code")
        }
        if companion_aff is not None:
            mood["companion"] = dict(companion_aff)
        return mood

    # ---------------- 因果来由层（搬自 generative_agents 反思子系统） ----------------

    def _causal_round(self, events: list[dict[str, Any]], mood, focal: str, now: float) -> dict:
        """事件 → 因果记忆流 → 本轮先验/候选；任何失败都退化为 ``{}``。"""
        try:
            if self._causal is None:
                from .engine.causal_memory import CausalMemory

                self._causal = CausalMemory.load(
                    str(self._data_dir / "causal_memory.json")
                )
            return self._causal.update(
                events,
                mood=mood if isinstance(mood, dict) else None,
                focal=str(focal or ""),
                now=now,
            )
        except Exception as exc:
            self.logger.warning("causal memory unavailable: {}", type(exc).__name__)
            return {}

    def _growth_ledger(self):
        """懒加载成长账本；坏文件只警告一次，不影响主流程。

        双重检查加锁：并发 tick 不会各自 new 一个 ``GrowthLedger`` 然后互相覆盖写
        （体检 B1；两份实例会在同一文件上各写各的快照）。
        """
        if self._growth_broken:
            return None
        ledger = self._growth
        if ledger is not None:
            return ledger
        with self._lock:
            if self._growth_broken:
                return None
            if self._growth is not None:
                return self._growth
            try:
                from .growth import GrowthLedger

                self._growth = GrowthLedger(self._growth_file)
                self._growth_error = ""
            except Exception as exc:
                self._growth_error = "%s: %s" % (type(exc).__name__, exc)
                self._growth_broken = True
                self.logger.warning("growth ledger unavailable: {}", self._growth_error)
                return None
            return self._growth

    def _record_growth(self, actions: list[dict[str, Any]], delivered: list[dict[str, Any]],
                       trigger: str, *, cycle: int, undelivered: list[str] | None = None) -> dict[str, Any]:
        """把本轮抉择写成成长经验 + 决策；失败只 warning，不影响决策。"""
        if not actions:
            self._last_growth = {}
            return {}
        ledger = self._growth_ledger()
        if ledger is None:
            return {}
        try:
            from .growth import record_choice_tick

            summary = record_choice_tick(
                ledger,
                cycle=cycle,
                trigger=trigger,
                actions=actions,
                delivered=delivered,
                now=time.time(),
                persona=self._persona_name(),
                decision_log=self._log_file.name,
                undelivered=undelivered or [],
            )
        except Exception:
            self.logger.warning("growth record failed")
            return {}
        self._last_growth = summary
        return summary

    # ---------------- 引擎调用 ----------------

    # ---------------- 主动接话（第二句自然衍生） ----------------

    def _derive_completion(self, prompt: str) -> str | None:
        """agent 路由的同步入口。

        tick 跑在 ``asyncio.to_thread`` 的工作线程里（没有运行中的事件循环），
        这里用 ``asyncio.run`` 消费；任何异常 → None（这一拍不接）。
        """
        try:
            return asyncio.run(_derive_completion_async(prompt))
        except RuntimeError:
            loop = asyncio.new_event_loop()
            try:
                return loop.run_until_complete(_derive_completion_async(prompt))
            finally:
                loop.close()
        except Exception:
            return None

    def _lookup_fact_for_derive(self, text: str) -> str:
        """主人问事实 → 先查权限内只读工具，返回压成 ≤200 字的摘要；查不到返回 ""。

        只走既有跨插件只读入口（翻浏览记录 / 看进程 / 看窗口）；开关关闭时对端
        返回 denied，``_info_result`` 判失败后跳过——权限桥天然兜底，绝不越权，
        也绝不调写 / 对外工具。
        """
        # 入口名已按磁盘核实：源码里的 ``web_research_find_sources`` 只是 ``@llm_tool``
        # （供模型工具回调），跨插件 ``call_entry`` 调不到；真实注册入口是
        # ``web_research_search_v1``（``@plugin_entry``，签名 ``query / limit=6 / task_id``，
        # 参数 ``query`` 与 find_sources 一致）。宿主 141 个 entries 里只有后者。
        candidates = [
            ("browser_history_insights:history_analyze_now", {}),        # 翻浏览记录
            ("browser_history_insights:process_status_now", {}),         # 看进程
            ("browser_history_insights:browser_tabs_now", {}),           # 看标签页（新增）
            ("browser_history_insights:cog_observe_v1",
             {"capability_id": "window.list"}),                          # 看窗口
            ("browser_history_insights:web_research_search_v1",
             {"query": text[:120]}),                                     # 上网查（新增，用主人原话当查询词）
        ]
        for entry, args in candidates:
            try:
                result = self._call_entry(entry, args, timeout=2.0)
                ok, summary = self._info_result(result)
                if ok and summary:
                    return summary[:200]
            except Exception:
                continue
        return ""

    def _gather_suspicion_evidence(self, query: str) -> str:
        """怀疑值到阈值后，分阶段翻权限内只读证据 → 压成 ≤300 字喂给 deepseek。

        阶段 1 记忆检索（query_memory）→ 阶段 2 浏览记录（history_analyze_now）
        → 阶段 3 进程（process_status_now）。每阶段压成 ≤100 字，总长 ≤300。
        任何阶段读不到 / 权限开关关着（对端回 denied）/ 抛异常 → 只跳过这一阶段。
        证据只做模型判断用：不写记忆、不写 recent.json、不产生任何副作用。
        """
        parts: list[str] = []
        text = str(query or "").strip()

        # 阶段 1：记忆里与主人这句话相关的旧事（宿主的只读检索接口）。
        persona = str(getattr(self, "_persona", "") or "")
        if not persona:
            try:
                persona = self._persona_name()
            except Exception:
                persona = ""
        if text and persona:
            try:
                result = self._memory_client(persona).query(text[:120], limit=6)
            except Exception:
                result = None
            facts: list[str] = []
            if isinstance(result, dict) and result.get("ok"):
                for item in result.get("results") or []:
                    if not isinstance(item, dict):
                        continue
                    fact = str(item.get("text") or "").strip()
                    if fact:
                        facts.append(fact)
            if facts:
                parts.append("记忆里有：" + "；".join(f[:45] for f in facts[:2])[:90])

        # 阶段 2 / 3：既有跨插件只读入口（自动过权限桥；开关关的 denied 被跳过）。
        for entry, label in (
            ("browser_history_insights:history_analyze_now", "最近浏览"),
            ("browser_history_insights:process_status_now", "当前进程"),
        ):
            try:
                ok, summary = self._info_result(self._call_entry(entry, {}, timeout=2.0))
            except Exception:
                continue
            if ok and summary:
                parts.append("%s：%s" % (label, str(summary)[:90]))

        if not parts:
            return ""
        return "；".join(parts)[:300]

    def _derive_reply_candidate(
        self, payload: dict[str, Any], obs: dict[str, Any], base_state: dict[str, Any]
    ) -> dict[str, Any] | None:
        """主人这一拍真有新发言 → 粗筛 → 让 agent 判断要不要接一句。

        返回候选 spec（``speak.derive``）或 None。粗筛 / 解析全在
        ``engine/derive.py``（纯函数）；这里只负责把宿主心境、情境、最近对话喂进去。
        """
        try:
            from .engine import derive as derive_mod
        except Exception as exc:
            obs["errors"].append("derive_import: %s" % type(exc).__name__)
            return None
        text, event_type = derive_mod.latest_user_text(payload.get("events"))
        if not text:
            return None
        # 第3层：主模型这一拍若已经用一条 AI 发言接住了主人的话，derive 就不再抢。
        # obs["last_msg_type"] 已在 _perceptions 里算好（最近一条消息的 type）。
        # 若最后一条就是 AI（她刚回完），说明主模型已接住，不再衍生第二句。
        last_msg_type = str(obs.get("last_msg_type") or "")
        if last_msg_type == "ai":
            return None
        pending = base_state.get("pending_asks") if isinstance(base_state, dict) else {}
        raw_mood = payload.get("mood") if isinstance(payload.get("mood"), dict) else {}
        mood_hint = str(
            raw_mood.get("tone_hint") or raw_mood.get("mixed_phrase") or ""
        ).strip()
        situation = payload.get("situation") if isinstance(payload.get("situation"), dict) else {}
        parts = situation.get("parts") if isinstance(situation.get("parts"), dict) else {}
        hints = []
        presence = parts.get("presence") if isinstance(parts.get("presence"), dict) else {}
        if presence.get("state_label"):
            hints.append(str(presence["state_label"]))
        screen = parts.get("screen") if isinstance(parts.get("screen"), dict) else {}
        windows = screen.get("windows") if isinstance(screen.get("windows"), list) else []
        if windows and isinstance(windows[0], dict) and windows[0].get("app"):
            hints.append("屏幕上有 %s" % str(windows[0]["app"])[:40])

        # 主人上一句像是在问事实：先查权限内只读工具，把结果喂给模型综合。
        # 查不到就保持空串，仍走原逻辑，让模型自己判断要不要让主人查。
        fact_result = ""
        if derive_mod.needs_fact_lookup(text):
            fact_result = self._lookup_fact_for_derive(text)
            if fact_result:
                hints.append("主人问到的事，已查到：" + fact_result)

        def model_fn(prompt: str) -> str | None:
            # 失败原因写进 perception_errors（decision_log 看得见），但仍然 fail closed。
            try:
                raw = self._derive_completion(prompt)
            except Exception as exc:
                obs["errors"].append("derive_model: %s" % type(exc).__name__)
                raise
            if not isinstance(raw, str) or not raw.strip():
                obs["errors"].append("derive_model: empty")
            return raw

        # 活动轨迹（flash 第一单交付的 _activity_context）：喂给 deepseek 理解主人在干嘛
        activity_context = ""
        try:
            activity_context = self._activity_context()
        except Exception as exc:
            obs["errors"].append("activity_context: %s" % type(exc).__name__)

        # 关系姿态锚点（2026-11-11 第二期）：连续心境的 action.reason + history
        relational_anchor = ""
        try:
            comp = self._companion_affect()
            if isinstance(comp, dict):
                parts_anchor = []
                if comp.get("action_reason"):
                    parts_anchor.append(str(comp["action_reason"])[:160])
                hist = comp.get("history") if isinstance(comp.get("history"), list) else []
                if hist:
                    parts_anchor.append("最近心境：%s" % "、".join(
                        str(h) for h in hist[-3:] if str(h))[:120])
                relational_anchor = "；".join(parts_anchor)
        except Exception as exc:
            obs["errors"].append("relational_anchor: %s" % type(exc).__name__)

        # 怀疑系统第三期：怀疑值到阈值才真的翻证据（设计 §4：值到了才激活，
        # 翻不翻由模型在这句话的上下文里判断）。只在 derive 本来就会跑
        # （粗筛通过）时翻，避免对问句 / 道别白调只读接口。
        evidence = ""
        suspicious = False
        try:
            suspicious = float(base_state.get("suspicion") or 0.0) >= SUSPICION_EVIDENCE_THRESHOLD
        except (TypeError, ValueError, AttributeError):
            suspicious = False
        if suspicious and derive_mod.coarse_gate(
                text, event_type, pending_asks=bool(pending))[0]:
            try:
                evidence = self._gather_suspicion_evidence(text)
            except Exception as exc:
                obs["errors"].append("suspicion_evidence: %s" % type(exc).__name__)

        try:
            return derive_mod.derive_candidate(
                text=text,
                event_type=event_type,
                pending_asks=bool(pending),
                recent_dialog=list(obs.get("recent_dialog") or []),
                mood_hint=mood_hint,
                situation_hint="；".join(hints),
                fact_result=fact_result,
                activity_context=activity_context,
                relational_anchor=relational_anchor,
                evidence=evidence,
                model_fn=model_fn,
            )
        except Exception as exc:
            obs["errors"].append("derive: %s" % type(exc).__name__)
            return None

    def _engine_tick(self, state: dict[str, Any], perceptions: dict[str, Any]) -> dict[str, Any]:
        # 延迟导入：engine/ 尚未落地时这里抛 ModuleNotFoundError，插件不受影响。
        from .engine.choice import choice_tick

        return choice_tick(state, perceptions, now=time.time())

    def _engine_ready(self) -> tuple[bool, str]:
        try:
            self._engine_tick(copy.deepcopy(DEFAULT_STATE), copy.deepcopy(DEFAULT_PERCEPTIONS))
        except Exception as exc:
            return False, "%s: %s" % (type(exc).__name__, exc)
        return True, ""

    # ---------------- 表达出口（宿主原生 push_message） ----------------

    def _probe_screen_scene(self, parts_now: dict, pending_asks: Any, now: float):
        """判定「主人在干什么」→ (场景, 依据)。

        只在**有挂起问句、且到了该追问的点**时才真的算（资源频率约束：不是每拍都算）。
        其余情况返回 unknown（调用方按重要工作处理 = 不打扰）。
        全部用本拍已采到的窗口清单，不额外调任何接口、不调辅助模型。
        """
        try:
            from .engine import scene_probe
        except Exception:
            return "unknown", "import_failed"
        pending = pending_asks if isinstance(pending_asks, dict) else {}
        if not pending:
            return "unknown", "no_pending_ask"
        # 到点了吗？任意一条挂起问句到了该追问的时刻才算。
        due = False
        for item in pending.values():
            if isinstance(item, dict) and now >= float(item.get("next_at") or 0.0) > 0:
                due = True
                break
        if not due:
            return "unknown", "not_due_yet"
        screen = parts_now.get("screen") if isinstance(parts_now.get("screen"), dict) else {}
        windows = screen.get("windows") if isinstance(screen.get("windows"), list) else []
        static = True
        try:
            from .engine import activity_stream
            tail = activity_stream.read_tail(limit=3) or []
            apps = [str((r or {}).get("app") or "") for r in tail[-3:]]
            static = len(set(a for a in apps if a)) <= 1
        except Exception:
            static = False
        scene, reason = scene_probe.detect_scene(windows, screen_static=static)
        # 2026-11-13：判定为「视频」时再走语义判定（用户要求：标题+弹幕+桌面 → 辅助模型）。
        # 语义判定失败/超时/无结论 → 保留标题规则的结论（fail-safe 不误伤）。
        if scene in (scene_probe.SCENE_AMUSEMENT, scene_probe.SCENE_WORK_VIDEO):
            semantic = self._semantic_video_verdict(parts_now, windows)
            if semantic:
                return semantic
        # 2026-11-13 泛化：不是 B 站视频、但前台是浏览器页面/普通窗口时，
        # 也走同一套通用活动判定（非 B 站网页也能判工作/娱乐）。
        elif scene in (scene_probe.SCENE_UNKNOWN, scene_probe.SCENE_IDLE):
            general = self._generic_page_verdict(windows)
            if general:
                return general
        return scene, reason

    def _desktop_context_text(self, windows: list) -> str:
        """桌面上下文：前台/可见窗口 → 一句「他手上开着什么」。"""
        try:
            from .engine import video_semantics as vs
        except Exception:
            return ""
        return vs.desktop_context(windows)

    def _generic_page_verdict(self, windows: list):
        """通用页面活动判定（非 B 站网页/普通窗口）。

        素材顺序（缺哪类跳过哪类，任一失败都不阻塞整条链）：
          A 前台页面身份（浏览器标签标题+域名 / 窗口标题）
          B 页面文字片段（B1 静态页正文，B2 截图 OCR 文字）
          C 弹幕（仅 B 站有 BV 时）
          D 桌面上下文
        汇总后交 ask_helper；失败返回 None，调用方回落标题规则。
        """
        try:
            from .engine import page_activity as pa
        except Exception:
            return None
        try:
            # A. 前台页面身份
            tabs = []
            got_tabs = self._call_entry(
                "browser_history_insights:__llm_tool__list_browser_tabs",
                {"limit": 10}, timeout=35.0)
            if isinstance(got_tabs, dict) and isinstance(got_tabs.get("tabs"), list):
                tabs = got_tabs["tabs"]
            identity = pa.page_identity(tabs, windows)
            if not identity:
                return None

            # B. 页面文字片段：B1 静态页（用**活动标签**标题关键词检索 → 读正文）
            page_text = ""
            title_only = ""
            # 2026-11-13 用户口径：只认当前活动标签，不用后台/历史页面。
            active = pa.active_tab(tabs)
            if active:
                title_only = str(active.get("title") or "")
            kws = pa.keywords_from_title(title_only) if title_only else []
            if kws:
                src = self._call_entry(
                    "browser_history_insights:__llm_tool__web_research_find_sources",
                    {"query": " ".join(kws[:3])}, timeout=45.0)
                cands = []
                if isinstance(src, dict) and isinstance(src.get("candidates"), list):
                    cands = src["candidates"]
                if cands:
                    ref = str((cands[0] or {}).get("page_ref") or "")
                    if ref:
                        doc = self._call_entry(
                            "browser_history_insights:__llm_tool__web_research_read_page",
                            {"page_ref": ref, "purpose": "判断这是工作还是娱乐内容"},
                            timeout=70.0)
                        if isinstance(doc, dict):
                            page_text = pa.page_text_fragment(doc.get("sections"))
            # B2 截图通道（B1 失败时的兜底，两者都成则都拼）
            # 2026-11-13 用户口径：双屏拼接截图字小看不清时，要补一张"当前窗口"的
            # 特写来拿到清晰文字。这里先取全屏文字，再按需补窗口级截图。
            screen_text = ""
            window_note = ""
            try:
                shot = self._call_entry(
                    "browser_history_insights:observe_desktop_screen", {}, timeout=50.0)
                if isinstance(shot, dict):
                    screen_text = pa.screen_fragment(shot.get("screen_text"))
                    # 屏上文字太少（双屏拼接容易看不清）→ 补一次活动窗口特写。
                    if len(screen_text) < 60:
                        more = self._window_closeup_text()
                        if more:
                            window_note = more
            except Exception:
                screen_text = ""
            if window_note:
                screen_text = (screen_text + "／窗口特写：" + window_note) if screen_text else window_note

            # 2026-11-13 用户口径：把「他搜索了什么」和「他手上在做的事」一起交给
            # 辅助模型比对——与工作无关且属娱乐才判娱乐。
            search_terms = pa.extract_search_terms(screen_text, page_text, title_only)
            question, page = pa.build_question(
                identity, page_text, screen_text, "",
                self._desktop_context_text(windows),
                search_terms=search_terms,
                work_context=self._current_work_context())
            res = self._call_entry(
                "browser_history_insights:ask_helper",
                {"question": question, "page_text": page}, timeout=40.0)
            advice = str((res or {}).get("advice") or "") if isinstance(res, dict) else ""
            verdict, label = pa.parse_verdict(advice)
            if verdict == pa.VERDICT_UNKNOWN:
                return None
            # 素材摘要记进 reason，便于事后核对（含片段来源）。
            src_bits = []
            if tabs:
                src_bits.append("tabs")
            if page_text:
                src_bits.append("page_text")
            if screen_text:
                src_bits.append("screen")
            if search_terms:
                src_bits.append("search")
            return (pa.to_scene(verdict),
                    "generic:%s|%s|src=%s" % (label or "-", verdict, "+".join(src_bits)))
        except Exception:
            return None

    def _window_closeup_text(self) -> str:
        """补一张「当前窗口」特写，拿清晰文字（双屏拼接看不清时的补偿）。

        2026-11-13 用户口径：全屏截图 + 单窗口截图共 2 张。这里走
        `glance_window_v1`（window_ref 留空时它自动挑当前媒体/视频窗口）。
        失败 / 超时 / 不可用 → 返回空串，不阻塞判定。
        """
        try:
            got = self._call_entry(
                "browser_history_insights:glance_window_v1", {}, timeout=60.0)
        except Exception:
            return ""
        if not isinstance(got, dict) or not got.get("ok"):
            return ""
        desc = str(got.get("description") or "").strip()
        text = str(got.get("text") or "").strip()
        bits = [x for x in (desc, text) if x]
        return " ".join(bits)[:280]

    def _current_work_context(self) -> str:
        """「他手上正在做、不该被打扰的事」——供判定做比对。

        2026-11-13 用户口径：判定娱乐前要和他正在进行的工作比对。
        来源（全部只读、无额外调用）：
          - 引擎 state 的 owner 语义状态（在上班/睡觉）
          - 最近活动流里的 app（他这阵子在用什么软件）
          - 上一拍的 last_human_text（他刚说在做什么）
        """
        bits = []
        try:
            owner = (self._state or {}).get("owner") if isinstance(self._state, dict) else {}
            st = str((owner or {}).get("state") or "")
            if st in ("working",):
                bits.append("他说过在上班/工作")
        except Exception:
            pass
        try:
            from .engine import activity_stream
            tail = activity_stream.read_tail(limit=5) or []
            apps = []
            for row in tail:
                app = str((row or {}).get("app") or "").strip()
                if app and app not in apps:
                    apps.append(app)
            if apps:
                bits.append("近期在用：" + "、".join(apps[:3]))
        except Exception:
            pass
        try:
            last = str((self._last_perceptions or {}).get("last_human_text") or "")[:60]
            if last:
                bits.append("刚说：「%s」" % last)
        except Exception:
            pass
        return "；".join(bits)

    def _screen_vision_text(self) -> str:
        """取一段「画面理解」文字（视觉模型对当前屏幕的描述 + 屏上文字）。

        走「为她所控」的 observe_desktop_screen（实跑验证可用，返回 observation /
        screen_text）。失败 / 超时 / 无返回 → 返回空串：画面素材缺失不阻塞判定链。
        只在语义判定里调用一次（追问到点才走到），不是每拍都调。
        """
        try:
            from .engine import video_semantics as vs
        except Exception:
            return ""
        try:
            got = self._call_entry(
                "browser_history_insights:observe_desktop_screen", {}, timeout=50.0)
        except Exception:
            return ""
        return vs.vision_text_from(got)

    def _semantic_video_verdict(self, parts_now: dict, windows: list):
        """视频语义判定：标题 + 弹幕 + 桌面 → ask_helper → work_video / amusement。

        只在标题规则判出「视频」时才调用（不是每拍）。失败一律返回 None，
        由调用方回落到标题规则。
        """
        try:
            from .engine import video_semantics as vs
        except Exception:
            return None
        try:
            video = parts_now.get("video") if isinstance(parts_now.get("video"), dict) else {}
            title = str(video.get("title") or "")
            bvid = ""
            deep = video.get("current_context") if isinstance(video.get("current_context"), dict) else {}
            bvid = str(deep.get("bvid") or "")
            if not title and not bvid:
                return None
            # 拉弹幕（用户要求把弹幕总结成文字作为判定素材）。
            danmaku_text = ""
            if bvid:
                got = self._call_entry(
                    "browser_history_insights:__llm_tool__bili_video_danmaku",
                    {"bvid": bvid, "parameters": {"bvid": bvid, "limit": 60}},
                    timeout=25.0)
                if isinstance(got, dict):
                    da = got.get("danmakus")
                    if isinstance(da, list):
                        danmaku_text = vs.summarize_danmaku(da)
            question, page_text = vs.build_question(
                title, danmaku_text, vs.desktop_context(windows),
                # 2026-11-13：画面理解是用户点名要求的素材。取不到就留空，
                # 不阻塞整条判定链（缺画面照样能用标题+弹幕判）。
                vision_text=self._screen_vision_text())
            res = self._call_entry(
                "browser_history_insights:ask_helper",
                {"question": question, "page_text": page_text}, timeout=30.0)
            advice = ""
            if isinstance(res, dict):
                advice = str(res.get("advice") or "")
            verdict, basis = vs.parse_verdict(advice)
            if verdict == vs.VERDICT_WORK:
                return "work_video", "semantic_work:" + basis
            if verdict == vs.VERDICT_ENTERTAINMENT:
                return "amusement", "semantic_ent:" + basis
        except Exception:
            return None
        return None

    def _inject_presence_snapshot(self, *, permissions: dict[str, Any] | None) -> dict[str, Any]:
        """现取一次窗口快照（不走 90 秒缓存），静默注入为内部参考（ai_behavior=read）。

        只在主人真说了话的那拍调用；没开「窗口」开关 / 取不到 / 清单为空 → 不注入。
        """
        shot = permissions if isinstance(permissions, dict) else {}
        switches = shot.get("switches") if isinstance(shot.get("switches"), dict) else {}
        if not switches.get("windows"):
            return {"injected": False, "reason": "windows_switch_off"}
        observed = self._call_entry(
            "browser_history_insights:cog_observe_v1",
            {"capability_id": "window.list"}, timeout=SITUATION_CALL_TIMEOUT)
        parsed = self._parse_windows(observed)
        text = build_presence_snapshot((parsed or {}).get("windows"))
        if not text:
            return {"injected": False, "reason": "no_snapshot"}
        result = self._push(visibility=[], ai_behavior="read",
                            parts=[{"type": "text", "text": text}])
        return {"injected": bool(isinstance(result, dict) and result.get("submitted", True)),
                "reason": "ok"}

    def _push(self, **kwargs):
        sender = getattr(self, "push_message", None)
        if sender is None:
            sender = getattr(self.ctx, "push_message", None)
        if sender is None:
            return {"submitted": False, "error": "push_message unavailable"}
        result = sender(**kwargs)
        if inspect.isawaitable(result):
            try:
                asyncio.run(result)
            except RuntimeError:
                loop = asyncio.new_event_loop()
                try:
                    result = loop.run_until_complete(result)
                finally:
                    loop.close()
            else:
                result = {"submitted": True}
        return result

    def _deliver(self, actions: list[dict[str, Any]], query: str = "",
                 *, mood: dict[str, Any] | None = None,
                 perceptions: dict[str, Any] | None = None
                 ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        """投递本轮动作，返回 ``(receipts, outlet_detail, speech_meta)``（本轮私有）。

        ``mood`` 是本轮心境（可缺省）：非空时只作为内部参考里的语气提示透传，
        缺省 / 空时投递内容与旧版逐字一致。

        ``speech_meta`` 记录这一拍的两道新闸（不写共享字段）：
        - ``gate``：为什么允许 / 压掉了开口（awaiting_reply / just_after_user…）；
        - ``claims``：参考文本里的完成断言核对结果（supported / unsupported…）。
        """
        from .engine.music import execute_music_play
        from .engine.outlet import SOURCE, build_pushes, deliver

        V_LABELS = {
            "speak.greet": "打个招呼", "music.play": "放一首歌",
            "speak.comment.music": "提一句你正在听的歌",
            "speak.comment.video": "提一句你正在看的视频",
            "speak.ask.context": "顺着你正在做的事问一句",
            "speak.derive": "顺着你刚才的话接一句",
            "music.practice": "练一会儿歌", "memory.organize": "整理一下记忆",
            "mood.reflect": "静一静、理一理心情", "goal.plan": "排一下接下来的计划",
            # 心层行为谱（H07）：动作名给人看的中文。
            "speak.heart": "说一句心里的话", "mood.heart": "把心里那点动静收一收",
        }

        mood_ref = mood if isinstance(mood, dict) and mood else (
            self._last_mood if isinstance(self._last_mood, dict) and self._last_mood else None
        )
        # 2026-11-12：把真实最近交互事实带进参考文本，避免「主人刚说完话」时
        # 仍产出「你人呢 / 怎么不吭声」这类前提错位的追问。
        perc = perceptions if isinstance(perceptions, dict) else {}
        interaction_facts = {
            "last_human_text": str(perc.get("last_human_text") or ""),
            "gap_seconds": perc.get("gap_seconds"),
            "last_msg_type": str(perc.get("last_msg_type") or ""),
        }
        plans = build_pushes(actions, target_lanlan=self._persona_name(), source=SOURCE,
                             mood=mood_ref, facts=interaction_facts,
                             # 「不理你」：状态在引擎 state 里，这里只读一次转给出口。
                             silent=bool(perc.get("silent_until_hit")))
        outlet_detail = [
            {
                "action": str(plan.get("action") or ""),
                "kind": str(plan.get("kind") or ""),
                "query": str(plan.get("query") or ""),
                "intent_text": str(
                    (((plan.get("kwargs") or {}).get("parts") or [{}])[0] or {}).get("text") or ""
                ),
            }
            for plan in plans
            if isinstance(plan, dict)
        ]
        if not plans:
            return [], outlet_detail, {"gate": {}, "claims": [], "evidence": {}}

        query = str(query or "")
        perc = perceptions if isinstance(perceptions, dict) else {}

        # ── 出声互斥（结构状态，不是冷却）──────────────────────────────
        # 「她真的开口了」不靠计时：上一拍推了一条参考，下一拍聊天里真的多了一条
        # 「她」的发言，才算她刚说完；主人一接话这个状态就结束。
        gate = SpeechGate(self._cursor.get("speech_gate"))
        gate_decision = gate.observe(
            new_human=bool(perc.get("new_human")),
            user_active=bool(perc.get("user_active")),
            chat_changed=bool(perc.get("chat_changed")),
            last_msg_type=str(perc.get("last_msg_type") or ""),
        )
        voice_kinds = ("ask_voice", "do_voice")
        voice_plans = [p for p in plans if isinstance(p, dict) and p.get("kind") in voice_kinds]
        # H10 多拍的结构例外：上一拍是同一形态的前一拍、聊天里确实多了她的一条
        # 发言（observe 判成 awaiting_reply）、主人没有插话（new_human 为假）
        # → 这一拍放行。三个条件全是可观察结构，没有一个秒数。
        beat_tag = {}
        for plan in voice_plans:
            heart_tag = plan.get("heart") if isinstance(plan.get("heart"), dict) else {}
            beat = heart_tag.get("beat") if isinstance(heart_tag, dict) else None
            if isinstance(beat, dict) and beat:
                beat_tag = beat
                break
        if (voice_plans and not gate_decision["allow"]
                and str(gate_decision.get("reason") or "") == "awaiting_reply"
                and not bool(perc.get("new_human"))
                and is_beat_continuation(beat_tag, gate.last_beat)):
            gate_decision = dict(gate_decision, allow=True,
                                 reason="beat_continuation")
        if voice_plans and not gate_decision["allow"]:
            # 压掉但不忘：并进下一次真正允许开口的那一句里。
            for plan in voice_plans:
                gate.defer(str(plan.get("action") or ""), str(plan.get("note") or ""),
                           gate_decision["reason"])
            plans = [p for p in plans if not (isinstance(p, dict) and p.get("kind") in voice_kinds)]

        # ── 先证据后开口：完成类断言必须有真执行器的证据 ─────────────────
        evidence: dict[str, Any] = {}
        claims: list[dict[str, Any]] = []
        remaining_voice = [p for p in plans
                           if isinstance(p, dict) and p.get("kind") in voice_kinds]
        if any(str(p.get("action") or "").startswith("music.") for p in remaining_voice):
            evidence = self._music_claim_evidence()
        for plan in remaining_voice:
            action_name = str(plan.get("action") or "")
            if not action_name.startswith("music."):
                continue
            note = str(plan.get("note") or "")
            guarded, check = guard_note(note, evidence, action=V_LABELS.get(action_name, action_name))
            if check["verdict"] in ("no_claim", "supported"):
                guarded = guarded + evidence_note(evidence)
            check["evidence"] = evidence.get("state") if isinstance(evidence, dict) else ""
            claims.append(check)
            plan["note"] = guarded
            parts = ((plan.get("kwargs") or {}).get("parts") or [])
            if parts and isinstance(parts[0], dict):
                parts[0]["text"] = guarded

        # 被压掉的开口并进这一句：合并，不另起一条。
        if remaining_voice:
            deferred = gate.take_deferred()
            if deferred:
                merged = "；".join(
                    "%s" % V_LABELS.get(str(item.get("action") or ""),
                                        str(item.get("action") or "一件事"))
                    for item in deferred[-SpeechGate.MAX_DEFERRED:]
                )
                plan = remaining_voice[0]
                plan["note"] = str(plan.get("note") or "") + (
                    "（这段时间她一直想提：%s。要提就并进这一句里说，不要再单独发一条。）"
                    % merged
                )
                parts = ((plan.get("kwargs") or {}).get("parts") or [])
                if parts and isinstance(parts[0], dict):
                    parts[0]["text"] = plan["note"]

        def executor(plan):
            client = self._main_client()
            # 动作自己带着触发它的话题词时优先用它：她问过「要放首歌吗」、主人答「好」，
            # 这一轮最后一句人类发言是「好」，拿它去搜歌必然搜不到；查询词要回到问句那时候。
            result = execute_music_play(
                plan,
                search=client.search_music,
                push=self._push,
                base_url=client.base_url,
                source=SOURCE,
                target_lanlan=self._persona_name(),
                query=str(plan.get("query") or query),
            )
            # 2026-11-12：成功播放后留「自播」来源标记（发起者=self）。
            # 感知侧读到同一首歌时据此区分，不把自播当成"主人在听歌"。
            if isinstance(result, dict) and result.get("submitted"):
                track = result.get("track") if isinstance(result.get("track"), dict) else {}
                name = str(track.get("name") or "").strip()
                if name:
                    self._last_self_play = {
                        "name": name,
                        "artist": str(track.get("artist") or "").strip(),
                        "at": time.time(),
                        "origin": "self",
                    }
            return result

        receipts = deliver(self._push, plans, executor=executor)

        # 记下「这一拍真的推了可能让她开口的参考」，下一拍用聊天变化核对是否真说了。
        pushed_voice = [
            item for item in receipts
            if isinstance(item, dict) and str(item.get("kind") or "") in voice_kinds
            and item.get("ok")
        ]
        if pushed_voice:
            # H10：记下这一拍推的是哪一拍（没带拍标签就是 {}），下一拍核对
            # 是不是「同一形态的下一拍」。
            pushed_plan = {}
            for plan in voice_plans:
                if str(plan.get("action") or "") == str(pushed_voice[0].get("action") or ""):
                    pushed_plan = plan
                    break
            pushed_heart = (pushed_plan.get("heart")
                            if isinstance(pushed_plan.get("heart"), dict) else {})
            pushed_beat = (pushed_heart.get("beat")
                           if isinstance(pushed_heart.get("beat"), dict) else None)
            gate.note_pushed(str(perc.get("chat_fingerprint") or ""),
                             str(pushed_voice[0].get("note") or ""),
                             str(pushed_voice[0].get("action") or ""),
                             beat=pushed_beat)
        with self._lock:
            self._cursor["speech_gate"] = gate.snapshot()
            self._save_cursor()
        speech_meta = {
            "gate": gate_decision,
            "claims": claims,
            "evidence": {
                "checked": bool(evidence.get("checked")),
                "state": str(evidence.get("state") or ""),
                "can_claim_done": bool(evidence.get("can_claim_done")),
                "track_id": str(evidence.get("track_id") or ""),
            },
        }
        return receipts, outlet_detail, speech_meta

    def _music_claim_evidence(self) -> dict[str, Any]:
        """向 music_synth 要「现在到底做完了没有」的真证据；拿不到就如实返回未核对。"""
        data = self._call_entry("music_synth:ms_claim_check", {}, timeout=2.0)
        if isinstance(data, dict) and data.get("ok"):
            return data
        return {"ok": False, "checked": False, "state": "unknown",
                "can_claim_done": False,
                "reason": "music_synth 不可用或没有返回真状态"}

    # ---------------- 本地执行出口（缺口 A：练歌 / 理心情） ----------------

    def _practice_once(self) -> tuple[bool, str]:
        """经 music_synth:ms_sing 触发一次演唱；不可用就降级为本地哼唱记录。"""
        data = self._call_entry("music_synth:ms_sing", {"limit": 1}, timeout=LOCAL_EXEC_TIMEOUT)
        if isinstance(data, dict) and data.get("ok"):
            title = str(data.get("title") or data.get("track_id") or "").strip()
            # 只提交了处理 ≠ 已经唱出来：回执文案必须跟着真实状态走。
            if data.get("processing") and not data.get("singing"):
                return True, ("music_synth 已开始处理%s，还没唱好"
                              % (("《%s》" % title) if title else ""))
            return True, "music_synth 已开唱%s" % (("《%s》" % title) if title else "")
        reason = ""
        if isinstance(data, dict):
            reason = str(data.get("error") or data.get("reason") or "").strip()
        if reason:
            return False, "没有可唱的歌（%s），降级为哼唱练习" % reason[:80]
        return False, "music_synth 不可用，降级为哼唱练习"

    def _reflect_once(self, action: dict[str, Any]) -> tuple[bool, str]:
        """把「静一静、理心情」写成一条反思经验；不推送、不打扰。"""
        ledger = self._growth_ledger()
        reason = str(action.get("reason") or "")[:200]
        if ledger is None:
            return False, "本地记下这阵心情（成长账本不可用）"
        try:
            row = ledger.record_experience(
                what_happened="她静了一会儿，理了理心情：%s" % (reason or "没有写理由"),
                source="self_reflection",
                speech_mode="literal",
                appraisal=reason,
                significance="low",
                tags=["mood.reflect", "reflect"],
                evidence_refs=["decision_log:%s" % self._log_file.name],
                evidence_confidence=0.7,
                validity="past_event",
            )
            return True, "反思经验已记入成长账本（%s）" % (row.get("id") or "无 id")
        except Exception as exc:
            # 「账本写入失败」不能糊成一句：写不进去的原因要能看见（预算满 vs 真错误）。
            reason = str(exc)
            if "daily_experience_budget_reached" in reason:
                try:
                    from .growth import DAILY_EXPERIENCE_BUDGET
                except Exception:  # noqa: BLE001 - 只是文案里的上限
                    DAILY_EXPERIENCE_BUDGET = 0
                return False, ("今天的成长账本已记满（%s 条/天），这条只在决策日志里留档"
                               % (DAILY_EXPERIENCE_BUDGET or "上限"))
            self.logger.warning("mood.reflect ledger write failed: %s", reason[:200])
            return False, "本地记下这阵心情（账本写入失败：%s）" % reason[:80]

    def _execute_local(self, actions: list[dict[str, Any]], delivered: list[dict[str, Any]]):
        """给没有宿主执行器的 do 动作补真实执行与回执；返回 (receipts, details)。"""
        receipts: list[dict[str, Any]] = []
        details: list[dict[str, Any]] = []
        done = {str(item.get("action") or "") for item in delivered if isinstance(item, dict)}
        for action in actions or []:
            if not isinstance(action, dict) or str(action.get("type")) != "do":
                continue
            name = str(action.get("action") or "")
            if not name or name in done:
                continue
            if name == "music.practice":
                ok, detail = self._practice_once()
                kind, via = "music_practice", ("music_synth:ms_sing" if ok else "local")
            elif name == "mood.reflect":
                ok, detail = self._reflect_once(action)
                kind, via = "mood_reflect", "local"
            elif name == "mood.heart":
                # 行为谱的「安静」家族（H07）：宿主没有执行器，也不该有 ——
                # 她只是把这阵心里的动静收一收，如实记一条本地回执。
                ok, detail = True, "把这阵心里的动静收一收，不出声"
                kind, via = "heart_quiet", "local"
            elif name.startswith("info."):
                ok, detail = self._collect_info(action)
                try:
                    from .engine.permission_bridge import task_for

                    task = task_for(name) or {}
                except Exception:
                    task = {}
                kind, via = "info_collect", str(task.get("entry") or "browser_history_insights")
            else:
                continue
            receipts.append({
                "kind": kind, "action": name, "ok": True,
                "receipt": {
                    "ok": True, "executed": True, "degraded": not ok,
                    "detail": detail, "via": via,
                },
            })
            details.append({"action": name, "kind": kind, "detail": detail})
            done.add(name)
        return receipts, details

    def _write_inner_record(
        self,
        state_before: dict[str, Any],
        state_after: dict[str, Any],
        actions: list[dict[str, Any]],
        delivered: list[dict[str, Any]],
        obs: dict[str, Any],
        trigger: str,
        *,
        cycle: int,
        error: str = "",
        growth: dict[str, Any] | None = None,
        heart: dict[str, Any] | None = None,
    ) -> None:
        """旁路：把这一轮的观察 / 心境 / 念头 / 决策 / 出口写进 inner_log.jsonl。

        日志失败绝不影响决策主流程（写文件失败只 warning）。所有输入都来自本轮
        私有快照 ``obs``，不去读共享字段，避免并发时把别轮的观察写进这一轮。
        """
        try:
            from .engine.innerlog import log_inner, make_record

            record = make_record(
                now=time.time(),
                cycle=cycle,
                trigger=trigger,
                persona=str(obs.get("persona") or self._persona or ""),
                perceptions=obs.get("perceptions") or {},
                mood=obs.get("mood") or {},
                memory=obs.get("memory") or {},
                state=state_after,
                actions=actions,
                delivered=delivered,
                outlet_detail=obs.get("outlet_detail") or [],
                state_before=state_before,
                error=error,
                speech={"gate": obs.get("speech_gate") or {}},
                decision_log=self._log_file.name,
                growth=growth,
                causal=obs.get("causal") or {},
                heart=heart,
            )
            log_inner(self._inner_log_file, record)
        except Exception:
            self.logger.warning("inner log write failed")

    def _tick_once(
        self, perceptions: dict[str, Any] | None = None, trigger: str = "periodic"
    ) -> dict[str, Any]:
        """跑一次选择。并发 / 引擎缺席 / 脏输入一律返回 ok=false，绝不向宿主抛异常。"""
        if not self._tick_gate.acquire():
            detail = "上一轮 tick 还没跑完（超过 %ds），本次让路" % int(TICK_LOCK_TIMEOUT)
            with self._lock:
                self._last_tick = {
                    "ts": time.time(),
                    "at": _now_iso(),
                    "ok": False,
                    "error": "tick busy",
                    "detail": detail,
                    "cycle": self._cycles,
                }
            return {"ok": False, "error": "tick busy", "detail": detail}
        try:
            return self._tick_locked(perceptions, trigger)
        except Exception as exc:  # 兜底：任何漏网异常都不许冒到宿主
            self._engine_error = "%s: %s" % (type(exc).__name__, exc)
            self.logger.warning("her_heart tick failed: {}", self._engine_error)
            return {"ok": False, "error": "tick failed", "detail": self._engine_error}
        finally:
            self._tick_gate.release()

    def _tick_locked(
        self, perceptions: dict[str, Any] | None, trigger: str
    ) -> dict[str, Any]:
        """在串行门内跑完整的一轮（体检 B1：整轮独占，观察/投递/落盘不交叉）。"""
        with self._lock:
            self._cycles += 1
            cycle = self._cycles
            base_state = copy.deepcopy(self._state)
            pending_outcomes = [
                item
                for item in (self._cursor.get("pending_outcomes") or [])
                if isinstance(item, dict)
            ][-PENDING_OUTCOME_LIMIT:]
            # 心思流（H14）：上一拍只读执行的结果，等这一拍回灌。
            heart_thoughts = [
                item
                for item in (self._cursor.get("heart_thoughts") or [])
                if isinstance(item, dict)
            ][-HEART_THOUGHT_LIMIT:]

        previous = self._last_perceptions if isinstance(self._last_perceptions, dict) else {}
        # 语义层主人状态由 engine 在上一轮从真实原话推出（working / home / sleeping）；
        # 缺省空串，绝不用计时去猜。
        owner = base_state.get("owner") if isinstance(base_state, dict) else None
        owner_state = str(owner.get("state") or "") if isinstance(owner, dict) else ""
        payload, obs = self._perceptions(
            perceptions,
            previous_active=bool(previous.get("user_active")),
            previous_seen=bool(previous),
            pending_asks=base_state.get("pending_asks") if isinstance(base_state, dict) else {},
            extra_events=pending_outcomes,
            owner_state=owner_state,
            permissions=self._permission_snapshot(),
            # 「不理你」（2026-11-13）：上一拍引擎状态里的静默标记 → 出口压制用。
            silent_until_hit=bool((base_state or {}).get("silent_until_hit")),
            # 怀疑系统第五期：引擎上一拍写回的连续怀疑值 → 这一拍心境的一条来源。
            suspicion=base_state.get("suspicion") if isinstance(base_state, dict) else None,
            # 心流层（H06）：上一拍的片段 → 心境来源（滞后一拍，见 _enrich_mood 注释）。
            heart_episodes=_heart_episodes_of(base_state),
            # 心流层（H10）：节拍泵到点 → 这一拍是「补一拍」，心层只取一条到点的拍。
            heart_beat_due=(trigger == "beat"),
        )
        # 心思流（H14）：上一拍的只读结果作为这一拍的输入（只读、只影响心层）。
        if heart_thoughts:
            payload["heart_thoughts"] = [dict(item) for item in heart_thoughts]
        obs["outlet_detail"] = []
        obs["delivery"] = []
        obs["speech_gate"] = {}
        obs["claim_checks"] = []
        obs["claim_evidence"] = {}
        # 心流层（2026-11-14 H02）：这一拍的心帧。引擎缺席 / 报错时留空。
        obs["heart"] = {}

        # 主动接话（第二句自然衍生）：只有这一拍真有主人新发言才会进入；
        # 粗筛 / 模型失败都返回 None（宁可不接，绝不退回「打个招呼」模板）。
        derive_spec = self._derive_reply_candidate(payload, obs, base_state)
        if derive_spec:
            payload["derive"] = derive_spec

        try:
            result = self._engine_tick(base_state, payload)
        except Exception as exc:
            self._engine_error = "%s: %s" % (type(exc).__name__, exc)
            record = {
                "ts": time.time(),
                "at": _now_iso(),
                "ok": False,
                "error": "engine not ready",
                "detail": self._engine_error,
                "cycle": cycle,
            }
            with self._lock:
                self._last_tick = record
                self._last_perceptions = obs["perceptions"]
                self._last_mood = obs["mood"]
                self._last_memory = obs["memory"]
                self._last_perception_errors = list(obs["errors"])
                self._last_outlet_detail = []
                self._last_delivery = []
            self._append_log(record)
            self._write_inner_record(
                base_state, base_state, [], [], obs, trigger, cycle=cycle,
                error="engine not ready: %s" % self._engine_error,
                heart=obs.get("heart") or {},
            )
            return {"ok": False, "error": "engine not ready", "detail": self._engine_error}

        actions = result.get("actions") if isinstance(result, dict) else None
        actions = list(actions) if isinstance(actions, list) else []
        new_state = result.get("state") if isinstance(result, dict) else None
        if not isinstance(new_state, dict):
            new_state = base_state
        # 心流层（2026-11-14 H02）：心帧第一次被宿主消费 —— 只读，不改选择结果。
        heart_frame = result.get("heart_frame") if isinstance(result, dict) else None
        heart_frame = heart_frame if isinstance(heart_frame, dict) else {}
        obs["heart"] = heart_frame

        # H14 心思流：上一拍的结果已被这一拍消费 → 清空游标；这一拍引擎新写回的
        # 请求由宿主**只读**执行，结果存进游标，下一拍作为 payload 回灌。宿主取走
        # 即从 state 里清掉请求 —— 与 pending_outcomes 同一模式，不会堆积。
        heart_requests = _heart_thought_requests(new_state)
        thought_results = self._execute_heart_thoughts(heart_requests)
        if heart_thoughts or heart_requests:
            with self._lock:
                kept = [] if heart_thoughts else list(
                    self._cursor.get("heart_thoughts") or [])
                kept = [item for item in kept if isinstance(item, dict)]
                if thought_results:
                    kept = (kept + thought_results)[-HEART_THOUGHT_LIMIT:]
                self._cursor["heart_thoughts"] = kept
                self._save_cursor()
        if heart_requests:
            _clear_heart_thought_requests(new_state)
            inner = heart_frame.get("inner")
            inner = inner if isinstance(inner, list) else []
            inner.append(
                "心思执行：%d 条请求 → %d 条结果回灌下一拍"
                % (len(heart_requests), len(thought_results)))
            heart_frame["inner"] = inner

        # 回灌上一轮的执行回执（已消费才清空；引擎报错时保留，下一轮再来）。
        if pending_outcomes:
            with self._lock:
                self._cursor["pending_outcomes"] = []
                self._save_cursor()

        delivered, outlet_detail, speech_meta = self._deliver(
            actions, query=str(obs["perceptions"].get("last_human_text") or ""),
            mood=obs["perceptions"].get("mood"),
            perceptions=obs["perceptions"],
        )
        obs["outlet_detail"] = outlet_detail
        obs["delivery"] = delivered
        obs["speech_gate"] = speech_meta.get("gate") or {}
        obs["claim_checks"] = speech_meta.get("claims") or []
        obs["claim_evidence"] = speech_meta.get("evidence") or {}

        # 缺口 A：练歌 / 理心情没有宿主执行器，走本地执行出口并补回执，
        # 让 decision_log、成长账本、inner_log 都能看到"她真的做了"。
        local_receipts, local_details = self._execute_local(actions, delivered)
        if local_receipts:
            delivered = list(delivered) + local_receipts
            obs["delivery"] = delivered
            # 本地动作没有台词，给 inner_log 的 voices 一个可读的 kind 即可。

        # B2：本轮没真正开口的 ask，不占用 30min–6h 的退避窗口。
        base_pending = base_state.get("pending_asks") if isinstance(base_state, dict) else {}
        new_state, undelivered = reconcile_pending_asks(new_state, actions, delivered, base_pending)
        # 主动只读收集：回执 → 任务状态机（initiated → done/failed）+ 写进她的记忆。
        new_state = self._settle_info(new_state, actions, delivered)
        # B4：真执行器（music.play）的回执下一轮作为 outcome 事件回灌。
        next_outcomes = outcome_events(delivered, time.time())

        with self._lock:
            self._state = new_state
            self._engine_error = ""
            self._save_state(new_state)
            if next_outcomes:
                self._cursor["pending_outcomes"] = (
                    list(self._cursor.get("pending_outcomes") or []) + next_outcomes
                )[-PENDING_OUTCOME_LIMIT:]
                self._save_cursor()
            self._last_perceptions = obs["perceptions"]
            self._last_mood = obs["mood"]
            self._last_memory = obs["memory"]
            self._last_causal = obs.get("causal") or {}
            self._last_perception_errors = list(obs["errors"])
            self._last_outlet_detail = outlet_detail
            self._last_delivery = delivered
            self._last_heart = heart_frame
            record = {
                "ts": time.time(),
                "at": _now_iso(),
                "ok": True,
                "cycle": cycle,
                "actions": actions,
                "action_count": len(actions),
                "delivered": delivered,
                "undelivered_asks": list(undelivered),
                "perceptions": obs["perceptions"],
                # 先证据后开口 / 出声互斥：这一拍的两道闸为什么这么判，日志里能直接看见。
                "speech_gate": obs.get("speech_gate") or {},
                "claim_checks": obs.get("claim_checks") or [],
                "claim_evidence": obs.get("claim_evidence") or {},
                # 权限表这一拍读到什么、哪些只读收集被授权（开关名可逐条核对）。
                "permission": obs.get("permission") or {},
                # 感知面快照（屏幕 / 声音 / 视频 / 在场）：日志里能核对为什么开口。
                "situation": obs.get("situation") or {},
                "judge": _judge_summary(obs["perceptions"], actions, new_state),
            }
            if local_details:
                record["local_actions"] = local_details
            if derive_spec:
                # 关系姿态（第二期）：引擎的 _normalize_perceptions 只保留 derive 的
                # 对外字段，relational_posture 不进 actions；这里把候选原样记进决策
                # 日志，保证五值有真实落点（不改 choice.py）。
                record["derive"] = derive_spec
            self._last_tick = record

        # 抉择 → 成长经验（本地账本；失败不影响主流程）。
        growth = self._record_growth(
            actions, delivered, trigger, cycle=cycle, undelivered=undelivered
        )
        record["growth"] = growth

        self._append_log(record)
        # 真执行器（放歌 / 开唱）的回执自动落账：挂到刚写的这条 do 记录上，
        # 不再依赖外部再调 her_heart_action_outcome（那条入口保留，方便宿主侧补记）。
        for item in delivered:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "")
            name = str(item.get("action") or "")
            if not name:
                continue
            raw = item.get("receipt") if isinstance(item.get("receipt"), dict) else {}
            if kind == "music_play":
                track = raw.get("track") if isinstance(raw.get("track"), dict) else {}
                ok = bool(item.get("ok"))
                if ok:
                    detail = "已提交播放：%s%s" % (
                        str(track.get("name") or "未知歌曲"),
                        (" - " + str(track.get("artist"))) if track.get("artist") else "",
                    )
                else:
                    detail = str(raw.get("error") or "执行失败")
            elif kind == "music_practice":
                # 本地执行出口：music_synth:ms_sing 真的开唱才算成功，降级哼唱不算。
                ok = not bool(raw.get("degraded"))
                detail = str(raw.get("detail") or "练唱执行")
            else:
                continue
            self._record_action_outcome(name, ok, detail)
        self._write_inner_record(
            base_state, new_state, actions, delivered, obs, trigger, cycle=cycle,
            growth=growth, heart=obs.get("heart") or {},
        )
        return {
            "ok": True,
            "actions": actions,
            "delivered": delivered,
            "undelivered_asks": list(undelivered),
            "perceptions": obs["perceptions"],
            "state": new_state,
            "heart_frame": heart_frame,
            "growth": growth,
        }

    # ---------------- 周期线程（自己的事件循环） ----------------

    async def _cycle_once(self, trigger: str = "periodic") -> None:
        await asyncio.sleep(0)  # 让出控制权，再跑同步的选择
        await asyncio.to_thread(self._tick_once, None, trigger)

    def _heart_beat_due(self) -> bool:
        """待发队列里有没有到点的拍（H10 节拍泵）。

        只读 ``state.heart.beats`` 的 ``due_at``；读不到 / 脏值 → False。
        到点只是「该看一眼」：真要出声，心层还会按来源再查一次，出口按结构例外放行。
        """
        try:
            now = time.time()
            with self._lock:
                state = self._state if isinstance(self._state, dict) else {}
                heart = state.get("heart") if isinstance(state.get("heart"), dict) else {}
                beats = heart.get("beats") if isinstance(heart.get("beats"), list) else []
                for beat in beats:
                    if not isinstance(beat, dict):
                        continue
                    try:
                        due_at = float(beat.get("due_at") or 0.0)
                    except (TypeError, ValueError):
                        continue
                    if due_at and due_at <= now:
                        return True
        except Exception:
            return False
        return False

    async def _periodic(self) -> None:
        while not self._stop.is_set():
            # 分片等待，停止时不必等满一个周期
            waited = 0.0
            while waited < CYCLE_SECONDS and not self._stop.is_set():
                await asyncio.sleep(0.5)
                waited += 0.5
                if self._stop.is_set():
                    break
                # 心流层多拍（H10）：分片等待里检查「有到期 beat」→ 立刻补一拍。
                # 同一轮 tick 只催一次（_beat_cycle_mark）：失败 / 忙也不会 0.5 秒一刷。
                if (self._heart_beat_due()
                        and self._cycles != self._beat_cycle_mark):
                    try:
                        await self._cycle_once("beat")
                    except Exception:
                        self.logger.exception("her_heart beat cycle failed")
                    self._beat_cycle_mark = self._cycles
            if self._stop.is_set():
                break
            try:
                await self._cycle_once("periodic")
            except Exception:
                self.logger.exception("her_heart cycle failed")

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._periodic())
        except Exception:
            self.logger.exception("her_heart cycle thread stopped")

    # ---------------- 生命周期 ----------------

    async def _reload_heart_config(self) -> None:
        """读 ``plugin.toml`` 的 ``[heart]`` 段 → 每拍 payload["heart_config"]（H03）。

        只在启动 / 重载时读一次（配置改了要 reload 才生效，与其它插件一致）。
        读不到 → 空段：心层按默认 0.5 / real 跑，绝不因为配置问题拖垮 tick。
        """
        section: dict[str, Any] = {}
        try:
            cfg = await self.config.dump(timeout=5.0)
            data = cfg.get("heart") if isinstance(cfg, dict) else None
            if isinstance(data, dict):
                section = dict(data)
        except Exception as exc:  # 配置是旁路：失败只警告
            self.logger.warning(
                "her_heart [heart] config unavailable: {}", type(exc).__name__)
        self._heart_config = section
        self.logger.info("her_heart [heart] config keys: {}", sorted(section))

    @lifecycle(id="startup")
    async def startup(self, **_):
        await self._reload_heart_config()
        self._stop.clear()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._thread_main, name="her-heart-cycle", daemon=True
            )
            self._thread.start()
        self._start_weather()
        # 候选条数据通道：把 static/ 交给宿主静态服务（GET /plugin/her_heart/ui/…）。
        try:
            registered = self.register_static_ui("static")
            self.logger.info("her_heart static ui registered: {}", registered)
        except Exception as exc:
            self.logger.warning("her_heart static ui register failed: {}", exc)
        await asyncio.sleep(0)
        self.logger.info(
            "HerHeart started (cycle={}s, engine={})",
            CYCLE_SECONDS,
            "ready" if not self._engine_error else "missing",
        )
        return Ok({"status": "ready", "cycle_seconds": CYCLE_SECONDS})

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            await asyncio.to_thread(thread.join, 5.0)
        self._thread = None
        return Ok({"status": "stopped"})

    # ---------------- 入口 ----------------

    @plugin_entry(
        id="her_heart_status",
        name="她的心引擎状态",
        description="只读：引擎是否已就位、周期计数、角色/记忆/感知诊断与最近一次决策摘要。",
        input_schema={"type": "object", "properties": {}},
    )
    async def her_heart_status(self, **_):
        ready, detail = self._engine_ready()
        persona = self._persona_name()   # 有原生调用，放在锁外，别卡住周期线程
        with self._lock:
            state_heart = self._state.get("heart") if isinstance(self._state, dict) else None
            if not isinstance(state_heart, dict):
                state_heart = {}
            heart_frame = self._last_heart if isinstance(self._last_heart, dict) else {}
            snapshot = {
                "ok": True,
                "engine_ready": ready,
                "engine_error": detail,
                # 运行版本戳（choice_runtime 里的常量）：重载后据此确认进程跑的是新代码。
                "runtime_rev": RUNTIME_REV,
                "cycles": self._cycles,
                "cycle_seconds": CYCLE_SECONDS,
                "running": bool(self._thread is not None and self._thread.is_alive()),
                "tick_gate": self._tick_gate.stats,
                "last_tick": self._last_tick,
                "state": copy.deepcopy(self._state),
                "persona": persona,
                "memory": copy.deepcopy(self._last_memory),
                "mood": copy.deepcopy(self._last_mood),
                # 心流层（2026-11-14 H02）：条数看持久状态，dominant 看最近一拍的帧。
                "heart": {
                    "episodes": len(state_heart.get("episodes") or []),
                    "dominant": copy.deepcopy(heart_frame.get("dominant")),
                    "last_step_at": state_heart.get("last_step_at") or 0.0,
                },
                "perceptions": copy.deepcopy(self._last_perceptions),
                "delivered": copy.deepcopy(self._last_delivery),
                "data_dir": str(self._data_dir),
                "state_file": str(self._state_file),
                "decision_log": str(self._log_file),
                "inner_log": str(self._inner_log_file),
                "perception_cursor": str(self._cursor_file),
            }
        ledger = self._growth_ledger()
        growth_counts: dict[str, Any] = {}
        if ledger is not None:
            try:
                growth_counts = ledger.snapshot(limit=1).get("counts") or {}
            except Exception:
                growth_counts = {}
        snapshot["growth"] = {
            "file": str(self._growth_file),
            "error": self._growth_error,
            "last": copy.deepcopy(self._last_growth),
            "counts": growth_counts,
        }
        return Ok(snapshot)

    @plugin_entry(
        id="her_heart_choose",
        name="让她做一次选择",
        description="立即跑一次选择引擎，返回动作列表（do / ask / log）、原生表达回执与新的持久化状态。",
        input_schema={"type": "object", "properties": {"perceptions": {"type": "object"}}},
    )
    async def her_heart_choose(self, perceptions=None, **_):
        if perceptions is not None and not isinstance(perceptions, dict):
            return Ok({"ok": False, "error": "perceptions must be an object"})
        result = await asyncio.to_thread(self._tick_once, perceptions, "entry")
        if not result.get("ok"):
            return Ok(result)
        return Ok(
            {
                "ok": True,
                "actions": result["actions"],
                "delivered": result.get("delivered", []),
                "undelivered_asks": result.get("undelivered_asks", []),
                "perceptions": result.get("perceptions", {}),
                "state": result["state"],
                # 心流层（2026-11-14 H02）：这一拍的心帧（dominant / inner / specs…）。
                "heart_frame": result.get("heart_frame") or {},
            }
        )

    @plugin_entry(
        id="her_heart_reconcile",
        name="和她和好",
        description="主人主动求和：张力归零、动量到下限、负面片段转软化；只改心状态，不产生任何外显动作。",
        input_schema={"type": "object", "properties": {}},
    )
    async def her_heart_reconcile(self, **_):
        """H12：面板 / 接口一键和好；只写 ``state["heart"]``，不排动作、不放歌。"""
        from .engine.heart import arc as arc_mod
        from .engine.heart import episodes as episodes_mod
        from .engine.heart import schema as heart_schema

        now = time.time()
        with self._lock:
            state = self._state if isinstance(self._state, dict) else {}
            heart = heart_schema.normalize_heart(state.get("heart"))
            before = copy.deepcopy(heart.get("arc") or {})
            heart["arc"] = arc_mod.reconcile(heart.get("arc"), now)
            softened = episodes_mod.reconcile_soften(heart, now)
            state["heart"] = heart
            self._state = state
            try:
                self._save_state(state)
            except Exception as exc:  # 写盘失败不要把一份改了一半的状态说成成功
                return Ok({"ok": False,
                           "error": "state save failed: %s" % type(exc).__name__})
        return Ok({
            "ok": True,
            "arc": copy.deepcopy(heart["arc"]),
            "before": before,
            "softened": softened,
            # 只改心：没有 do / ask / music.play，也不碰 recent.json。
            "actions": [],
            "outward": [],
        })

    @plugin_entry(
        id="her_heart_log_tail",
        name="最近的选择记录",
        description="只读：返回 data/decision_log.jsonl 里最近若干条周期决策记录。",
        input_schema={
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 200}
            },
        },
    )
    async def her_heart_log_tail(self, limit=20, **_):
        count = _to_int(limit, 20, 1, 200)
        try:
            with self._log_file.open("r", encoding="utf-8") as handle:
                lines = handle.readlines()
        except FileNotFoundError:
            return Ok({"ok": True, "records": [], "total": 0})
        records = []
        for line in lines[-count:]:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return Ok({"ok": True, "records": records, "total": len(lines)})

    # ---------------- 对外接口（给主程序 / 其它插件调用） ----------------

    def _mood_snapshot(self) -> dict[str, Any]:
        with self._lock:
            perceptions = copy.deepcopy(self._last_perceptions) if isinstance(
                self._last_perceptions, dict) else {}
            fallback = copy.deepcopy(self._last_mood) if isinstance(
                self._last_mood, dict) else {}
            tick = int((self._state or {}).get("tick") or 0)
            # 怀疑系统第五期：跨插件只读暴露（forever / presence 用它判断查岗）。
            try:
                suspicion = float((self._state or {}).get("suspicion") or 0.0)
            except (TypeError, ValueError):
                suspicion = 0.0
            if suspicion != suspicion:  # NaN → 0，跨插件读到的永远是 0~1
                suspicion = 0.0
            suspicion = max(0.0, min(1.0, suspicion))
        mood = perceptions.get("mood") if isinstance(perceptions.get("mood"), dict) else fallback
        return {
            "mood": mood if isinstance(mood, dict) else {},
            "tick": tick,
            "mood_source": str(perceptions.get("mood_source") or ""),
            "suspicion": round(suspicion, 3),
        }

    @plugin_entry(
        id="her_heart_mood",
        name="她此刻的心境",
        description="只读：返回最新心境 v2 快照（心境/强度/混合措辞/来源/倾向），无副作用。",
        input_schema={"type": "object", "properties": {}},
    )
    async def her_heart_mood(self, **_):
        snap = self._mood_snapshot()
        mood = snap["mood"]
        payload = {
            "mood": str(mood.get("mood") or ""),
            "mood_zh": str(mood.get("mood_zh") or ""),
            "strength": mood.get("strength"),
            "valence": mood.get("valence"),
            "arousal": mood.get("arousal"),
            "tone_hint": str(mood.get("tone_hint") or ""),
            "attitude_to_owner": str(mood.get("attitude_to_owner") or ""),
            "sources": copy.deepcopy(mood.get("sources") or []),
            "mixed_phrase": str(mood.get("mixed_phrase") or ""),
            "tendencies": copy.deepcopy(mood.get("tendencies") or {}),
            # 第五期：让 forever / presence 跨插件读到连续怀疑值（只读，advisory）。
            "suspicion": snap["suspicion"],
        }
        return Ok({
            "ok": True,
            "mood": payload,
            "tick": snap["tick"],
            "ts": time.time(),
            "mood_source": snap["mood_source"],
            "advisory_only": True,
        })

    def _record_action_outcome(self, name: str, executed: bool, detail: str) -> dict[str, Any]:
        """把外部执行结果挂到最近一条未回执动作上；找不到就追加独立回执条目。"""
        receipt = {
            "executed": bool(executed),
            "detail": str(detail or "")[:200],
            "via": "her_heart_action_outcome",
        }
        attached_cycle = None
        standalone = False
        try:
            with self._lock:
                try:
                    with self._log_file.open("r", encoding="utf-8") as handle:
                        lines = handle.readlines()
                except FileNotFoundError:
                    lines = []
                target = None
                lower = max(-1, len(lines) - 80)
                for index in range(len(lines) - 1, lower, -1):
                    raw = lines[index].strip()
                    if not raw:
                        continue
                    try:
                        record = json.loads(raw)
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(record, dict):
                        continue
                    acts = record.get("actions") if isinstance(record.get("actions"), list) else []
                    if not any(
                        isinstance(a, dict) and str(a.get("action") or "") == name
                        and str(a.get("type") or "") == "do"
                        for a in acts
                    ):
                        continue   # 只给「真的做」的那条挂回执；问句记录不挂
                    delivered = record.get("delivered") if isinstance(
                        record.get("delivered"), list) else []
                    if any(
                        isinstance(d, dict) and str(d.get("action") or "") == name
                        and isinstance(d.get("receipt"), dict)
                        and d["receipt"].get("via") == "her_heart_action_outcome"
                        for d in delivered
                    ):
                        continue   # 这条已经挂过 outcome 回执，继续往前找
                    target = (index, record)
                    break
                if target is not None:
                    index, record = target
                    delivered = record.get("delivered") if isinstance(
                        record.get("delivered"), list) else []
                    delivered.append({
                        "kind": "action_outcome", "action": name,
                        "ok": bool(executed), "receipt": receipt,
                    })
                    record["delivered"] = delivered
                    lines[index] = json.dumps(record, ensure_ascii=False) + "\n"
                    tmp = self._log_file.with_suffix(".jsonl.tmp")
                    with tmp.open("w", encoding="utf-8", newline="\n") as handle:
                        handle.writelines(lines)
                    os.replace(tmp, self._log_file)
                    attached_cycle = record.get("cycle")
                else:
                    self._append_log({
                        "ts": time.time(), "at": _now_iso(), "ok": True,
                        "type": "action_outcome", "action": name,
                        "receipt": receipt,
                        "cycle": (self._state or {}).get("tick"),
                    })
                    standalone = True
        except Exception as exc:
            self.logger.warning("action_outcome write failed: {}", type(exc).__name__)

        growth: dict[str, Any] = {}
        ledger = self._growth_ledger()
        if ledger is not None:
            try:
                row = ledger.record_experience(
                    what_happened="执行回执：%s %s%s" % (
                        name, "成功" if executed else "失败",
                        ("（%s）" % detail) if detail else "",
                    ),
                    source="self_action",
                    speech_mode="literal",
                    appraisal="外部执行结果回传",
                    significance="low",
                    tags=[name, "outcome"],
                    evidence_refs=["decision_log:%s" % self._log_file.name],
                    evidence_confidence=0.9 if executed else 0.5,
                    validity="tool_result",
                )
                growth = {"id": row.get("id"),
                          "outcome": "succeeded" if executed else "failed"}
            except Exception:
                growth = {"error": "growth write failed"}
        return {
            "action": name,
            "executed": bool(executed),
            "detail": receipt["detail"],
            "attached_cycle": attached_cycle,
            "standalone": standalone,
            "growth": growth,
        }

    @plugin_entry(
        id="her_heart_action_outcome",
        name="回传执行结果",
        description="把外部执行结果记进成长账本与决策日志回执（挂到最近未回执的同名动作；找不到则追加独立条目）。",
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string"},
                "ok": {"type": "boolean"},
                "detail": {"type": "string"},
            },
            "required": ["action", "ok"],
        },
    )
    async def her_heart_action_outcome(self, action="", ok=False, detail="", **_):
        name = str(action or "").strip()
        if not name:
            return Ok({"ok": False, "error": "action is required"})
        recorded = await asyncio.to_thread(
            self._record_action_outcome, name, bool(ok), str(detail or "")
        )
        return Ok({"ok": True, "recorded": recorded})
