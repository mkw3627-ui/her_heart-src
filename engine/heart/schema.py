# -*- coding: utf-8 -*-
"""心流层 schema：常量、脏值规范化、带种子随机源、空心帧。

纯函数：不读文件、不联网、不读时钟、不用全局随机（随机统一走 ``rng_for``）。
字段定义见 PLAN_心流_实施_v1.md 2.2 / 2.4 节；本文件只负责「形状」，不产生任何行为。
"""
from __future__ import annotations

import copy
import hashlib
import random

SCHEMA_STATE = "her_heart.heart.v1"
SCHEMA_FRAME = "her_heart.heart_frame.v1"

EMOTIONS = ("joy", "anger", "hurt", "sadness", "longing", "jealousy", "worry")
PHASES = ("spark", "flare", "holding", "ruminating", "softening", "aftertaste")

MAX_EPISODES = 6
MAX_BEATS = 4
MAX_THOUGHT_REQUESTS = 4
MAX_CARE_HELD = 8
MAX_EVIDENCE = 6

# 情绪片段的作用对象 / 类别（脏值归到最保守的一档，绝不丢片段）。
TARGETS = ("owner", "self", "other", "world")
KINDS = ("emotional", "other")

# 半衰期下限：一段情绪再短也有自己的来由，不允许一出生就蒸发。
MIN_HALF_LIFE_S = 60.0


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _clamp(value, low, high):
    return max(low, min(high, value))


def _text(value, limit):
    return str(value or "").strip()[:limit]


def rng_for(*parts) -> random.Random:
    """带种子的随机源：parts 用 '|' 连接后取 sha256 前 16 位十六进制当种子。同 parts 必同序列。"""
    joined = "|".join(str(p) for p in parts)
    digest = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]
    return random.Random(int(digest, 16))


def normalize_episode(raw):
    """一段情绪的规范化；脏值（缺 emotion / phase 不在枚举里）返回 None。"""
    if not isinstance(raw, dict):
        return None
    emotion = str(raw.get("emotion") or "").strip().lower()
    if emotion not in EMOTIONS:
        return None
    phase = str(raw.get("phase") or "").strip().lower()
    if phase not in PHASES:
        return None

    target = str(raw.get("target") or "").strip().lower()
    if target not in TARGETS:
        target = "owner"
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in KINDS:
        kind = "other"

    evidence = []
    raw_evidence = raw.get("evidence")
    if isinstance(raw_evidence, (list, tuple)):
        for item in raw_evidence:
            text = _text(item, 120)
            if text:
                evidence.append(text)
            if len(evidence) >= MAX_EVIDENCE:
                break

    half_life = _num(raw.get("half_life_s"), 0.0)
    # 0 表示「还没定」（由 H04 按情绪/性格给），一旦给了正值就必须 ≥ 下限。
    half_life = max(MIN_HALF_LIFE_S, half_life) if half_life > 0 else 0.0

    return {
        "id": _text(raw.get("id"), 40),
        "emotion": emotion,
        "cause": _text(raw.get("cause"), 80),
        "target": target,
        "kind": kind,
        "evidence": evidence,
        "intensity": round(_clamp(_num(raw.get("intensity"), 0.0), 0.0, 1.0), 4),
        "peak": round(_clamp(_num(raw.get("peak"), 0.0), 0.0, 1.0), 4),
        "phase": phase,
        "born_at": max(0.0, _num(raw.get("born_at"), 0.0)),
        "last_fed_at": max(0.0, _num(raw.get("last_fed_at"), 0.0)),
        "phase_since": max(0.0, _num(raw.get("phase_since"), 0.0)),
        "half_life_s": half_life,
        "residue": round(_clamp(_num(raw.get("residue"), 0.0), 0.0, 1.0), 4),
        "synthetic": bool(raw.get("synthetic")),
    }


def normalize_arc(raw):
    """冲突弧线：tension / momentum / pride / need / last_reply_kind / 两个时间戳。脏值归零。"""
    data = raw if isinstance(raw, dict) else {}
    return {
        "tension": round(_clamp(_num(data.get("tension"), 0.0), 0.0, 1.0), 4),
        "momentum": round(_clamp(_num(data.get("momentum"), 0.0), -1.0, 1.0), 4),
        "pride": round(_clamp(_num(data.get("pride"), 0.0), 0.0, 1.0), 4),
        "need": round(_clamp(_num(data.get("need"), 0.0), 0.0, 1.0), 4),
        "last_reply_kind": _text(data.get("last_reply_kind"), 32),
        "updated_at": max(0.0, _num(data.get("updated_at"), 0.0)),
        "opened_at": max(0.0, _num(data.get("opened_at"), 0.0)),
    }


def _normalize_list(raw, limit):
    """只保留 dict 条目，按上限截断（beat / thought_request / care 的细节留给后续片）。"""
    out = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, dict):
                out.append(copy.deepcopy(item))
            if len(out) >= limit:
                break
    return out


def _normalize_ledger(raw):
    ledger = {}
    if isinstance(raw, dict):
        for key in raw:
            stats = raw[key]
            if not isinstance(stats, dict):
                continue
            ok = max(int(_num(stats.get("ok"), 0)), 0)
            bad = max(int(_num(stats.get("bad"), 0)), 0)
            last_at = max(0.0, _num(stats.get("last_at"), 0.0))
            ledger[str(key)] = {"ok": ok, "bad": bad, "last_at": last_at}
    return ledger


def normalize_heart(raw):
    """``state["heart"]`` 的全量规范化（默认值见 PLAN 2.2）。不改入参。"""
    data = copy.deepcopy(raw) if isinstance(raw, dict) else {}

    episodes = []
    raw_episodes = data.get("episodes")
    if isinstance(raw_episodes, (list, tuple)):
        for item in raw_episodes:
            episode = normalize_episode(item)
            if episode is not None:
                episodes.append(episode)
    # 强度降序（稳定排序：同强度保持原顺序），超上限挤掉最弱的。
    episodes.sort(key=lambda ep: -ep["intensity"])
    episodes = episodes[:MAX_EPISODES]

    last_behavior = data.get("last_behavior")
    if not isinstance(last_behavior, dict):
        last_behavior = {}

    return {
        "schema": SCHEMA_STATE,
        "v": 1,
        "episodes": episodes,
        "arc": normalize_arc(data.get("arc")),
        "beats": _normalize_list(data.get("beats"), MAX_BEATS),
        "thought_requests": _normalize_list(
            data.get("thought_requests"), MAX_THOUGHT_REQUESTS),
        "behavior_ledger": _normalize_ledger(data.get("behavior_ledger")),
        "last_behavior": copy.deepcopy(last_behavior),
        "care_held": _normalize_list(data.get("care_held"), MAX_CARE_HELD),
        # H17：这一条记的是「哪一段冷战已经破过一次防」（值 = arc.opened_at）。
        # 结构标记，不是冷却：新冲突抬头 opened_at 会变，自然又允许破一次。
        "care_break_at": max(0.0, _num(data.get("care_break_at"), 0.0)),
        "last_step_at": max(0.0, _num(data.get("last_step_at"), 0.0)),
    }


def empty_frame():
    """一拍的「心帧」默认值（PLAN 2.4 全部键）。每拍现算，不入 state。"""
    return {
        "schema": SCHEMA_FRAME,
        "dominant": None,
        "blend": [],
        "traits": {},
        "tier": "real",
        "behavior": None,
        "shape": None,
        "suppress_initiative": False,
        "companion_hint": "",
        "evidence": [],
        "residue_requests": [],
        "specs": [],
        "thought_requests": [],
        "inner": [],
    }
