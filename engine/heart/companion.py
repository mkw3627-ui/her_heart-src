# -*- coding: utf-8 -*-
"""永远的陪伴联动（PLAN 5 H13）。

把 forever_companion 的连续心境（只读）接进心流层：它的 ``action`` 决定这一拍
**约束**（能不能主动开口 / 话能有多长 / 允许放开来），她的主导片段阶段决定
**建议**用哪件陪伴心情工具。全部只建议、只约束，**不直接调 set_mood**，也不
产生任何新动作类型。

- ``CONSTRAINTS``：陪伴 action → 约束名（``suppress_initiative`` /
  ``shape_cap`` / ``allow_outpour`` / ``prefer_comfort``）；
- ``HINTS``：``(phase, behavior)`` → 建议的陪伴工具 id（``*`` = 该阶段兜底）；
- ``frame["companion_hint"]`` 由 step [S9] 写进候选的 ``heart.companion_hint``，
  出口 ``intent_note`` 把它渲染成【可选的心情工具】一行；
- ``arc_feedback``：陪伴 valence 连续两拍上升、且冲突弧线还开着 → 动量往降温侧
  推一点（「她自己语气转暖」），不改 ``_RULES`` 里任何数值。

纯函数：不读文件 / 时钟 / 全局随机；``now`` 由调用方给。
"""
from __future__ import annotations

from .schema import normalize_arc

# 陪伴 action → 约束名。只列已知的八个心情工具；未知 action 不约束。
CONSTRAINTS = {
    "sea_fog": ("suppress_initiative",),
    "ebb_tide": ("suppress_initiative",),
    "shallow_reef": ("shape_cap",),
    "storm_surge": ("allow_outpour",),
    "seek_harbor": ("prefer_comfort",),
    # 其余三个（ripple / rising_tide / warm_current / spring_tide）是回暖侧，
    # 不额外压她：没有条目 = 不约束。
}
# shallow_reef 的形态上限：mono / short 之内，长形态一律降级成 short。
SHAPE_CAP = ("mono", "short")

# (phase, behavior.id) → 建议的陪伴工具。``*`` 是同一阶段的兜底。
HINTS = {
    ("spark", "*"): "storm_surge",
    ("flare", "*"): "storm_surge",
    ("flare", "anger.passive_aggressive"): "storm_surge",
    ("flare", "anger.evidence"): "storm_surge",
    ("holding", "anger.cold_treatment"): "ebb_tide",
    ("holding", "*"): "shallow_reef",
    ("ruminating", "anger.cold_treatment"): "ebb_tide",
    ("ruminating", "*"): "shallow_reef",
    ("softening", "*"): "ripple",
    ("aftertaste", "*"): "rising_tide",
}
# 开心时按行为挑一件暖色工具（计划写的是 warm_current / spring_tide）。
JOY_HINTS = {
    "joy.share": "spring_tide",
    "joy.cling": "warm_current",
    "joy.want_praise": "warm_current",
    "joy.do_for_him": "warm_current",
}
# 求安抚向的行为：陪伴处于 seek_harbor 时优先选它们。
COMFORT_BEHAVIORS = ("hurt.seek_comfort", "sad.seek_comfort")

TOOL_LABELS = {
    "storm_surge": "放一场暴雨，把火气冲出来",
    "ebb_tide": "退潮，先安静一会儿",
    "shallow_reef": "浅礁，只说一小句",
    "seek_harbor": "避风港，想被安慰",
    "ripple": "涟漪，慢慢缓过来",
    "rising_tide": "涨潮，心里回暖",
    "warm_current": "暖流，靠着你暖一下",
    "spring_tide": "春潮，想跟你分享开心",
}

# 陪伴连续回暖时，arc 动量每拍往降温侧推的量（H13 机制；不是 H11 规则表）。
WARM_MOMENTUM_STEP = 0.10


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _clamp(value, low, high):
    return max(low, min(high, value))


def action_of(signals):
    """这一拍的陪伴 action id（只读信号；没有 / 脏值返回 ""）。"""
    sig = signals if isinstance(signals, dict) else {}
    action = sig.get("companion_action")
    if not action:
        companion = sig.get("companion")
        if isinstance(companion, dict):
            action = companion.get("action")
    return str(action or "").strip()[:40]


def constraints_for(action):
    """陪伴 action → 约束名元组；未知 action 返回空元组（不约束）。"""
    return tuple(CONSTRAINTS.get(str(action or ""), ()))


def hint_for(phase, behavior_id, emotion=""):
    """主导片段 → 建议的陪伴工具 id；没有合适建议返回 ""。"""
    phase = str(phase or "")
    behavior_id = str(behavior_id or "")
    emotion = str(emotion or "")
    key = (phase, behavior_id)
    if key in HINTS:
        return HINTS[key]
    if emotion == "joy":
        return JOY_HINTS.get(behavior_id) or "warm_current"
    if emotion == "hurt":
        # 受伤时先给避风港：计划把 hurt 归到 seek_harbor。
        return "seek_harbor"
    return HINTS.get((phase, "*"), "")


def warming(history):
    """valence 序列是否连续两拍上升（至少三个样本：两段都在涨）。"""
    if not isinstance(history, (list, tuple)):
        return False
    values = []
    for item in history[-3:]:
        if isinstance(item, bool):
            return False
        try:
            value = float(item)
        except (TypeError, ValueError):
            return False
        if value != value:  # NaN
            return False
        values.append(value)
    return len(values) >= 3 and values[-1] > values[-2] > values[-3]


def prefer_comfort(behavior, pool):
    """seek_harbor：从候选池里挑一条求安抚行为替换掉当前选择（结构偏置）。

    ``pool`` 是 ``repertoire.candidates`` 的 ``(behavior, weight)`` 列表；没有
    求安抚候选、或当前已经是求安抚行为 → 原样返回，不硬造行为。
    """
    if not isinstance(behavior, dict):
        return behavior
    if str(behavior.get("id") or "") in COMFORT_BEHAVIORS:
        return behavior
    for item in pool or []:
        candidate = item[0] if isinstance(item, (tuple, list)) and item else item
        if isinstance(candidate, dict) and str(candidate.get("id") or "") in COMFORT_BEHAVIORS:
            return candidate
    return behavior


def _cap_shape(heart, frame, cap):
    """把本拍形态压到上限之内（只降级，不升级）；返回 inner 行列表。"""
    from .shape import SHAPES

    shape = frame.get("shape") if isinstance(frame.get("shape"), dict) else {}
    shape_id = str(shape.get("id") or "")
    if not shape_id or shape_id in cap:
        return []
    new_id = "short" if "short" in cap else cap[0]
    spec = SHAPES.get(new_id) or {}
    frame["shape"] = {
        "id": new_id,
        "beats": int(spec.get("beats") or 1),
        "instruction": str(spec.get("instruction") or ""),
    }
    # 候选里的形态一并降级；已经排进队列的后续拍（更长的形态才有）作废。
    for item in frame.get("specs") or []:
        if not isinstance(item, dict):
            continue
        tag = item.get("heart")
        if isinstance(tag, dict) and isinstance(tag.get("shape"), dict):
            tag["shape"] = {
                "id": new_id,
                "beats": int(spec.get("beats") or 1),
                "instruction": str(spec.get("instruction") or ""),
            }
    heart_beats = heart.get("beats") if isinstance(heart.get("beats"), list) else []
    if heart_beats:
        heart["beats"] = [beat for beat in heart_beats
                          if not (isinstance(beat, dict)
                                  and str(beat.get("shape_id") or "") == shape_id)]
    return ["陪伴：shallow_reef（浅礁）→ 形态从 %s 降到 %s，只说一小句"
            % (shape_id, new_id)]


def apply(heart, frame, signals, now):
    """[S9] 陪伴映射：写 ``frame["companion_hint"]``、施加约束、喂 arc 回暖信号。

    只改传入的 ``heart`` / ``frame``（本拍现算），返回给 inner 看的行列表。
    """
    inner = []
    if not isinstance(frame, dict):
        return inner
    heart = heart if isinstance(heart, dict) else {}
    sig = signals if isinstance(signals, dict) else {}
    action = action_of(sig)
    flags = constraints_for(action)

    dominant = frame.get("dominant") if isinstance(frame.get("dominant"), dict) else {}
    behavior = frame.get("behavior") if isinstance(frame.get("behavior"), dict) else {}
    hint = hint_for(dominant.get("phase"), behavior.get("id"),
                    dominant.get("emotion"))
    if hint:
        frame["companion_hint"] = hint
        inner.append("陪伴建议：这一拍可以考虑 %s（%s）；只是建议，用不用由她决定"
                     % (hint, TOOL_LABELS.get(hint, hint)))
        # 候选带着提示去出口：intent_note 渲染成【可选的心情工具】一行。
        for item in frame.get("specs") or []:
            if not isinstance(item, dict):
                continue
            tag = item.get("heart")
            if not isinstance(tag, dict):
                tag = {}
                item["heart"] = tag
            tag["companion_hint"] = hint

    if "suppress_initiative" in flags:
        frame["suppress_initiative"] = True
        inner.append("陪伴：他此刻是 %s（%s）→ 这一拍不主动开口"
                     % (action, TOOL_LABELS.get(action, action)))
    if "shape_cap" in flags:
        inner.extend(_cap_shape(heart, frame, SHAPE_CAP))
    if "allow_outpour" in flags:
        inner.append("陪伴：他此刻是 storm_surge（暴风）→ 允许 outpour，"
                     "不额外压她的话量")
    if "prefer_comfort" in flags:
        inner.append("陪伴：他此刻是 seek_harbor（想被安慰）→ 这一拍偏向求安抚，"
                     "多陪一句、别讲道理")

    inner.extend(arc_feedback(heart, sig, now))
    return inner


def arc_feedback(heart, signals, now):
    """陪伴连续回暖且在冲突中 → arc 动量下降（「她自己语气转暖」）。

    只动 ``momentum``（与 ``updated_at``）；张力 / 面子 / 需要被哄 / 八类回应
    规则表一概不碰。弧线本来就没开（``opened_at<=0``）时不喂。
    """
    sig = signals if isinstance(signals, dict) else {}
    history = sig.get("companion_valence_history")
    if not warming(history):
        return []
    arc = normalize_arc(heart.get("arc"))
    if arc["opened_at"] <= 0.0:
        return []
    before = arc["momentum"]
    after = round(_clamp(before - WARM_MOMENTUM_STEP, -1.0, 1.0), 4)
    if after == before:
        return []
    arc["momentum"] = after
    arc["updated_at"] = round(max(0.0, _num(now, 0.0)), 3)
    if arc["tension"] <= 0.0 and arc["momentum"] <= 0.0:
        arc["opened_at"] = 0.0
    heart["arc"] = arc
    return ["陪伴回暖：他的连续心境两拍都在转暖（%s）→ 她的语气也松一点，"
            "动量 %+.2f→%+.2f"
            % ("→".join("%.2f" % float(v) for v in list(history)[-3:]),
               before, after)]
