# -*- coding: utf-8 -*-
"""追问阶梯门（follow-up ladder）—— 追问不是固定退避，而是按情境分档的阶梯。

2026-11-13 用户要求：
- 间隔阶梯 10 → 20 → 30 → 40 分钟，之后 40 分钟循环；
- 每个间隔点先判断「屏幕在干什么」，按 A~E 五类分支决定：不打扰 / 继续问 / 问一句 /
  挂起等回来 / 掉好感度；
- 追问次数越多，情绪越升级：不耐烦 → 生气 → 委屈 → 不理你；
- 只有命中「生气点」才可能松口。

纯函数、无 I/O；屏幕判断由调用方（宿主侧）注入结果。
"""
from __future__ import annotations

from typing import Any

# 阶梯间隔（分钟）：第一次 10 分钟，第二次 20，第三次 30，之后 40 循环。
LADDER_MINUTES = (10.0, 20.0, 30.0, 40.0)

# 情绪升级阈值（按同一问题的追问次数）。
STAGE_PATIENCE = "patience"      # 0~1 次：还不耐烦但还能等
STAGE_IMPATIENT = "impatient"    # 2 次：不耐烦
STAGE_ANGRY = "angry"            # 3 次：生气
STAGE_WRONGED = "wronged"        # 4 次：委屈
STAGE_SILENT = "silent"          # 5 次以上：不理你
STAGE_ORDER = (STAGE_PATIENCE, STAGE_IMPATIENT, STAGE_ANGRY, STAGE_WRONGED, STAGE_SILENT)

# 屏幕情境分类（由辅助 API 判定后传入）。
SCENE_IMPORTANT_WORK = "important_work"   # A 重要工作 → 不打扰，间隔拉长
SCENE_AMUSEMENT = "amusement"             # B 娱乐视频 → 继续追问，带活动描述
SCENE_WORK_VIDEO = "work_video"           # C 工作相关视频 → 不出声
SCENE_ON_PHONE = "on_phone"               # D 在电脑前看手机 → 再问一次
SCENE_IDLE = "idle"                       # E 屏幕不动 → 查在场
SCENE_UNKNOWN = "unknown"                 # 判断不出来 → fail-safe 当作重要工作

# 好感度（affection）掉落节奏（秒）：按分支不同。
AFFECTION_DROP_AMUSEMENT = 180.0     # B 娱乐视频 3 次以上未回复：每 3 分钟
AFFECTION_DROP_PHONE = 600.0         # D 看手机：每 10 分钟
AFFECTION_DROP_ABSENT_DAY = 24 * 3600.0   # E 挂起超 1 天
AFFECTION_DROP_WORK_DAY = 24 * 3600.0     # C 工作视频 1 天没理

AFFECTION_START = 0.75
AFFECTION_MIN_COLD = 0.30   # 低于此值 → 冷淡
AFFECTION_SILENT = 0.10     # 低于此值 → 不理你


def ladder_interval_minutes(follow_up_count: int) -> float:
    """第 n 次追问该等多少分钟（0 起算；超过阶梯长度后用最后一档循环）。"""
    n = max(0, int(follow_up_count or 0))
    if n < len(LADDER_MINUTES):
        return LADDER_MINUTES[n]
    return LADDER_MINUTES[-1]


def stage_for(follow_up_count: int) -> str:
    """按追问次数给出情绪阶段。

    H11 起情绪阶段改由冲突弧线（``engine/heart/arc.py``）给出，``choice`` 不再
    用本函数定阶段；这里只保留给 ``normalizes_ladder`` 兜底旧持久化状态。
    **H18 退役。** 仍有一个兜底调用方（``choice.py`` 在 ``arc_mod`` 不可用时），
    确认该路径也可删后再移除；本轮只标注，不删除。
    """
    n = max(0, int(follow_up_count or 0))
    if n <= 1:
        return STAGE_PATIENCE
    if n == 2:
        return STAGE_IMPATIENT
    if n == 3:
        return STAGE_ANGRY
    if n == 4:
        return STAGE_WRONGED
    return STAGE_SILENT


def scene_branch(scene: str) -> dict[str, Any]:
    """屏幕情境 → 该做什么（纯决策，不做 I/O）。

    返回：{action, extend_ladder, drop_affection_every, speak}
      action: "skip"(不打扰) | "ask"(继续问) | "ask_once"(再问一次) | "defer"(挂起) | "quiet"
    """
    kind = str(scene or SCENE_UNKNOWN)
    if kind == SCENE_IMPORTANT_WORK:
        return {"action": "skip", "extend_ladder": True,
                "drop_affection_every": 0.0, "speak": False}
    if kind == SCENE_AMUSEMENT:
        # 娱乐视频：继续追问；同一问题 3 次以上没回复 → 每 3 分钟掉好感。
        return {"action": "ask", "extend_ladder": False,
                "drop_affection_every": AFFECTION_DROP_AMUSEMENT, "speak": True}
    if kind == SCENE_WORK_VIDEO:
        # 工作相关视频：不出声；但 1 天没理她 → 持续掉好感。
        return {"action": "quiet", "extend_ladder": False,
                "drop_affection_every": AFFECTION_DROP_WORK_DAY, "speak": False}
    if kind == SCENE_ON_PHONE:
        # 在电脑前看手机：再问一次；没回复 → 每 10 分钟掉好感。
        return {"action": "ask_once", "extend_ladder": False,
                "drop_affection_every": AFFECTION_DROP_PHONE, "speak": True}
    if kind == SCENE_IDLE:
        # 屏幕不动：取决于人在不在（调用方再查 presence）。默认按「不在」挂起。
        return {"action": "defer", "extend_ladder": False,
                "drop_affection_every": AFFECTION_DROP_ABSENT_DAY, "speak": False}
    # 判断不出来：fail-safe 当作重要工作，不打扰（绝不误伤追问）。
    return {"action": "skip", "extend_ladder": True,
            "drop_affection_every": 0.0, "speak": False}


def affection_level(affection: float) -> str:
    """好感度 → 状态档位。"""
    v = max(0.0, min(1.0, float(affection or 0.0)))
    if v <= AFFECTION_SILENT:
        return "silent"
    if v <= AFFECTION_MIN_COLD:
        return "cold"
    return "normal"


def should_stay_silent(stage: str, affection: float) -> bool:
    """是否进入「你发什么她都不回」的状态。

    **H18 退役**：H11 起由 ``engine/heart/arc.py::should_stay_silent``（张力 +
    片段阶段 + 沉默行为三条件）接管；本函数在生产代码里已无调用方，仅保留兼容，
    不删除。
    """
    return stage == STAGE_SILENT or affection_level(affection) == "silent"


def normalizes_ladder(raw: Any) -> dict[str, Any]:
    """洗一个追问状态机的持久化字段。

    **H18 退役**：生产代码里已无调用方（``choice`` 的 ``pending_asks`` 自己洗字段），
    仅保留兼容与旧测试引用，不删除。
    """
    src = raw if isinstance(raw, dict) else {}
    try:
        count = max(0, int(src.get("follow_up_count") or 0))
    except (TypeError, ValueError):
        count = 0
    try:
        stage = str(src.get("stage") or stage_for(count))
    except Exception:
        stage = stage_for(count)
    if stage not in STAGE_ORDER:
        stage = stage_for(count)
    topic = str(src.get("topic") or "").strip()[:60]
    return {
        "follow_up_count": count,
        "stage": stage,
        "topic": topic,
        "next_at": float(src.get("next_at") or 0.0),
        "asked_at": float(src.get("asked_at") or 0.0),
    }
