# -*- coding: utf-8 -*-
"""权限桥：把《为她所控》的本机开关表接进「她的心」的 info.* 动作家族。

来源与同构说明
--------------
1. 开关清单 ``FLAGS``、布尔读取 ``_read_boolean``、层级撤销规则与
   ``read_switches`` 全部按 ``browser_history_insights/panel_policy.py``
   （2026-11-11 实盘版本）**逐条同构**复制。插件之间不互相 import，这里遵循
   ``autonomy_tier.py`` 头注里写明的「各有一份相同副本」约定；一致性由
   ``engine/tests/test_permission_bridge.py`` 与实盘文件对照守护。
2. 三档自主度 ``TIERS / factor / cap_factor / wait / cap`` 按
   ``browser_history_insights/autonomy_tier.py`` 同构复制：收集频率与每日上限
   **必须**走 factor / cap_factor 缩放，不再新增第二套冷却数字。
3. 读取路径与 ``browser_history_insights/runtime_policy_path.py`` 一致：
   ``NEKO_CONTROL_RUNTIME_POLICY_ROOT``（测试隔离）优先，否则
   ``%LOCALAPPDATA%/N.E.K.O/browser_history_insights/owner_runtime_policy_v1.toml``。
   「为她所控」负责首次迁移；本桥**只读**，绝不写、绝不迁移、绝不改写任何开关。

失败方向：读不到 / 身份不符 / 解析歧义 → 一律当作「没授权」（fail closed）。
机器人条款 ``web_research_robots`` 恒为 True，但它只做限制、从不授予能力。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

POLICY_PLUGIN_ID = "browser_history_insights"
POLICY_FILENAME = "owner_runtime_policy_v1.toml"

# ── 开关清单（逐条同构自 browser_history_insights/panel_policy.py: FLAGS）──
FLAGS: dict[str, tuple[str, str]] = {
    "agent_trace": ("agent_trace", "enabled"),
    "trace_detail": ("agent_trace", "detail_enabled"),
    "trace_content": ("agent_trace", "content_enabled"),
    "autonomy": ("autonomy", "enabled"),
    "watch_changes": ("autonomy", "wake_on_change"),
    "shared_screen": ("autonomy", "screen_frames_enabled"),
    "desktop_unknown_fallback": ("desktop_capture", "allow_on_demand_when_host_unknown"),
    "prefer_local_single_image": ("desktop_capture", "prefer_local_single_image"),
    "capture_primary_only": ("desktop_capture", "capture_primary_only"),
    "stack_multiple_screens": ("desktop_capture", "stack_multiple_screens"),
    "context_camera": ("camera", "contextual_presence"),
    "process_awareness": ("autonomy", "observe_process_count"),
    "interaction": ("interaction", "enabled"),
    "deduplicate": ("interaction", "duplicate_suppression"),
    "expression_hint": ("interaction", "include_expression_hint"),
    "quiet_model": ("decision", "enabled"),
    "context_advice": ("decision", "context_advice_enabled"),
    "background_speech": ("decision", "auto_speech"),
    "recent_chat": ("decision", "use_recent_chat"),
    "activity_context": ("decision", "use_activity_context"),
    "companion_context": ("decision", "companion_compatible"),
    "history_probe": ("decision", "allow_history_probe"),
    "tab_probe": ("decision", "allow_tab_probe"),
    "process_probe": ("decision", "allow_process_probe"),
    "camera_status_probe": ("decision", "allow_camera_status"),
    "desktop_status_probe": ("decision", "allow_desktop_status"),
    "screen_change": ("screen_awareness", "enabled"),
    "screen_vision": ("screen_awareness", "allow_vision"),
    "screen_change_speech": ("screen_awareness", "allow_speech"),
    "screen_change_tabs": ("screen_awareness", "allow_tabs_probe"),
    "screen_change_history": ("screen_awareness", "allow_history_probe"),
    "screen_change_processes": ("screen_awareness", "allow_process_probe"),
    "history": ("history", "enabled"),
    "history_titles": ("history", "share_titles"),
    "processes": ("processes", "enabled"),
    "windows": ("window_inspection", "enabled"),
    "window_titles": ("window_inspection", "show_titles"),
    "window_capture": ("window_inspection", "allow_capture"),
    "window_trust": ("window_inspection", "trusted_mode"),
    "window_restore": ("window_inspection", "allow_temporary_restore"),
    "trust_history": ("feature_trust", "history"),
    "trust_tabs": ("feature_trust", "tabs"),
    "trust_desktop": ("feature_trust", "desktop"),
    "trust_processes": ("feature_trust", "processes"),
    "process_terminate": ("processes", "allow_terminate"),
    "tabs": ("tabs", "enabled"),
    "tab_close": ("tabs", "allow_close"),
    "focus_enabled": ("focus", "enabled"),
    "focus_auto_close": ("focus", "auto_close"),
    "focus_context": ("focus", "use_context_for_speech"),
    "watch_enabled": ("context_watch", "enabled"),
    "watch_ai_add": ("context_watch", "ai_add_targets"),
    "watch_sites": ("context_watch", "monitor_sites"),
    "watch_apps": ("context_watch", "monitor_apps"),
    "watch_quiet_model": ("context_watch", "quiet_model"),
    "watch_speech": ("context_watch", "model_may_speak"),
    "watch_close_tab": ("context_watch", "allow_model_tab_close"),
    "watch_diary": ("context_watch", "write_local_diary"),
    "reflection_enabled": ("agent_reflection", "enabled"),
    "reflection_memory": ("agent_reflection", "memory_enabled"),
    "reflection_questions": ("agent_reflection", "allow_questions"),
    "reflection_tab": ("agent_reflection", "allow_foreground_tab"),
    "reflection_history": ("agent_reflection", "allow_history_stats"),
    "reflection_process": ("agent_reflection", "allow_foreground_process"),
    "reflection_screen": ("agent_reflection", "allow_screen_vision"),
    "reflection_camera_status": ("agent_reflection", "allow_camera_status"),
    "reflection_recent_chat": ("agent_reflection", "use_recent_chat"),
    # 只读公开网页研究：网关 / 搜索 / 抓取是三份独立授权。
    "web_research": ("web_research", "enabled"),
    "web_research_search": ("web_research", "allow_search"),
    "web_research_fetch": ("web_research", "allow_fetch"),
    "web_research_robots": ("web_research", "respect_robots"),
    "web_research_browser": ("web_research", "allow_browser"),
    "web_research_session": ("web_research", "allow_session"),
    "web_research_login": ("web_research", "allow_login"),
    "web_research_visual_click": ("web_research", "allow_visual_click"),
    "auto_browse": ("auto_browse", "enabled"),
    "auto_browse_share": ("auto_browse", "allow_share"),
    "camera_watch": ("camera", "watch_continuously"),
    "bili_interact": ("bili_interact", "enabled"),
    "presence_sense": ("presence", "enabled"),
    "owner_prefs": ("owner_prefs", "enabled"),
    "media_watch": ("presence", "media_watch"),
}

# 默认值为 true 的三个开关（同构自源头 read_switches 的 default 参数）。
_DEFAULT_ON = ("desktop_unknown_fallback", "prefer_local_single_image", "stack_multiple_screens")


def policy_path() -> Path:
    """只读定位「为她所控」的本机策略文件；目录由源头插件负责创建/迁移。"""
    root = os.environ.get("NEKO_CONTROL_RUNTIME_POLICY_ROOT")
    if root:
        folder = Path(root).expanduser()
    elif os.name == "nt":
        folder = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "N.E.K.O" / POLICY_PLUGIN_ID
    else:
        folder = (Path(os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state"))
                  / "N.E.K.O" / POLICY_PLUGIN_ID)
    return folder / POLICY_FILENAME


def _read_boolean(text: str, section: str, key: str, default: bool = False) -> bool:
    """歧义的同意永远不算授权（重复 section / 重复键 → False）。同构自源头。"""
    inside = False
    sections = 0
    found: list[bool] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            inside = stripped == f"[{section}]"
            if inside:
                sections += 1
            continue
        if inside and not stripped.startswith("#"):
            match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(true|false)\b", stripped)
            if match and match.group(1) == key:
                found.append(match.group(2) == "true")
    if sections > 1 or len(found) > 1:
        return False
    return found[0] if found else default


def _identity_ok(text: str) -> bool:
    match = re.search(r"(?ms)^\[plugin\]\s*(.*?)(?=^\[|\Z)", text)
    section = match.group(1) if match else ""
    ident = re.search(r'^\s*id\s*=\s*"([^"]+)"', section, re.M)
    return bool(ident and ident.group(1) == POLICY_PLUGIN_ID)


def read_switches(path: Path | None = None) -> tuple[dict[str, bool], str]:
    """读全部开关 → ``(switches, error)``。读不到 / 身份不符时全部按未授权。"""
    target = path or policy_path()
    try:
        text = target.read_text(encoding="utf-8-sig")
    except OSError as exc:
        return _all_off(), "policy_unreadable:%s" % type(exc).__name__
    if not _identity_ok(text):
        return _all_off(), "policy_identity_mismatch"
    out = {flag: _read_boolean(text, section, key, default=(flag in _DEFAULT_ON))
           for flag, (section, key) in FLAGS.items()}
    out["camera"] = _read_boolean(text, "camera", "enabled")
    out["desktop_capture"] = _read_boolean(text, "desktop_capture", "enabled")
    # 父开关关掉 → 子授权一律失效（层级撤销与源头逐条同构）。
    for scope, parent in (("trust_history", "history"), ("trust_tabs", "tabs"),
                          ("trust_desktop", "desktop_capture"),
                          ("trust_processes", "processes")):
        out[scope] = bool(out[scope] and out.get(parent, False))
    out["window_restore"] = bool(out["window_restore"] and out.get("window_trust")
                                 and out.get("desktop_capture") and out.get("window_capture"))
    for scope in ("web_research_search", "web_research_fetch"):
        out[scope] = bool(out[scope] and out.get("web_research", False))
    out["web_research_browser"] = bool(out["web_research_browser"]
                                       and out.get("web_research_fetch", False))
    out["web_research_session"] = bool(out["web_research_session"]
                                       and out.get("web_research_fetch", False))
    out["web_research_login"] = bool(out["web_research_login"] and out["web_research_session"])
    out["web_research_visual_click"] = bool(out["web_research_visual_click"]
                                            and out["web_research_session"])
    out["auto_browse"] = bool(out["auto_browse"] and out["web_research_session"])
    out["auto_browse_share"] = bool(out["auto_browse_share"] and out["auto_browse"])
    out["bili_interact"] = bool(out["bili_interact"] and out["web_research_login"])
    out["media_watch"] = bool(out["media_watch"] and out["desktop_capture"])
    out["camera_watch"] = bool(out["camera_watch"] and out["camera"] and not out["context_camera"])
    out["web_research_robots"] = True  # 只做限制，不可撤销，也从不授予能力
    return out, ""


def _all_off() -> dict[str, bool]:
    out = {flag: False for flag in FLAGS}
    out["camera"] = False
    out["desktop_capture"] = False
    out["web_research_robots"] = True
    return out


# ── 三档自主度（同构自 browser_history_insights/autonomy_tier.py）──
TIERS: dict[str, dict[str, Any]] = {
    "hell": {"zh": "地狱", "factor": 1.0, "cap_factor": 1.0},
    "easy": {"zh": "简单", "factor": 0.5, "cap_factor": 2.0},
    "very_easy": {"zh": "非常简单", "factor": 0.25, "cap_factor": 4.0},
}
DEFAULT_TIER = "easy"
_ALIASES = {"地狱": "hell", "简单": "easy", "非常简单": "very_easy",
            "hard": "hell", "normal": "easy", "veryeasy": "very_easy", "very-easy": "very_easy"}


def tier_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
    return base / "N.E.K.O" / "autonomy_tier_v1.json"


def normalize_tier(value: Any) -> str:
    key = str(value or "").strip()
    key = _ALIASES.get(key, _ALIASES.get(key.lower(), key.lower()))
    return key if key in TIERS else ""


def current_tier(path: Path | None = None) -> str:
    forced = normalize_tier(os.environ.get("NEKO_AUTONOMY_TIER"))
    if forced and path is None:
        return forced
    tier = DEFAULT_TIER
    try:
        data = json.loads((path or tier_path()).read_text(encoding="utf-8-sig"))
        tier = normalize_tier(data.get("tier") if isinstance(data, dict) else "") or DEFAULT_TIER
    except (OSError, ValueError):
        pass
    return tier


def factor(tier: str | None = None) -> float:
    return float(TIERS[tier or current_tier()]["factor"])


def cap_factor(tier: str | None = None) -> float:
    return float(TIERS[tier or current_tier()]["cap_factor"])


def wait(seconds: float, *, floor: float = 0.0, tier: str | None = None) -> float:
    return max(float(floor), float(seconds) * factor(tier))


def cap(count: int, *, ceiling: int | None = None, tier: str | None = None) -> int:
    value = int(round(int(count) * cap_factor(tier)))
    return min(int(ceiling), value) if ceiling is not None else value


# ── 收集节奏的基准值与缩放（唯一的新数字，全部经 autonomy_tier 缩放）──
INFO_GAP_BASE = 300.0          # 两次收集之间的基准间隔
INFO_DAILY_CAP_BASE = 8        # 每日基准收集次数
INFO_TASK_TIMEOUT = 1800.0     # 一次收集超过这么久还没回执 → 记失败，可重试


def info_gap(tier: str | None = None) -> float:
    return wait(INFO_GAP_BASE, floor=60.0, tier=tier)


def info_daily_cap(tier: str | None = None) -> int:
    return cap(INFO_DAILY_CAP_BASE, ceiling=64, tier=tier)


def task_timeout(tier: str | None = None) -> float:
    return wait(INFO_TASK_TIMEOUT, floor=INFO_GAP_BASE, tier=tier)


# ── 动作 ↔ 交换机 ↔ 执行入口 ──────────────────────────────────────────
# 每条 info.* 动作都写明：入口、需要哪些开关同时为开、属于哪个面板类别、
# 由什么议程触发、基准强度、间隔倍数。没有列出的类别不产生动作。
INFO_TASKS: dict[str, dict[str, Any]] = {
    "info.history.analyze": {
        "category": "history", "flags": ("history", "history_probe"),
        "entry": "browser_history_insights:history_analyze_now", "args": {},
        "agenda": "memory_gap", "strength": 0.56, "gap_mult": 4.0,
        "desc": "翻一翻本机浏览记录，看看主人最近在意什么",
    },
    "info.tabs.snapshot": {
        "category": "tabs", "flags": ("tabs", "tab_probe"),
        "entry": "browser_history_insights:browser_tabs_now", "args": {},
        "agenda": "owner_active", "strength": 0.52, "gap_mult": 1.0,
        "desc": "看一眼主人现在开着哪些标签页",
    },
    "info.process.status": {
        "category": "processes", "flags": ("processes", "process_probe"),
        "entry": "browser_history_insights:process_status_now", "args": {},
        "agenda": "owner_active", "strength": 0.48, "gap_mult": 1.0,
        "desc": "看看本机正在跑哪些进程",
    },
    "info.window.list": {
        "category": "windows", "flags": ("windows",),
        "entry": "browser_history_insights:cog_observe_v1",
        "args": {"capability_id": "window.list"},
        "agenda": "curious", "strength": 0.47, "gap_mult": 2.0,
        "desc": "列一列当前窗口，感受主人在忙什么",
    },
    "info.screen.watch": {
        "category": "desktop_capture", "flags": ("desktop_capture", "screen_change"),
        "entry": "browser_history_insights:cog_observe_v1",
        "args": {"capability_id": "desktop.change"},
        "agenda": "curious", "strength": 0.45, "gap_mult": 2.0,
        "desc": "读一下桌面变化的低成本状态（不取像素）",
    },
    "info.web.search": {
        "category": "web_research", "flags": ("web_research", "web_research_search"),
        "entry": "browser_history_insights:web_research_search_v1",
        "args": {"query": "", "limit": 6},
        "agenda": "curious", "strength": 0.58, "gap_mult": 2.0, "need_query": True,
        "desc": "上网查一个最近挂心的话题",
    },
    "info.web.notes": {
        "category": "auto_browse", "flags": ("auto_browse",),
        "entry": "browser_history_insights:auto_browse_notes_v1",
        "args": {"limit": 50},
        "agenda": "daily", "strength": 0.44, "gap_mult": 6.0,
        "desc": "翻一翻自己自动浏览时记下的笔记",
    },
    "info.web.session": {
        "category": "web_research", "flags": ("web_research_session",),
        "entry": "browser_history_insights:browse_session_status_v1", "args": {},
        "agenda": "daily", "strength": 0.42, "gap_mult": 6.0,
        "desc": "看看自己那个独立浏览器窗口的进度",
    },
    "info.bili.status": {
        "category": "bili", "flags": ("bili_interact",),
        "entry": "browser_history_insights:bili_interact_status_v1", "args": {},
        "agenda": "daily", "strength": 0.43, "gap_mult": 6.0,
        "desc": "看看自己 B 站账号的互动状态",
    },
    "info.owner.prefs": {
        "category": "owner_prefs", "flags": ("owner_prefs",),
        "entry": "browser_history_insights:owner_prefs_ranking_v1",
        "args": {"days": 7},
        "agenda": "daily", "strength": 0.54, "gap_mult": 6.0,
        "desc": "更新一下主人的应用 / 网站偏好排行",
    },
    "info.presence.status": {
        "category": "presence", "flags": ("presence_sense",),
        "entry": "browser_history_insights:presence_status_v1", "args": {},
        "agenda": "owner_active", "strength": 0.46, "gap_mult": 1.0,
        "desc": "确认一下主人此刻在不在",
    },
    "info.media.status": {
        "category": "media_watch", "flags": ("media_watch",),
        "entry": "browser_history_insights:media_watch_status_v1", "args": {},
        "agenda": "owner_active", "strength": 0.45, "gap_mult": 1.0,
        "desc": "看看主人是不是在看视频 / 打游戏",
    },
    "info.screen.shared": {
        "category": "shared_screen", "flags": ("shared_screen", "watch_enabled"),
        "entry": "browser_history_insights:watch_status_now", "args": {},
        "agenda": "daily", "strength": 0.41, "gap_mult": 6.0,
        "desc": "看看共享屏幕观察的开关和状态",
    },
}

# 面板里存在、但「为她所控」没有对应开关 / 没有只读入口的类别：永不自动访问。
INFO_UNSUPPORTED = {
    "clipboard": "面板没有剪贴板开关，browser_history_insights 也没有剪贴板只读入口",
    "process.terminate": "终止进程属于破坏性动作，不属于只读收集",
    "tab.close": "关闭标签属于主人可见的写操作，不属于只读收集",
    "bili.interact_write": "评论 / 弹幕 / 点赞是对外写操作，红线永远先问",
    "auto_browse_share": "对外分享是对外发送，红线永远先问",
}

INFO_ORDER = tuple(INFO_TASKS)

# 面板开关 → her_heart 动作类别（覆盖表用；每个开关都出现一次）。
def switch_to_actions() -> dict[str, list[str]]:
    table: dict[str, list[str]] = {flag: [] for flag in FLAGS}
    table["camera"] = []
    table["desktop_capture"] = []
    for action, task in INFO_TASKS.items():
        for flag in task["flags"]:
            table.setdefault(flag, []).append(action)
    return table


def task_for(action: str) -> dict[str, Any] | None:
    return INFO_TASKS.get(str(action or ""))


def denied_flags(action: str, switches: dict[str, Any]) -> list[str]:
    task = task_for(action)
    if not task:
        return ["unknown_info_action"]
    return [flag for flag in task["flags"] if not bool((switches or {}).get(flag))]


def grant(action: str, switches: dict[str, Any]) -> dict[str, Any]:
    """一条 info.* 动作当前的授权结论：``{allowed, flags, denied}``。"""
    task = task_for(action)
    if not task:
        return {"allowed": False, "flags": [], "denied": ["unknown_info_action"]}
    denied = denied_flags(action, switches)
    return {"allowed": not denied, "flags": list(task["flags"]), "denied": denied}


def snapshot(path: Path | None = None) -> dict[str, Any]:
    """一次读取全部开关，并附上三档自主度。永远不抛异常。"""
    switches, error = read_switches(path)
    tier = current_tier()
    return {
        "ok": not error,
        "error": error,
        "path": str(path or policy_path()),
        "switches": switches,
        "tier": tier,
        "tier_zh": TIERS[tier]["zh"],
        "factor": factor(tier),
        "cap_factor": cap_factor(tier),
        "gap_seconds": round(info_gap(tier), 3),
        # 0 = 不设上限：每日次数已不作否决（A2），这里不再给出会误导面板的假数字。
        "daily_cap": 0,
    }


# ── 收集任务状态机（纯函数；state 由调用方持久化）──────────────────────
INFO_LOG_MAX = 12


def day_key(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now))


def normalize_info(raw: Any) -> dict[str, Any]:
    """把持久化的 ``state.info`` 规范成稳定形状（脏值一律丢弃，不抛异常）。"""
    src = raw if isinstance(raw, dict) else {}
    try:
        day = str(src.get("day") or "")
    except Exception:
        day = ""
    day = day[:10]
    try:
        count = max(int(src.get("count") or 0), 0)
    except (TypeError, ValueError):
        count = 0
    try:
        last_at = float(src.get("last_at") or 0.0)
    except (TypeError, ValueError):
        last_at = 0.0
    tasks: dict[str, dict[str, Any]] = {}
    raw_tasks = src.get("tasks")
    if isinstance(raw_tasks, dict):
        for action in raw_tasks:
            item = raw_tasks[action]
            if action not in INFO_TASKS or not isinstance(item, dict):
                continue
            state = str(item.get("state") or "")
            if state not in ("initiated", "done", "failed", "denied"):
                continue
            entry = {"state": state}
            try:
                entry["at"] = float(item.get("at") or 0.0)
            except (TypeError, ValueError):
                entry["at"] = 0.0
            flag = str(item.get("flag") or "")[:160]
            if flag:
                entry["flag"] = flag
            detail = str(item.get("detail") or "")[:120]
            if detail:
                entry["detail"] = detail
            entry["day"] = str(item.get("day") or "")[:10]
            tasks[str(action)] = entry
    log = []
    raw_log = src.get("log")
    if isinstance(raw_log, list):
        for item in raw_log[-INFO_LOG_MAX:]:
            if not isinstance(item, dict):
                continue
            action = str(item.get("action") or "")
            if action not in INFO_TASKS:
                continue
            log.append({
                "action": action,
                "ok": bool(item.get("ok")),
                "detail": str(item.get("detail") or "")[:120],
                "ts": float(item.get("ts") or 0.0),
            })
    return {"day": day, "count": count, "last_at": last_at, "tasks": tasks, "log": log}


def _trigger_ok(agenda: str, percepts: dict[str, Any]) -> bool:
    memory = percepts.get("memory") if isinstance(percepts.get("memory"), dict) else {}
    facts = memory.get("facts") if isinstance(memory.get("facts"), list) else []
    tendencies = percepts.get("tendencies") if isinstance(percepts.get("tendencies"), dict) else {}
    if agenda == "memory_gap":
        return not facts
    if agenda == "owner_active":
        return bool(percepts.get("user_active"))
    if agenda == "curious":
        # A1：不再用「好奇倾向 >= 0.55」这把锁。间隔由 plan() 的全局 gap
        # 与每条任务的 gap_mult 把关，到点就能巡视，不依赖当下的情绪分。
        _ = tendencies
        return True
    return agenda == "daily"


def _query_from(percepts: dict[str, Any]) -> str:
    events = percepts.get("events") if isinstance(percepts.get("events"), list) else []
    for event in reversed(events):
        if isinstance(event, dict):
            text = str(event.get("text") or "").strip()
            if text:
                return text[:120]
    memory = percepts.get("memory") if isinstance(percepts.get("memory"), dict) else {}
    for fact in (memory.get("facts") or []):
        if isinstance(fact, dict) and str(fact.get("text") or "").strip():
            return str(fact["text"]).strip()[:120]
    return ""


def plan(state_info: Any, percepts: dict[str, Any], *, now: float | None = None,
         tier: str | None = None, switches: dict[str, Any] | None = None
         ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """挑这一拍的 info.* 收集任务。

    返回 ``(spec | None, info_state)``。spec 形如::

        {"action": "info.history.analyze", "denied": False,
         "flags": [...], "entry": ..., "args": {...},
         "source": "agenda:memory_gap", "strength": 0.56, "reason": ...,
         "permission_flag": "history,history_probe"}

    规则（全部确定性）：
    - 每天重置计数（只作记录，不再按每日次数上限否决）；
    - 离上次尝试不到 ``gap`` → 这一拍不收集；防刷屏只靠 ``gap`` + 每任务 ``gap_mult``；
    - 按 INFO_ORDER 优先级，取第一条议程成立的任务；
    - 未授权：同一任务同一天只记一条「当前档未授权，我先只记着」，不重试；
    - 已授权：发起（state=initiated）；超过 timeout 仍是 initiated → 记失败，可重试；
    - 每拍最多一条（``MAX`` 由调用方的动作上限保证）。
    """
    moment = float(now if now is not None else time.time())
    info = normalize_info(state_info)
    tier_name = normalize_tier(tier) or current_tier()
    switches = switches if isinstance(switches, dict) else {}
    today = day_key(moment)
    if info["day"] != today:
        info["day"] = today
        info["count"] = 0
        # 每天的「未授权」一次记录跟着新的一天重新计算。
        info["tasks"] = {a: t for a, t in info["tasks"].items() if t["state"] != "denied"}
    # A2：删掉「每日 N 次」硬返回。count 仍然记着（审计用），但不再否决巡视；
    # 防刷屏只靠下面的全局 gap 与每任务 gap_mult。
    gap = info_gap(tier_name)
    if info["last_at"] > 0 and moment - info["last_at"] < gap:
        return None, info

    timeout = task_timeout(tier_name)
    for action in INFO_ORDER:
        task = INFO_TASKS[action]
        if not _trigger_ok(task["agenda"], percepts):
            continue
        record = info["tasks"].get(action)
        if isinstance(record, dict):
            state = record.get("state")
            if state == "initiated" and moment - float(record.get("at") or 0.0) < timeout:
                continue  # 在飞 / 进程刚崩：等超时再判失败
            if state == "initiated":
                record = dict(record, state="failed", detail="超时没有回执")
                info["tasks"][action] = record
            gate_gap = gap * float(task.get("gap_mult") or 1.0)
            if (state in ("done", "failed") and float(record.get("at") or 0.0) > 0
                    and moment - float(record["at"]) < gate_gap):
                continue  # 同类任务自己的间隔倍数：让位给下一条议程
        args = dict(task.get("args") or {})
        if task.get("need_query"):
            query = _query_from(percepts)
            if not query:
                continue
            args["query"] = query
        allowed = grant(action, switches)
        if not allowed["allowed"]:
            flag_text = ",".join(allowed["denied"])
            if (isinstance(record, dict) and record.get("state") == "denied"
                    and record.get("flag") == flag_text and record.get("day") == today):
                continue  # 今天已经记过一次：不重复、不重试
            info["count"] += 1
            info["last_at"] = moment
            info["tasks"][action] = {"state": "denied", "at": moment,
                                     "flag": flag_text, "day": today}
            return {
                "action": action,
                "denied": True,
                "flags": list(task["flags"]),
                "entry": task["entry"],
                "args": args,
                "source": "permission:denied",
                "strength": 0.30,
                "reason": "当前档未授权（%s），我先只记着" % flag_text,
                "permission_flag": flag_text,
                "category": task["category"],
            }, info
        info["count"] += 1
        info["last_at"] = moment
        info["tasks"][action] = {"state": "initiated", "at": moment,
                                 "flag": ",".join(task["flags"]), "day": today}
        last = info["log"][-1] if info["log"] else None
        reason = "自己想去%s（%s）" % (task["desc"], task["agenda"])
        if isinstance(last, dict) and last.get("detail"):
            reason += "；上次：%s" % str(last["detail"])[:40]
        return {
            "action": action,
            "denied": False,
            "flags": list(task["flags"]),
            "entry": task["entry"],
            "args": args,
            "source": "agenda:%s" % task["agenda"],
            "strength": float(task["strength"]),
            "reason": reason,
            "permission_flag": ",".join(task["flags"]),
            "category": task["category"],
        }, info


def settle(info_state: Any, action: str, *, ok: bool, detail: str = "",
           now: float | None = None) -> dict[str, Any]:
    """执行回执 → 任务状态机（initiated → done/failed）并追加一条结果记忆。"""
    moment = float(now if now is not None else time.time())
    info = normalize_info(info_state)
    if action not in INFO_TASKS:
        return info
    task = info["tasks"].get(action) if isinstance(info["tasks"].get(action), dict) else {}
    info["tasks"][action] = {
        "state": "done" if ok else "failed",
        "at": moment,
        "flag": str(task.get("flag") or ",".join(INFO_TASKS[action]["flags"])),
        "detail": str(detail or "")[:120],
        "day": day_key(moment),
    }
    info["log"] = (info["log"] + [{
        "action": action, "ok": bool(ok),
        "detail": str(detail or "")[:120], "ts": moment,
    }])[-INFO_LOG_MAX:]
    return info
