# -*- coding: utf-8 -*-
"""心境 → 四倾向（talkative / curious / patience / daring）。

搬自「为她所想」soul_state.py，纯函数、无 I/O、确定性：
同一组 (valence, arousal, label, action, baseline) 必得同一结果。

四倾向只用来**轻微调制行为频率**（见 choice._score 的倾向项），
不决定她说什么、也不写她的台词。
"""

from __future__ import annotations

from typing import Any

LABEL_HINTS: dict[str, tuple[float, float]] = {
    # 标签 → (valence, arousal)，仅在数值缺失时兜底
    "happy": (0.6, 0.6), "joy": (0.7, 0.7), "excited": (0.6, 0.9),
    "calm": (0.3, 0.2), "content": (0.4, 0.3), "curious": (0.3, 0.6),
    "sad": (-0.6, 0.25), "lonely": (-0.4, 0.3), "tired": (-0.2, 0.1),
    "angry": (-0.6, 0.85), "anxious": (-0.4, 0.75), "bored": (-0.2, 0.15),
    "neutral": (0.0, 0.4), "shy": (0.1, 0.5),
}
SILENT_ACTIONS = {"ebb_tide", "sea_fog"}


def _clamp(value: Any, low: float, high: float, fallback: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if number != number:  # NaN
        return fallback
    return max(low, min(high, number))


def tendencies(*, valence: Any = None, arousal: Any = None, label: str = "",
               action: str = "", baseline: Any = None) -> dict[str, Any]:
    """把心境坐标换算成四个 0..1 的倾向值 + 提醒频率倍率。"""
    hint = LABEL_HINTS.get(str(label or "").strip().lower())
    has_numbers = valence is not None and arousal is not None
    v = _clamp(valence, -1.0, 1.0, hint[0] if hint else 0.0)
    a = _clamp(arousal, 0.0, 1.0, hint[1] if hint else 0.4)
    base = _clamp(baseline, 0.0, 1.0, 0.4)
    lift = a - base                      # 高于自己的基线 → 更活跃
    talkative = _clamp(0.5 + 0.30 * v + 0.35 * lift, 0, 1, 0.5)
    curious = _clamp(0.45 + 0.15 * v + 0.40 * a, 0, 1, 0.5)
    patience = _clamp(0.6 + 0.25 * v - 0.35 * max(0.0, a - 0.6), 0, 1, 0.5)
    daring = _clamp(0.4 + 0.30 * v + 0.25 * lift, 0, 1, 0.4)
    silent = str(action or "") in SILENT_ACTIONS
    if silent:
        talkative = min(talkative, 0.1)
        daring = min(daring, 0.2)
    # 提醒频率倍率：>1 更勤，<1 更慢。
    reminder = 0.6 + 0.9 * (0.5 * talkative + 0.5 * curious)
    if silent:
        reminder = 0.3
    return {
        "simulated": True,
        "source": "numbers" if has_numbers else ("label" if hint else "default"),
        "valence": round(v, 2), "arousal": round(a, 2), "baseline": round(base, 2),
        "label": str(label or "")[:24], "action": str(action or "")[:32],
        "talkative": round(talkative, 2), "curious": round(curious, 2),
        "patience": round(patience, 2), "daring": round(daring, 2),
        "reminder_multiplier": round(max(0.3, min(1.5, reminder)), 2),
        "silent_mood": silent,
        "plain": describe(talkative, curious, patience, daring, silent),
    }


def describe(talkative: float, curious: float, patience: float, daring: float,
             silent: bool = False) -> str:
    """四倾向 → 一句中文描述（给人看，不进入台词）。"""
    if silent:
        return "她现在想安静待着，不太想主动说话。"
    bits = []
    bits.append("话比较多" if talkative >= 0.62 else ("话比较少" if talkative <= 0.38 else "话不多不少"))
    if curious >= 0.62:
        bits.append("对新东西很好奇")
    if patience <= 0.4:
        bits.append("有点没耐心")
    if daring >= 0.6:
        bits.append("愿意试试新办法")
    elif daring <= 0.3:
        bits.append("做事比较保守")
    return "、".join(bits) + "。"


def mood_choice_for_interval(base_seconds: float, tend: dict[str, Any]) -> tuple[float, str]:
    """按倾向缩放一个基础间隔，返回 (秒数, 中文原因)。"""
    mult = float(tend.get("reminder_multiplier") or 1.0)
    seconds = max(60.0, float(base_seconds) / max(0.3, mult))
    if tend.get("silent_mood"):
        reason = "心情想安静，提醒放慢"
    elif mult >= 1.15:
        reason = "心情活跃，提醒更勤"
    elif mult <= 0.85:
        reason = "心情低落或疲惫，提醒放慢"
    else:
        reason = "心情平稳，按正常节奏"
    return seconds, reason
