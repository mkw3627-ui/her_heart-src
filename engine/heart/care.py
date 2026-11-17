# -*- coding: utf-8 -*-
"""为他着想·推断（PLAN 5 H16）。

心层先看「他现在怎么样」，再决定要不要照顾一下：

- ``infer_needs(signals) -> list[need]``：只从**真实感知**推断六种需要 ——
  卡住了 / 熬夜 / 情绪低 / 上头 / 累了 / 在等别人消息。探针、测试、注入的发言
  一律不参与推断（和 H02/H08 的合成隔离同一条原则）；读不到的字段直接不推断，
  绝不臆造。
- ``plan(needs, frame, traits, rng) -> specs``：把需要映射到**现有能力** ——
  ``speak.heart`` 的关心话、``mood.heart`` 的安静陪、``music.play``（只在有
  偏好记忆时）、``info.*``（只在权限桥授权时）。不新开动作家族，不加绕过同意门
  的出口。

纯函数：不读文件 / 不联网 / 不读时钟（时段由 signals 的 ``hour`` 传入），随机只
用调用方给的 ``rng``（H16 的映射是确定性的，``rng`` 预留给 H17 的多条措辞）。

**每条 spec 都带** ``heart.episode_id`` 与 ``heart.synthetic``（H07/H16 同口径）；
来源片段是合成的，``step.py`` 不会调用本模块产出候选（测试输入永不外显）。
"""
from __future__ import annotations

try:  # 权限桥是「为她所控」的只读副本；缺席时 info.* 一律不产生（fail closed）
    from .. import permission_bridge
except Exception:  # pragma: no cover - 正常安装下不会走到
    permission_bridge = None

from ..judge import NEGATIVE_EMOTIONS, POSITIVE_EMOTIONS
from . import shape as shape_mod

try:  # 既有 affection 冷区线（H11/H12）：低于它算「冷淡」；不新增阈值。
    from ..followup_ladder import AFFECTION_MIN_COLD
except Exception:  # pragma: no cover - 正常安装下不会走到
    AFFECTION_MIN_COLD = 0.30

# ── 新增机制常数（计划未规定，标注「新增机制常数、待观察」）─────────────
# 只定义「几点算熬夜 / 连续多久算累了 / 无输入多久算卡住 / 多久没消息算在等」，
# 不参与任何冷却、温度、提交概率。见 REPORT_H16 §3.3。
NIGHT_HOURS = (23, 0, 1, 2, 3, 4)
LONG_SESSION_S = 2 * 60 * 60.0
STUCK_IDLE_S = 5 * 60.0
WAIT_GAP_S = 10 * 60.0
HYPER_AROUSAL = 0.5            # 宿主心情的中性点（与 signals 的 0..1 约定一致）

NEED_ORDER = ("late_night", "stuck", "tired", "low_mood", "hyper", "waiting")

NEED_LABELS = {
    "late_night": "熬夜",
    "stuck": "卡住了",
    "tired": "累了",
    "low_mood": "情绪低",
    "hyper": "上头",
    "waiting": "在等别人消息",
}

# 需要 → 走哪几种能力（是否有偏好记忆 / 是否授权在 plan 里再判）。
_MAP = {
    "late_night": ("speak",),
    "stuck": ("speak", "info"),
    "tired": ("quiet", "music"),
    "low_mood": ("speak", "music"),
    "hyper": ("speak", "music"),
    "waiting": ("quiet", "info"),
}

# 需要 → 该需要下允许使用的 info.*（仍要过权限桥）。
_INFO_BY_NEED = {
    "stuck": ("info.window.list",),
    "waiting": ("info.presence.status",),
}

# 行为定义：id / describe（给主人物模型的参考，不是台词）/ base（候选强度）。
_SPEAK = {
    "late_night": ("care.late_night", "看见这么晚还在忙，轻声劝你早点歇着", 0.58),
    "stuck": ("care.stuck", "看你卡在那儿一阵了，问一句要不要帮你想", 0.55),
    "low_mood": ("care.low_mood", "察觉你语气低落，轻轻问一句怎么了", 0.56),
    "hyper": ("care.hyper", "跟着你的兴奋劲儿应一句，也提醒你别太拼", 0.52),
}
_QUIET = {
    "tired": ("care.tired", "不打扰你，安静陪你把这阵忙完", 0.50),
    "waiting": ("care.waiting", "知道你在等消息，不催你，安静陪着", 0.48),
}
_MUSIC = {
    "tired": ("care.music.rest", "放一首安静的，陪你收个尾", 0.50),
    "low_mood": ("care.music.comfort", "放一首你喜欢过的歌，陪你缓一缓", 0.52),
    "hyper": ("care.music.calm", "放一首慢一点的歌，让劲儿落一落", 0.50),
}


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def _text(value, limit=100):
    return " ".join(str(value or "").split())[:limit]


def _real_texts(signals):
    """主人这一拍真正的发言（探针 / 合成 / 注入一律不算）。"""
    out = []
    for item in signals.get("user_texts") or []:
        if not isinstance(item, dict):
            continue
        if item.get("synthetic"):
            continue
        if str(item.get("origin") or "") not in ("", "user_text"):
            continue
        if not _text(item.get("text")):
            continue
        out.append(item)
    return out


def _has_label(items, names):
    for item in items:
        for label in item.get("labels") or []:
            if (isinstance(label, dict)
                    and str(label.get("label") or "") in names
                    and _num(label.get("intensity"), 0.0) > 0):
                return True
    return False


def _mood(signals):
    mood = signals.get("mood")
    if isinstance(mood, (list, tuple)) and len(mood) >= 2:
        return (_clamp(_num(mood[0], 0.0), -1.0, 1.0),
                _clamp(_num(mood[1], 0.5), 0.0, 1.0))
    return None


def _granted(action, switches):
    """info.* 的授权结论完全交给既有权限桥；桥缺席 / 开关空 = 不授权。"""
    if permission_bridge is None or not isinstance(switches, dict) or not switches:
        return False
    try:
        return bool(permission_bridge.grant(action, switches).get("allowed"))
    except Exception:  # noqa: BLE001 - 授权判定失败一律按未授权
        return False


def _need(need_id, evidence, music_query, switches):
    info = [action for action in _INFO_BY_NEED.get(need_id, ())
            if _granted(action, switches)]
    return {
        "id": need_id,
        "evidence": [item for item in evidence if item],
        "music_query": str(music_query or "")[:40],
        "info": info,
    }


def infer_needs(signals):
    """六种需要里这一拍真正成立的那些（按 ``NEED_ORDER`` 排序，没有就空列表）。

    所有证据都来自本拍的真实感知：本地时段、情境卡的窗口 / 类别、活动流摘要、
    真实发言的 L4 标签、有符号心情、距离上次说话的秒数。没有任何一项是编的。
    """
    sig = signals if isinstance(signals, dict) else {}
    needs = []
    texts = _real_texts(sig)
    mood = _mood(sig)
    detail = sig.get("situation_detail") if isinstance(
        sig.get("situation_detail"), dict) else {}
    category = str(sig.get("situation_category")
                   or detail.get("app_category") or "")
    activity = sig.get("activity") if isinstance(sig.get("activity"), dict) else {}
    current = activity.get("current") if isinstance(
        activity.get("current"), dict) else {}
    app = _text(detail.get("app") or current.get("app"), 60)
    title = _text(detail.get("what_you_do") or current.get("title")
                  or current.get("media"), 100)
    music_query = _text(sig.get("music_preference"), 40)
    switches = (sig.get("permissions") or {}).get("switches") \
        if isinstance(sig.get("permissions"), dict) else {}
    switches = switches if isinstance(switches, dict) else {}
    hour = int(_clamp(_num(sig.get("hour"), -1), -1, 23))
    at_computer = bool(sig.get("at_computer", True))

    # 熬夜：本地时段在深夜，而且确实看到他在电脑前有事在做。
    if (hour in NIGHT_HOURS and at_computer
            and (activity.get("count") or app or title)):
        when = ("凌晨 %d 点" % hour) if hour < 5 else ("晚上 %d 点" % hour)
        evidence = ["%s还在电脑前" % when]
        if title:
            evidence.append("当前窗口：%s" % title)
        needs.append(_need("late_night", evidence, music_query, switches))

    # 卡住了：工作 / 学习窗口已经好一阵没有任何输入。
    idle = max(0.0, _num(current.get("idle_s"), 0.0))
    if category in ("work", "study") and idle >= STUCK_IDLE_S:
        needs.append(_need("stuck", [
            "工作窗口 %s 已经约 %d 分钟没有输入"
            % (title or app or "当前窗口", int(idle // 60)),
        ], music_query, switches))

    # 累了：活动流里同一件事连续做了很久。
    span = max(0.0, _num(activity.get("span_s"), 0.0))
    if span >= LONG_SESSION_S and (app or category):
        evidence = ["同一件事已经连续做了约 %.0f 分钟" % (span / 60.0)]
        if app:
            evidence.append("一直在：%s" % app)
        needs.append(_need("tired", evidence, music_query, switches))

    # 情绪低：真实发言有负标签，或这一拍的（有符号）心情为负。
    negative_text = _has_label(texts, NEGATIVE_EMOTIONS)
    if negative_text or (mood is not None and mood[0] < 0):
        evidence = []
        if mood is not None:
            evidence.append("这一拍的心情 valence=%.2f" % mood[0])
        for item in texts:
            if _has_label([item], NEGATIVE_EMOTIONS):
                evidence.append("主人说：%s" % _text(item.get("text"), 40))
                break
        needs.append(_need("low_mood", evidence, music_query, switches))

    # 上头：主人确实带着正面情绪在说，而且这一拍的心情是兴奋的。只有心情偏正面
    # （valence > 0）不算 —— 平静的开心不是「上头」，避免把普通好心情误读成亢奋。
    positive_text = _has_label(texts, POSITIVE_EMOTIONS)
    if positive_text and mood is not None and mood[1] > HYPER_AROUSAL:
        evidence = ["这一拍的心情 arousal=%.2f" % mood[1]]
        for item in texts:
            if _has_label([item], POSITIVE_EMOTIONS):
                evidence.append("主人说：%s" % _text(item.get("text"), 40))
                break
        needs.append(_need("hyper", evidence, music_query, switches))

    # 在等别人消息：提到了别人，而且距上一条消息已经很久没有新动静。
    # 「提到」和「很久没消息」可以发生在同一拍：他的最后一条就是这句提到别人的话，
    # 之后一直没回音。合成输入（探针）不参与 —— 测试发言不制造真实等待。
    other = _text(sig.get("other_mention"), 20)
    gap = max(0.0, _num(sig.get("gap_seconds"), 0.0))
    if other and gap >= WAIT_GAP_S and not sig.get("synthetic_only"):
        needs.append(_need("waiting", [
            "提到「%s」之后已经 %.0f 分钟没有新消息" % (other, gap / 60.0),
        ], music_query, switches))

    needs.sort(key=lambda item: NEED_ORDER.index(item["id"]))
    return needs


def _base_spec(action, need, behavior_id, describe, base, episode_id,
               synthetic, *, family, outward, query=""):
    """一条关心候选（形状同 choice 内部 spec，只多一个 ``heart`` 键）。"""
    evidence = "；".join(need.get("evidence") or [])
    reason = describe if not evidence else "%s（%s）" % (describe, evidence)
    spec = {
        "action": action,
        "source": "heart:care:%s" % need["id"],
        "strength": round(_clamp(base, 0.05, 0.95), 4),
        "reason": reason,
        "outward": bool(outward),
        "heart": {
            "behavior": {
                "id": behavior_id,
                "family": family,
                "describe": describe,
                "outward": bool(outward),
            },
            "episode_id": str(episode_id or ""),
            "synthetic": bool(synthetic),
            "outward": bool(outward),
            "care": {
                "need": need["id"],
                "evidence": list(need.get("evidence") or []),
            },
        },
    }
    if query:
        spec["query"] = query
    return spec


def plan(needs, frame, traits, rng):
    """需要 → 候选 specs；每拍最多一条关心话 + 一条陪伴（歌或安静）+ 一条只读收集。

    - 关心话：``speak.heart``（明面，照常走执行门与开口间隔）；
    - 陪伴：有偏好记忆时 ``music.play``（照常走放歌的既有门），否则 ``mood.heart``
      安静陪（暗地，只记账）；
    - 只读收集：``info.*``，只在该需要下**权限桥已授权**时出现；未授权一条都不生成。

    ``traits`` / ``rng`` 是计划里的签名（H17 会用），H16 的映射是确定性的。
    """
    rows = [item for item in needs or []
            if isinstance(item, dict) and item.get("id") in NEED_ORDER]
    if not rows:
        return []
    rows.sort(key=lambda item: NEED_ORDER.index(item["id"]))
    episode_id = str(rows[0].get("episode_id") or "")
    synthetic = bool(rows[0].get("synthetic"))
    specs = []

    speak_need = next((item for item in rows
                       if "speak" in _MAP.get(item["id"], ())), None)
    if speak_need is not None:
        behavior_id, describe, base = _SPEAK[speak_need["id"]]
        specs.append(_base_spec(
            "speak.heart", speak_need, behavior_id, describe, base,
            episode_id, synthetic, family="speak", outward=True))

    music_need = next((item for item in rows
                       if "music" in _MAP.get(item["id"], ())
                       and item.get("music_query")), None)
    if music_need is not None:
        behavior_id, describe, base = _MUSIC[music_need["id"]]
        specs.append(_base_spec(
            "music.play", music_need, behavior_id, describe, base,
            episode_id, synthetic, family="music", outward=True,
            query=music_need["music_query"]))
    else:
        quiet_need = next((item for item in rows
                           if "quiet" in _MAP.get(item["id"], ())), None)
        if quiet_need is not None:
            behavior_id, describe, base = _QUIET[quiet_need["id"]]
            specs.append(_base_spec(
                "mood.heart", quiet_need, behavior_id, describe, base,
                episode_id, synthetic, family="quiet", outward=False))

    info_need = next((item for item in rows if item.get("info")), None)
    if info_need is not None:
        action = str(info_need["info"][0])
        behavior_id, describe, base = _SPEAK.get(
            info_need["id"], ("care.info", "自己去看一眼", 0.46))
        specs.append(_base_spec(
            action, info_need, "care.info.%s" % action.split(".")[-1],
            "自己去看一眼：%s" % describe, base, episode_id, synthetic,
            family="info", outward=False))
    return specs


def describe_need(need):
    """一句给人看的 inner：看见什么就说什么（证据原样带上）。"""
    label = NEED_LABELS.get(str(need.get("id") or ""), str(need.get("id") or "?"))
    evidence = "；".join(need.get("evidence") or [])
    return "为他着想：%s%s" % (label, ("（%s）" % evidence) if evidence else "")


# ── H17 情绪交叉：憋着的关心 / 和好后带出 / 冷战破防 ───────────────────
# 这里没有任何冷却时间或阈值：是不是「还气着」看主导片段阶段，是不是「同一段
# 冷战」看 arc.opened_at（每次冲突抬头都会变），破没破看 HeartState 里记下的
# care_break_at。全部是结构判定。
CONFLICT_EMOTIONS = ("anger", "hurt")
ENDED_PHASES = ("softening", "aftertaste")
BREAK_NEEDS = ("late_night", "tired")

_BREAK_SPEAK = {
    "late_night": ("care.break.late_night",
                   "冷着，还是没忍住看了眼时间，想让你早点睡", 0.60),
    "tired": ("care.break.tired",
              "冷着，还是没忍住想让你歇一会儿", 0.58),
}


def conflict_holding(frame):
    """主导片段是 anger/hurt 且还在气头上（没软化、也没到结束的余味）→ True。"""
    frame = frame if isinstance(frame, dict) else {}
    dominant = frame.get("dominant") if isinstance(frame.get("dominant"), dict) else {}
    emotion = str(dominant.get("emotion") or "")
    phase = str(dominant.get("phase") or "")
    return emotion in CONFLICT_EMOTIONS and phase not in ENDED_PHASES


def _key(item):
    return (str(item.get("need") or ""), str(item.get("episode_id") or ""))


def hold(heart, needs, episode_id, now):
    """把这一拍的关心**憋着**记进 care_held（said=False）；返回新憋下的 need id。"""
    if not isinstance(heart, dict):
        return []
    held = [item for item in heart.get("care_held") or []
            if isinstance(item, dict)]
    existing = {_key(item): item for item in held}
    fresh = []
    for need in needs or []:
        key = (str(need.get("id") or ""), str(episode_id or ""))
        item = existing.get(key)
        if item is not None:
            item["last_at"] = round(now, 3)
            if need.get("evidence"):
                item["evidence"] = list(need.get("evidence") or [])
            continue
        held.append({
            "need": key[0],
            "episode_id": key[1],
            "first_at": round(now, 3),
            "last_at": round(now, 3),
            "said": False,
            "evidence": list(need.get("evidence") or []),
        })
        fresh.append(key[0])
    heart["care_held"] = held
    return fresh


def held_unsaid(heart):
    """还没说出口的关心（维持原顺序）。"""
    if not isinstance(heart, dict):
        return []
    return [item for item in heart.get("care_held") or []
            if isinstance(item, dict) and item.get("said") is not True]


def mark_said(heart, need_id, episode_id, now):
    """把某条憋着的关心标成已经带出（不删除，供 H18 断层扫描看到读写）。"""
    for item in heart.get("care_held") or []:
        if not isinstance(item, dict):
            continue
        if (str(item.get("need") or "") == str(need_id)
                and str(item.get("episode_id") or "") == str(episode_id or "")):
            item["said"] = True
            item["said_at"] = round(now, 3)


def cold_break_need(heart, arc, affection, needs):
    """冷战里能不能破一次防：同一段冲突弧线只破一次，需求限定熬夜 / 累了。

    「affection 不低」复用既有冷区线（``AFFECTION_MIN_COLD``），不新增阈值；
    「同一段冷战」看 ``arc.opened_at``；破没破看 ``heart.care_break_at``。
    """
    if not isinstance(heart, dict):
        return None
    try:
        opened = float((arc or {}).get("opened_at") or 0.0)
    except (TypeError, ValueError):
        return None
    if opened <= 0.0:
        return None
    try:
        from . import arc as arc_mod
        if not arc_mod.is_open(arc):
            return None
    except Exception:  # noqa: BLE001 - 判定失败按「不破防」，宁可不打扰
        return None
    try:
        if float(affection) <= AFFECTION_MIN_COLD:
            return None
    except (TypeError, ValueError):
        return None
    try:
        broken_at = float(heart.get("care_break_at") or 0.0)
    except (TypeError, ValueError):
        broken_at = 0.0
    if abs(broken_at - opened) < 1e-6:
        return None
    for need in needs or []:
        if str(need.get("id") or "") in BREAK_NEEDS:
            return need
    return None


def mark_break(heart, arc, now):
    """记下「这一段冷战已经破过一次」；用弧线的 opened_at 做结构标记。"""
    if not isinstance(heart, dict):
        return
    try:
        heart["care_break_at"] = round(float((arc or {}).get("opened_at") or 0.0), 3)
    except (TypeError, ValueError):
        heart["care_break_at"] = 0.0


def breakthrough_spec(need, episode_id, synthetic):
    """冷战破防的那一句关心话：speak.heart，形态固定 mono（只说一小句）。"""
    need_id = str(need.get("id") or "")
    behavior_id, describe, base = _BREAK_SPEAK.get(
        need_id, ("care.break", "冷着，还是没忍住关心了一句", 0.58))
    spec = _base_spec("speak.heart", need, behavior_id, describe, base,
                      episode_id, synthetic, family="speak", outward=True)
    spec["source"] = "heart:care:break:%s" % need_id
    mono = shape_mod.SHAPES["mono"]
    spec["heart"]["shape"] = {"id": "mono", "beats": 1,
                              "instruction": mono["instruction"]}
    return spec


def emit_held(spec, heart, now):
    """和好后的 afterthought 拍：把憋着的关心带进这一句的参考里，并标 said。

    不写台词：只把「当时看到的事实」作为背景附上，句子由主人物模型自己说。
    """
    if not isinstance(spec, dict) or not isinstance(heart, dict):
        return []
    items = held_unsaid(heart)
    if not items:
        return []
    tag = spec.get("heart") if isinstance(spec.get("heart"), dict) else {}
    episode_id = str(tag.get("episode_id") or "")
    picked = [item for item in items
              if str(item.get("episode_id") or "") in ("", episode_id)]
    if not picked:
        return []
    notes = []
    carried = []
    reason = str(spec.get("reason") or "")
    for item in picked:
        need_id = str(item.get("need") or "")
        evidence = "；".join(item.get("evidence") or [])
        if not evidence:
            evidence = NEED_LABELS.get(need_id, need_id)
        reason = "%s；想起之前看到的：%s（当时没说）" % (reason, evidence)
        carried.append({"need": need_id, "evidence": list(item.get("evidence") or [])})
        item["said"] = True
        item["said_at"] = round(now, 3)
        notes.append("和好后带出憋着的关心：%s（%s）"
                     % (NEED_LABELS.get(need_id, need_id), evidence))
    spec["reason"] = reason
    tag.setdefault("care", {})["held"] = carried
    return notes


def prune_held(heart, current_keys):
    """收拾 care_held：说过的只留当前仍成立的需要；没说的留到来源片段消失为止。"""
    if not isinstance(heart, dict):
        return
    episodes = {str(ep.get("id") or "") for ep in heart.get("episodes") or []
                if isinstance(ep, dict)}
    kept = []
    for item in heart.get("care_held") or []:
        if not isinstance(item, dict):
            continue
        key = _key(item)
        episode_id = key[1]
        if item.get("said") is True:
            if key in current_keys:
                kept.append(item)
            continue
        if not episode_id or episode_id in episodes:
            kept.append(item)
    heart["care_held"] = kept
