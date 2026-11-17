# -*- coding: utf-8 -*-
"""Signals：把已规范化的感知压成「心能看的东西」（PLAN 2.3）。

读不到的一律给默认值，**不抛异常**；不 import choice（会循环导入），关键词表由
``choice_tick`` 调用时经 ``markers=`` 传入，本文件不复制任何关键词。
"""
from __future__ import annotations

import time

from ..judge import NEGATIVE_EMOTIONS, POSITIVE_EMOTIONS

# 这些事件类型不是「主人说的话」：反馈 / 时段信号 / 结果回执。
_NON_SPEECH_EVENTS = (
    "accept", "accept_soft", "accept_deferred", "reject", "reject_soft",
    "slot_fill", "slot_miss", "off_topic", "silence", "outcome", "result",
    "user_return", "idle",
)

_SYNTHETIC_ORIGINS = ("smoke", "synthetic", "test")


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _clamp(value, low, high):
    return max(low, min(high, value))


def _labels_of(event):
    judge = event.get("judge") if isinstance(event.get("judge"), dict) else {}
    l4 = judge.get("l4") if isinstance(judge.get("l4"), dict) else {}
    out = []
    for label in l4.get("labels") or []:
        if not isinstance(label, dict):
            continue
        name = str(label.get("label") or "").strip()
        if not name:
            continue
        out.append({"label": name,
                    "intensity": round(_clamp(_num(label.get("intensity"), 0.0), 0.0, 1.0), 3)})
    return out


def _user_texts(percepts):
    items = []
    events = percepts.get("events")
    if not isinstance(events, (list, tuple)):
        return items
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("type") or "").strip().lower()
        if kind in _NON_SPEECH_EVENTS:
            continue
        text = str(event.get("text") or "").strip()
        if not text:
            continue
        origin = str(event.get("origin") or "").strip()
        synthetic = (bool(event.get("synthetic"))
                     or origin.lower() in _SYNTHETIC_ORIGINS)
        items.append({
            "text": text,
            "ts": _num(event.get("ts"), 0.0),
            "event_type": kind,
            "labels": _labels_of(event),
            "origin": origin,
            "synthetic": bool(synthetic),
        })
    return items


def _pending_ask(state, now):
    asks = state.get("pending_asks")
    if not isinstance(asks, dict):
        return None
    best = None
    for action in asks:
        item = asks[action]
        if not isinstance(item, dict):
            continue
        asked = _num(item.get("asked_at"), 0.0)
        if asked <= 0:
            continue
        if best is None or asked > best[0]:
            best = (asked, action, item)
    if best is None:
        return None
    asked, action, item = best
    return {
        "action": str(action),
        "follow_up_count": max(int(_num(item.get("follow_up_count"), 0)), 0),
        "minutes_waiting": round(max(0.0, (now - asked) / 60.0), 1),
    }


def _signed_mood(raw):
    """原始心情 → ``[valence_signed(-1..1), arousal(0..1)]``。

    宿主心情沿用 her_heart 老约定 ``valence`` 是 0..1（中性 0.5，见 engine/README 12.1），
    心流层统一用有符号刻度：优先取原始的 ``valence_signed``，没有就 ``2 * valence - 1``。
    原始 mood 不是 dict → None。
    """
    mood = raw.get("mood")
    if not isinstance(mood, dict):
        return None
    arousal = round(_clamp(_num(mood.get("arousal"), 0.5), 0.0, 1.0), 4)
    signed = mood.get("valence_signed")
    if signed is None:
        valence = _num(mood.get("valence"), 0.5)  # 0..1 老约定，中性 0.5
        signed = 2.0 * valence - 1.0
    return [round(_clamp(_num(signed, 0.0), -1.0, 1.0), 4), arousal]


def _probe(raw):
    data = raw.get("heart_probe")
    if not isinstance(data, dict):
        return {"active": False, "purge": False}
    return {"active": bool(data.get("active")), "purge": bool(data.get("purge"))}


def reply_after_behavior(user_texts, last_behavior):
    """``last_behavior`` 之后主人**第一条真实发言**（H08）；没有就返回 ``None``。

    只认 ``origin == "user_text"`` 且未标合成的条目：探针（``origin="probe"``）、
    冒烟 / 测试输入、``/choose`` 注入（宿主改成 ``origin="override"``）一律不算——
    合成发言永远不参与行为效果学习（延续 H02/H04/H05/H06/H07 的合成隔离）。

    返回 ``{"text", "ts", "delay_s", "polarity", "labels"}``：

    - ``delay_s``：这条发言距行为选中的秒数；两边的 ts 只要有一边缺失（<= 0）就是
      ``None``（不猜速度，也不因此判好坏）；
    - ``polarity``：L4 正标签强度之和 − 负标签强度之和（neutral 不计）。

    带 ts 但早于 / 等于行为时间的发言不算「之后」；不带 ts 的发言视为本拍新到的
    发言（signals 只装这一拍的感知），交给 ``judge_last_behavior`` 判。
    """
    if not isinstance(last_behavior, dict):
        return None
    if not str(last_behavior.get("id") or ""):
        return None
    at = _num(last_behavior.get("at"), 0.0)
    for item in user_texts or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("origin") or "") != "user_text" or item.get("synthetic"):
            continue
        ts = _num(item.get("ts"), 0.0)
        if ts > 0 and at > 0 and ts <= at:
            continue
        labels = [label for label in item.get("labels") or []
                  if isinstance(label, dict)]
        positive = sum(_num(label.get("intensity"), 0.0) for label in labels
                       if str(label.get("label") or "") in POSITIVE_EMOTIONS)
        negative = sum(_num(label.get("intensity"), 0.0) for label in labels
                       if str(label.get("label") or "") in NEGATIVE_EMOTIONS)
        delay = round(max(0.0, ts - at), 1) if (ts > 0 and at > 0) else None
        return {
            "text": str(item.get("text") or "")[:80],
            "ts": ts,
            "delay_s": delay,
            "polarity": round(positive - negative, 3),
            "labels": [{"label": str(label.get("label") or ""),
                        "intensity": _num(label.get("intensity"), 0.0)}
                       for label in labels],
        }
    return None


def _probe_texts(raw, active, now):
    """``heart_probe.user_texts`` → 与真实发言同形状的合成输入（PLAN 5 H02）。

    探针只在 ``active`` 时生效；每一条都**强制** ``synthetic=True``、``origin="probe"``，
    长度与 ``sanitize_perception_override`` 的上限一致（200 字）。脏条目直接丢弃。
    """
    if not active:
        return []
    data = raw.get("heart_probe")
    if not isinstance(data, dict):
        return []
    items = []
    for item in data.get("user_texts") or []:
        text = ""
        ts = now
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()[:200]
            ts = _num(item.get("ts"), now)
        elif isinstance(item, str):
            text = item.strip()[:200]
        if not text:
            continue
        items.append({
            "text": text,
            "ts": ts,
            "event_type": "probe",
            "labels": [],
            "origin": "probe",
            "synthetic": True,
        })
    return items


def _hour_of(now):
    """本地时段（0–23）；now 读不出来时给 -1（心层据此不推断「熬夜」）。"""
    try:
        return int(time.localtime(now).tm_hour)
    except (OSError, OverflowError, ValueError):
        return -1


_SITUATION_KEYS = ("what_you_do", "app", "app_category",
                   "task_importance", "interruptibility", "presence")


def _situation_detail(card):
    """情境卡里「主人在做什么」的细节（H16）；缺哪项就不出现哪项。"""
    if not isinstance(card, dict):
        return {}
    out = {}
    for key in _SITUATION_KEYS:
        value = card.get(key)
        if value is None or value == "":
            continue
        out[key] = value
    return out


def _activity_summary(raw):
    """活动流记录摘要（H16）：条数 / 跨度 / 当前一条 / 最近的应用与标题。

    只做形状消毒与「最近」排序，不判断内容；空 / 读不到 → 全空。
    """
    rows = raw.get("activity_records")
    empty = {"count": 0, "span_s": 0.0, "current": {},
             "apps": [], "titles": []}
    if not isinstance(rows, (list, tuple)) or not rows:
        return dict(empty)
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        app = " ".join(str(row.get("app") or "").split())[:60]
        title = " ".join(str(row.get("title") or "").split())[:100]
        media = " ".join(str(row.get("media") or "").split())[:60]
        if not (app or title or media):
            continue
        items.append({
            "ts": _num(row.get("ts"), 0.0),
            "app": app,
            "title": title,
            "media": media,
            "idle_s": max(0.0, _num(row.get("idle_s"), 0.0)),
        })
    if not items:
        return dict(empty)
    items.sort(key=lambda item: item["ts"])
    stamps = [item["ts"] for item in items if item["ts"] > 0]
    span = round(max(stamps) - min(stamps), 3) if len(stamps) >= 2 else 0.0
    apps, titles = [], []
    for item in reversed(items):
        if item["app"] and item["app"] not in apps:
            apps.append(item["app"])
        label = item["title"] or item["media"]
        if label and label not in titles:
            titles.append(label)
        if len(apps) >= 5 and len(titles) >= 5:
            break
    return {
        "count": len(items),
        "span_s": span,
        "current": dict(items[-1]),
        "apps": apps[:5],
        "titles": titles[:5],
    }


_MUSIC_WORDS = ("歌", "音乐", "曲子", "专辑", "playlist")
_LIKE_WORDS = ("喜欢", "爱听", "常听", "在听", "最爱")


def _music_preference(raw):
    """偏好记忆里的「歌名」；没有就返回 ""（care 只在有时才映射 music.play）。

    只读宿主给的事实文本，不检索、不写记忆。歌名优先取书名号 / 引号里的原文，
    否则取「喜欢听 / 喜欢 / 爱听」后面到标点前的一小段。抽出的是数据，不是指令。
    """
    memory = raw.get("memory")
    facts = memory.get("facts") if isinstance(memory, dict) else None
    if not isinstance(facts, (list, tuple)):
        return ""
    for fact in facts[:8]:
        if not isinstance(fact, dict):
            continue
        text = " ".join(str(fact.get("text") or "").split())[:200]
        if not text:
            continue
        if not any(word in text for word in _MUSIC_WORDS):
            continue
        if not any(word in text for word in _LIKE_WORDS):
            continue
        for left, right in (("《", "》"), ("「", "」"), ("“", "”"), ('"', '"')):
            start = text.find(left)
            if start < 0:
                continue
            end = text.find(right, start + len(left))
            if end > start:
                title = text[start + len(left):end].strip()
                if title:
                    return title[:40]
        for marker in ("喜欢听", "喜欢", "爱听", "常听", "在听"):
            index = text.find(marker)
            if index < 0:
                continue
            tail = text[index + len(marker):]
            for sep in ("，", "。", "、", "；", ",", ".", " ", "（", "("):
                tail = tail.split(sep)[0]
            tail = tail.strip(" 的了吧啊呀")
            for suffix in ("这首歌", "这首", "歌曲", "歌"):
                if tail.endswith(suffix):
                    tail = tail[:-len(suffix)].rstrip()
                    break
            if tail:
                return tail[:40]
    return ""


def _permission_payload(raw):
    """《为她所控》开关表（H16：care 的 info.* 只在这张表授权时才出现）。"""
    data = raw.get("permissions")
    if not isinstance(data, dict):
        return {"ok": False, "tier": "", "switches": {}}
    switches = {}
    raw_switches = data.get("switches")
    if isinstance(raw_switches, dict):
        for key in raw_switches:
            switches[str(key)] = bool(raw_switches[key])
    return {
        "ok": bool(data.get("ok")),
        "tier": str(data.get("tier") or "")[:24],
        "switches": switches,
    }


def build_signals(percepts, raw_percepts, state, now, *, markers=None,
                  situation_card=None):
    """本拍心层可读的全部信号（PLAN 2.3）。纯函数，不改入参。"""
    p = percepts if isinstance(percepts, dict) else {}
    raw = raw_percepts if isinstance(raw_percepts, dict) else {}
    st = state if isinstance(state, dict) else {}
    now = _num(now, 0.0)

    mark = markers if isinstance(markers, dict) else {}
    anger_markers = tuple(mark.get("anger") or ())
    other_markers = tuple(mark.get("other") or ())
    loyal_markers = tuple(mark.get("loyal") or ())

    probe = _probe(raw)
    # 合成探针输入：与真实发言同形，但全部 synthetic —— 心层看得见，旧引擎看不见
    # （它们不是 events），出口层也永远不会让它们变成明面动作。
    user_texts = _user_texts(p) + _probe_texts(raw, probe["active"], now)
    folded = [item["text"].casefold() for item in user_texts]

    anger_hit = any(m and m in text for text in folded for m in anger_markers)
    loyal_hit = any(m and m in text for text in folded for m in loyal_markers)
    other_mention = ""
    for text in folded:
        for marker in other_markers:
            if marker and marker in text:
                other_mention = marker
                break
        if other_mention:
            break

    derive = p.get("derive") if isinstance(p.get("derive"), dict) else {}
    evidence_match = str(derive.get("evidence_match") or "").strip().lower()
    if evidence_match not in ("match", "mismatch", "none"):
        evidence_match = "none"

    situation = p.get("situation") if isinstance(p.get("situation"), dict) else {}
    card = situation_card if isinstance(situation_card, dict) else {}
    # 宿主给的 situation 是原始快照（只有 parts/errors），类别在 build_card 的输出里；
    # choice 用 situation_card= 传进来。保留快照回退，兼容测试直接注入的 card。
    situation_category = str(card.get("app_category")
                             or situation.get("app_category") or "")
    # H16：情境细节 / 活动流摘要 / 本地时段 / 偏好记忆 / 权限开关 —— 都是「看到的
    # 事实」，care 只据此推断需要；缺哪项就不推断哪项。
    situation_detail = _situation_detail(card)
    activity = _activity_summary(raw)
    hour = _hour_of(now)
    music_preference = _music_preference(raw)
    permissions_payload = _permission_payload(raw)
    owner = st.get("owner") if isinstance(st.get("owner"), dict) else {}

    mood = _signed_mood(raw)

    # H08：上一次行为之后主人的第一条真实发言（行为被抽中后落在 state 里，
    # 本拍 [S6] 判效果时读它；判完 `judged=True`，同一条行为不会重复记账）。
    heart_state = st.get("heart") if isinstance(st.get("heart"), dict) else {}
    reply = reply_after_behavior(user_texts, heart_state.get("last_behavior"))

    config = raw.get("heart_config")
    thoughts = raw.get("heart_thoughts")

    # H13：陪伴核心的只读信号（forever_companion → payload）。action 是 id 字符串；
    # valence 历史只留最近三个样本（连续两拍上升要三段）。读不到 = 不约束。
    companion_action = str(raw.get("companion_action") or "").strip()[:40]
    if not companion_action:
        companion = raw.get("companion")
        if isinstance(companion, dict):
            companion_action = str(companion.get("action") or "").strip()[:40]
    companion_history = []
    raw_history = raw.get("companion_valence_history")
    if isinstance(raw_history, (list, tuple)):
        for item in list(raw_history)[-3:]:
            if isinstance(item, bool):
                continue
            try:
                value = float(item)
            except (TypeError, ValueError):
                continue
            if value == value:  # NaN
                companion_history.append(round(value, 4))

    return {
        "now": now,
        "tick": max(int(_num(st.get("tick"), 0)), 0),
        "user_texts": user_texts,
        "anger_point_hit": bool(anger_hit),
        "other_mention": other_mention,
        "loyal_hit": bool(loyal_hit),
        "evidence_match": evidence_match,
        "suspicion": round(_clamp(_num(st.get("suspicion"), 0.0), 0.0, 1.0), 4),
        "affection": round(_clamp(_num(st.get("affection"), 0.75), 0.0, 1.0), 4),
        "silent_until_hit": bool(st.get("silent_until_hit")),
        "pending_ask": _pending_ask(st, now),
        "gap_seconds": max(0.0, _num(p.get("gap_seconds"), 0.0)),
        "at_computer": bool(p.get("at_computer", True)),
        "user_active": bool(p.get("user_active")),
        "quiet_hours": bool(p.get("quiet_hours")),
        "owner_state": str(owner.get("state") or ""),
        "screen_scene": str(p.get("screen_scene") or ""),
        "situation_category": situation_category,
        "situation_detail": situation_detail,
        "activity": activity,
        "hour": hour,
        "music_preference": music_preference,
        "permissions": permissions_payload,
        "mood": mood,
        "companion_action": companion_action,
        "companion_valence_history": companion_history,
        "config": config if isinstance(config, dict) else {},
        "thought_results": thoughts if isinstance(thoughts, list) else [],
        "beat_due": bool(raw.get("heart_beat_due")),
        "probe": probe,
        "reply_after_behavior": reply,
        "synthetic_only": bool(user_texts) and all(t["synthetic"] for t in user_texts),
    }
