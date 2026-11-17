# -*- coding: utf-8 -*-
"""性格参数 + 强度档（PLAN 5 H03）。

六个参数都由 ``plugin.toml`` 的 ``[heart]`` 段给出（0~1），缺省 0.5；强度档
``gentle`` / ``real`` / ``harsh`` 缺省 ``real``。同一套心流机制放在不同角色身上
会长得不一样，靠的就是这几个数（设计文档第 6 节）。

纯函数：不读文件、不读时钟；配置由宿主经 ``perceptions["heart_config"]`` 送进来。
"""
from __future__ import annotations

TRAITS = ("clingy", "grudge", "pride", "volatility", "security", "expressive")
DEFAULT_TRAITS = {name: 0.5 for name in TRAITS}

TIERS = ("gentle", "real", "harsh")
DEFAULT_TIER = "real"

# 冷战上限（H12）：负面片段持续超过这么多小时就强制软化。默认值由计划写死；
# 允许在 plugin.toml 的 [heart] 段覆盖，改配置要 reload 才生效。
DEFAULT_MAX_COLD_HOURS = 12.0
_MAX_COLD_HOURS_CEILING = 24.0 * 30.0

# 强度档能开的功能。温和档全否（PLAN 5 H03）；真实 / 虐心目前全开，两者在
# 冲突弧线里的差别（升级速度、是否摆证据）由 H11/H12 的规则表决定，不在这里调。
FEATURES = ("probe_test", "evidence", "outpour", "quote")
_TIER_GATES = {
    "gentle": frozenset(),
    "real": frozenset(FEATURES),
    "harsh": frozenset(FEATURES),
}


def _num(value, default=0.5):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if number != number:  # NaN
        return float(default)
    return number


def _clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def normalize_traits(cfg) -> dict:
    """``[heart]`` 配置段 → 六个 0~1 的参数（缺省 / 脏值都按 0.5）。"""
    data = cfg if isinstance(cfg, dict) else {}
    return {
        name: round(_clamp(_num(data.get(name), DEFAULT_TRAITS[name])), 4)
        for name in TRAITS
    }


def tier_of(cfg) -> str:
    """``[heart].tier`` → ``gentle|real|harsh``；缺省 / 乱写一律 ``real``。"""
    data = cfg if isinstance(cfg, dict) else {}
    tier = str(data.get("tier") or "").strip().lower()
    return tier if tier in TIERS else DEFAULT_TIER


def allows(tier, feature) -> bool:
    """这一档是否允许某类表达（试探 / 摆证据 / 长段 / 引原话）。未知一律否。"""
    name = str(tier or "").strip().lower() or DEFAULT_TIER
    gate = _TIER_GATES.get(name, _TIER_GATES[DEFAULT_TIER])
    return str(feature or "").strip() in gate


def max_cold_hours(cfg) -> float:
    """``[heart].max_cold_hours`` → 冷战上限（小时，0 = 不启用）；缺省 / 脏值 12。"""
    data = cfg if isinstance(cfg, dict) else {}
    value = _num(data.get("max_cold_hours"), DEFAULT_MAX_COLD_HOURS)
    if value != value:  # NaN
        return DEFAULT_MAX_COLD_HOURS
    return round(max(0.0, min(value, _MAX_COLD_HOURS_CEILING)), 3)
