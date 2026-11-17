# -*- coding: utf-8 -*-
"""离线三剧本跑器（H01 建）。后续片在 LAYER_CHECKS 里追加断言，不另起跑器。

用法::

    python engine/tests/scenarios/heart_scenarios.py <name|all> [--assert]

不带 ``--assert`` 打印每拍摘要（中文，给人看）；带 ``--assert`` 跑全部已登记的
LAYER_CHECKS，任一失败退出码 1。纯离线：只 import engine.choice，不联网、不碰宿主。
"""
from __future__ import annotations

import copy
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_TESTS = os.path.abspath(os.path.join(_HERE, ".."))
_ENGINE = os.path.abspath(os.path.join(_TESTS, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for _p in (_PLUGIN, _ENGINE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine.choice import choice_tick  # noqa: E402
from engine.heart import repertoire as repertoire_mod  # noqa: E402
from engine.heart import shape as shape_mod  # noqa: E402
from engine.heart import step as heart_mod  # noqa: E402
from engine.heart.schema import PHASES  # noqa: E402
from engine.heart.signals import build_signals as _build_signals  # noqa: E402
from engine.judge import classify_text as _classify_text  # noqa: E402

# 所有剧本的 now 从这里起步，按每步 dt 累加（离线、可复现）。
START = 1_794_000_000.0


def ev(text, ts=None, event_type="user_message", **extra):
    """剧本里的「主人原话」事件（origin=user_text，离线代表真实发言）。"""
    item = {"type": event_type, "text": text, "origin": "user_text"}
    if ts is not None:
        item["ts"] = ts
    item.update(extra)
    return item


def _quiet(label, gap):
    return {"dt": 60.0, "label": label,
            "perceptions": {"at_computer": True, "gap_seconds": float(gap),
                            "events": []}}


_SPOKEN = {"at_computer": True}


def _say(label, text, dt=60.0, event_type="user_message", **extra):
    """主人说话的一拍：人就在电脑前（user_active=True），否则旧引擎的开口流程不成立。"""
    perceptions = dict(_SPOKEN)
    perceptions["user_active"] = True
    perceptions["events"] = [ev(text, event_type=event_type)]
    perceptions.update(extra)
    return {"dt": dt, "label": label, "perceptions": perceptions}


def _judged_say(label, text, dt=60.0):
    """照宿主真实格式来的一拍：事件带 judge 的 L2/L3/L4 判定（H04 心层的真实信号源）。"""
    judged = _classify_text(text)
    return _say(label, text, dt=dt,
                event_type=str(judged.get("event_type") or "user_message"),
                judge=judged)


_BETRAYAL_PREFIX = [
    _say("主人说今晚加班", "今晚加班，晚点聊", dt=0.0),
    {
        "dt": 3900.0,
        "label": "65 分钟后：证据对不上 + 在干嘛呀",
        "perceptions": {
            "at_computer": True,
            "gap_seconds": 3900.0,
            # 宿主按真实发言产出的「对不上」姿态（H04 起会据此生成 anger/hurt）。
            "derive": {"reason": "她注意到说法和看到的对不上", "evidence_match": "mismatch"},
            "events": [ev("在干嘛呀")],
        },
    },
    _quiet("静默 1", 3960.0),
    _quiet("静默 2", 4020.0),
    _quiet("静默 3", 4080.0),
    _say("主人道歉", "对不起，我不该骗你说加班"),
    _quiet("道歉后静默 1", 60.0),
    _quiet("道歉后静默 2", 120.0),
    _quiet("道歉后静默 3", 180.0),
]

# H15：宿主只读执行 recall.chat / recall.timeline 的结果（下一拍从 heart_thoughts 回灌）。
# 聊天那条原话就是剧本第 0 拍主人真说过的那句，证据可逐字追回输入；活动记录那条
# 是「看到的事实」一侧，mismatch 起源的片段重翻它 → 确认对不上 → 憋不住。
_BETRAYAL_RECALL_RESULT = {
    "req_id": "th:recall-chat:ep",
    "kind": "recall.chat",
    "ok": True,
    "items": [{"text": "今晚加班，晚点聊", "ts": START, "source": "chat"}],
    "verdict": "neutral",
    "error": "",
}

_BETRAYAL_TIMELINE_RESULT = {
    "req_id": "th:recall-timeline:ep",
    "kind": "recall.timeline",
    "ok": True,
    "items": [{"text": "今晚加班，晚点聊", "ts": START, "source": "timeline"}],
    "verdict": "neutral",
    "error": "",
}

# H16：2026-11-14 02:00 本地时间（本地时区由 datetime 换算，剧本里只用这一常量）。
NIGHT = 1_794_592_800.0


def _late_night_step(at, switches):
    title = "engine.py - Visual Studio Code"
    return {
        "at": at,
        "dt": 60.0,
        "label": "凌晨两点：还在写代码",
        "perceptions": {
            "at_computer": True,
            "user_active": False,
            "gap_seconds": 300.0,
            "mood": {"valence": 0.35, "arousal": 0.45},
            "situation": {
                "at": at,
                "parts": {"screen": {"ok": True, "windows": [
                    {"app": "Code.exe", "title": title, "foreground": True},
                ]}},
                "errors": [],
            },
            "activity_records": [
                {"ts": at - 7800.0, "app": "Code.exe", "title": title, "idle_s": 0},
                {"ts": at - 3600.0, "app": "Code.exe", "title": title, "idle_s": 0},
                {"ts": at - 420.0, "app": "Code.exe", "title": title, "idle_s": 420},
            ],
            "memory": {"facts": [{"text": "主人喜欢听《夜曲》这首歌"}]},
            "permissions": {"ok": bool(switches), "tier": "easy",
                            "switches": dict(switches)},
            "events": [],
        },
    }


def _late_night_steps(switches_on):
    switches = {"windows": True, "presence_sense": True} if switches_on else {}
    # 第二拍：同一件事还在继续 —— 需要没消失，但关心只在刚出现时给一次。
    return [_late_night_step(NIGHT, switches),
            _late_night_step(NIGHT + 60.0, switches)]


def _cold_night_step(at, label, *, events=None, gap=300.0, dt=60.0,
                     derive=None, activity=True):
    """冷战里的凌晨一拍：可见的工作窗口 + 活动流（这一拍看不出「在吵架」）。"""
    title = "engine.py - Visual Studio Code"
    perceptions = {
        "at": at,
        "at_computer": True,
        "user_active": False,
        "gap_seconds": float(gap),
        "mood": {"valence": 0.35, "arousal": 0.45},
        "situation": {
            "at": at,
            "parts": {"screen": {"ok": True, "windows": [
                {"app": "Code.exe", "title": title, "foreground": True},
            ]}},
            "errors": [],
        },
        "activity_records": ([
            {"ts": at - 7800.0, "app": "Code.exe", "title": title, "idle_s": 0},
            {"ts": at - 3600.0, "app": "Code.exe", "title": title, "idle_s": 0},
            {"ts": at - 420.0, "app": "Code.exe", "title": title, "idle_s": 420},
        ] if activity else []),
        "memory": {"facts": [{"text": "主人喜欢听《夜曲》这首歌"}]},
        "permissions": {"ok": True, "tier": "easy",
                        "switches": {"windows": True, "presence_sense": True}},
        "events": list(events or []),
    }
    if derive:
        perceptions["derive"] = derive
    return {"at": at, "dt": dt, "label": label, "perceptions": perceptions}


# H17：先照 betrayal 的路径把关系吵到 anger/hurt holding（冷战），再让主人在
# 凌晨两点坐在电脑前继续写代码 —— 她还想照顾他，但还气着，所以先记在心里；
# 这一段冷战里只允许破防一次（mono 一小句）；和好之后，下一次 afterthought
# 才是把憋着的关心说出来的时机。
_COLD_FIGHT_STEPS = [
    {"at": NIGHT, "dt": 0.0, "label": "凌晨两点主人说今晚加班",
     "perceptions": {"at_computer": True, "user_active": True,
                     "events": [ev("今晚加班，晚点聊")]}},
    {"at": NIGHT + 3900.0, "dt": 3900.0,
     "label": "65 分钟后：对不上 + 在干嘛呀",
     "perceptions": {
         "at_computer": True,
         "gap_seconds": 3900.0,
         "derive": {"reason": "她注意到说法和看到的对不上",
                    "evidence_match": "mismatch"},
         "events": [ev("在干嘛呀")],
     }},
    _quiet("冷战后静默 1", 3960.0),
    _quiet("冷战后静默 2", 4020.0),
    _quiet("冷战后静默 3", 4080.0),
]


def _cold_night_scenario():
    at = NIGHT + 4080.0
    steps = list(_COLD_FIGHT_STEPS)
    # 「不理你」态（H11/H12 持续状态）里的凌晨：即使其余破防条件全满足，也不破防、
    # 不出声。须排在本段冷战的第一次破防之前，否则结构标记 care_break_at 会先挡住它，
    # 守卫就没有区分度。剧本层用步骤标记 silent_until_hit 直接置状态。
    silent = _cold_night_step(at + 600.0, "不理你态凌晨：他还在写（不应破防）",
                              gap=600.0)
    silent["silent_until_hit"] = True
    steps.append(silent)
    # 同一段冷战里的凌晨：她看见他在熬夜 —— 这拍该「憋着」，同一段冷战只破一次。
    # 这一拍显式清掉剧本层的「不理你」标记（状态不会自动跟随前一拍松开）。
    first = _cold_night_step(at + 660.0, "冷战凌晨：他还在写代码（第一拍）",
                             gap=660.0)
    first["silent_until_hit"] = False
    steps.append(first)
    steps.append(_cold_night_step(at + 720.0, "冷战凌晨：还在写（第二拍）",
                                  gap=720.0))
    # 主人道歉 → 和好；憋着的那条关心等 afterthought 带出来。
    apology = _judged_say("主人道歉：我不该骗你说加班", "对不起，我不该骗你说加班")
    apology["at"] = at + 780.0
    steps.append(apology)
    for i in range(8):
        quiet = _quiet("和好后静默 %d" % (i + 1), 840.0 + 60.0 * i)
        quiet["at"] = at + 840.0 + 60.0 * i
        steps.append(quiet)
    # 和好后的下一次凌晨：他还在写 —— 这次的关心可以正常说出口了。
    steps.append(_cold_night_step(at + 1800.0, "和好后的凌晨：他还在写",
                                  gap=300.0, dt=180.0))
    return steps


SCENARIOS = {
    "betrayal_apology": list(_BETRAYAL_PREFIX),
    "betrayal_fight": (
        list(_BETRAYAL_PREFIX)
        # H05：反击按宿主真实格式附带 judge（与 sad 剧本一致），心层才会真的把它
        # 记成一段情绪；两个分支的阶段路径因而有实质差异，不只是拍数不同。
        + [_judged_say("主人反击：你烦不烦", "你烦不烦")]
        + [_quiet("反击后静默 %d" % (i + 1), 60.0 * (i + 1)) for i in range(6)]
    ),
    # H15：沿 betrayal_fight 走到 anger 正在 holding（憋着）的一拍，再把
    # recall.chat + recall.timeline 的结果回灌进来 —— 聊天里翻到原话、活动记录里
    # 重看当初对不上的证据，确认对不上 → 憋不住 → 当拍转 flare。
    "betrayal_recall": (
        list(_BETRAYAL_PREFIX)
        + [_judged_say("主人反击：你烦不烦", "你烦不烦")]
        + [_quiet("翻旧账前静默 %d" % (i + 1), 60.0 * (i + 1)) for i in range(5)]
        + [{
            "dt": 360.0,
            "label": "翻到聊天记录：对不上，憋不住了",
            "perceptions": {
                "at_computer": True,
                "gap_seconds": 360.0,
                "events": [],
                "heart_thoughts": [
                    copy.deepcopy(_BETRAYAL_RECALL_RESULT),
                    copy.deepcopy(_BETRAYAL_TIMELINE_RESULT),
                ],
            },
        }]
    ),
    "happy": [
        # 具体事件类型照宿主会送的样子来：打招呼 → user_greet，夸唱 → praise。
        _say("我回来了", "我回来了", dt=0.0, event_type="user_greet"),
        _say("你唱得真好听", "你唱得真好听", dt=30.0, event_type="praise"),
        {
            "dt": 30.0,
            "label": "situation：在放歌",
            "perceptions": {
                "at_computer": True,
                "gap_seconds": 30.0,
                # 真实格式的感知快照：类别由 engine.situation.build_card 算出（leisure）。
                "situation": {
                    "at": START + 60.0,
                    "parts": {"screen": {"ok": True, "windows": [
                        {"app": "cloudmusic.exe", "title": "网易云音乐", "foreground": True},
                    ]}},
                    "errors": [],
                },
                "events": [{"type": "idle", "text": "安静", "ts": 0}],
            },
        },
        _quiet("静默 1", 60.0),
        _quiet("静默 2", 120.0),
        _quiet("静默 3", 180.0),
        # H07：隔够开口间隔后主人又夸一句 —— 开心被重新点燃，行为谱应长出一句
        # 真正说出口的「心里的话」（speak.heart），而不是永远停在心里。
        _say("过了一会儿，主人又夸了一句", "刚才那首我还在循环，真好听",
             dt=900.0, event_type="praise"),
    ],
    "sad": (
        [_judged_say("难听死了", "难听死了", dt=0.0),
         _judged_say("你好烦", "你好烦", dt=20.0)]
        + [_quiet("静默 %d" % (i + 1), 60.0 * (i + 1)) for i in range(6)]
    ),
    # H16：凌晨两点还在写代码 —— 真实感知是「本地 02:00 + 工作窗口 + 连续 2 小时 +
    # 5 分钟没输入 + 心情偏低 + 偏好记忆里有一首歌」。care 应从这些事实推断出
    # 熬夜 / 卡住了 / 累了 / 情绪低，并映射成关心候选；权限开着时额外有一条
    # info.window.list（只看一眼），关着时一条 info 都不能有。
    "late_night_coding": _late_night_steps(switches_on=True),
    "late_night_coding_noauth": _late_night_steps(switches_on=False),
    # H17：冷战 + 凌晨两点 —— 憋着 / 同一段冷战只破一次 / 和好后带出。
    "cold_war_night": _cold_night_scenario(),
}


def _summary(i, label, result):
    frame = result.get("heart_frame") or {}
    heart = result.get("state", {}).get("heart") or {}
    episodes = [ep for ep in heart.get("episodes") or [] if isinstance(ep, dict)]
    return {
        "i": i,
        "label": label,
        "actions": ["%s:%s" % (a.get("type"), a.get("action"))
                    for a in result.get("actions") or []],
        "dominant": frame.get("dominant"),
        "blend": frame.get("blend"),
        "behavior": frame.get("behavior"),
        "shape": frame.get("shape"),
        "arc": heart.get("arc"),
        "episode_ids": [str(ep.get("id") or "") for ep in episodes],
        "episode_emotions": [str(ep.get("emotion") or "") for ep in episodes],
        "episode_phases": [str(ep.get("phase") or "") for ep in episodes],
        "episode_half_lives": [ep.get("half_life_s") for ep in episodes],
        "synthetic_episodes": [bool(ep.get("synthetic")) for ep in episodes],
        "evidence": copy.deepcopy(frame.get("evidence") or []),
        "spec_reasons": [str(spec.get("reason") or "")
                         for spec in frame.get("specs") or []
                         if isinstance(spec, dict)],
        "spec_actions": [str(spec.get("action") or "")
                         for spec in frame.get("specs") or []
                         if isinstance(spec, dict)],
        "spec_sources": [str(spec.get("source") or "")
                         for spec in frame.get("specs") or []
                         if isinstance(spec, dict)],
        "inner": frame.get("inner") or [],
        "care_held": copy.deepcopy(heart.get("care_held") or []),
        "care_break_at": heart.get("care_break_at"),
    }


def run(name):
    """跑一个剧本，返回每拍摘要；``run("all")`` 返回 {剧本名: 摘要列表}。"""
    if name == "all":
        return {key: run(key) for key in SCENARIOS}
    if name not in SCENARIOS:
        raise KeyError("未知剧本：%s（可选：%s）" % (name, ", ".join(SCENARIOS)))

    now = START
    state = None
    out = []
    for i, step in enumerate(SCENARIOS[name]):
        if step.get("at") is not None:
            now = float(step["at"])          # H16：剧本可以指定绝对时刻（凌晨两点）
        else:
            now += float(step.get("dt") or 0.0)
        if "silent_until_hit" in step and state is not None:
            state["silent_until_hit"] = bool(step["silent_until_hit"])
        result = choice_tick(state, step.get("perceptions") or {}, now=now)
        state = result.get("state")
        out.append(_summary(i, step.get("label", ""), result))
    return out


# ── 分层断言：键是片号，值是 (剧本名, 每拍摘要) -> 失败信息列表 ──────────
def _check_h01(name, steps):
    failures = []
    for step in steps:
        inner = step.get("inner") or []
        if not any("心层就位" in line for line in inner):
            failures.append("[H01] %s 第 %d 拍缺少「心层就位」：%r"
                            % (name, step["i"], inner))
    return failures


# ── H04：情绪片段（生成 / 编号唯一 / 半衰期 / dominant）──────────────────
_H04_REQUIRED = {
    "betrayal_apology": {"anger", "hurt"},
    "betrayal_fight": {"anger", "hurt"},
    "happy": {"joy"},
    "sad": {"hurt", "sadness"},
}


def _check_h04(name, steps):
    failures = []
    seen_emotions = set()
    for step in steps:
        seen_emotions.update(step.get("episode_emotions") or [])
        ids = step.get("episode_ids") or []
        if any(not ep_id for ep_id in ids):
            failures.append("[H04] %s 第 %d 拍有片段 id 为空：%r"
                            % (name, step["i"], ids))
        if len(set(ids)) != len(ids):
            failures.append("[H04] %s 第 %d 拍片段 id 不唯一：%r"
                            % (name, step["i"], ids))
        for hl in step.get("episode_half_lives") or []:
            if not isinstance(hl, (int, float)) or float(hl) < 60.0:
                failures.append("[H04] %s 第 %d 拍半衰期异常：%r"
                                % (name, step["i"], hl))
        if any(step.get("synthetic_episodes") or []):
            failures.append("[H04] %s 第 %d 拍真实输入却出现 synthetic 片段"
                            % (name, step["i"]))
        dominant = step.get("dominant")
        blend = step.get("blend") or []
        if dominant and blend:
            top = max(float(item.get("intensity") or 0.0) for item in blend)
            if abs(float(dominant.get("intensity") or 0.0) - top) > 1e-6:
                failures.append("[H04] %s 第 %d 拍 dominant 不是最强的：%r vs %r"
                                % (name, step["i"], dominant, blend))
    missing = _H04_REQUIRED.get(name, set()) - seen_emotions
    if missing:
        failures.append("[H04] %s 缺少情绪片段 %s（实际出现 %s）"
                        % (name, sorted(missing), sorted(seen_emotions)))
    return failures


# ── H05：阶段转移（路径合法 / 可复现 / 两分支不同 / inner 说清）──────────
def _phase_paths(steps):
    """片段 id → 该片段逐拍阶段序列（片段不存在的拍不记）。"""
    paths = {}
    for step in steps:
        ids = step.get("episode_ids") or []
        phases = step.get("episode_phases") or []
        for ep_id, phase in zip(ids, phases):
            paths.setdefault(ep_id, []).append(phase)
    return paths


# H16：这两个剧本只给「看到的处境」，没有任何带情绪的发言 —— 本来就不该长出
# 情绪片段。H05 对它们的断言因此改成「确认没有片段」，其余剧本照旧。
_NO_EPISODE_SCENARIOS = {"late_night_coding", "late_night_coding_noauth"}


def _check_h05(name, steps):
    failures = []
    paths = _phase_paths(steps)
    if name in _NO_EPISODE_SCENARIOS:
        if paths:
            failures.append("[H05] %s 声明没有情绪输入，却长出了片段：%r"
                            % (name, sorted(paths)))
        return failures
    if not paths:
        failures.append("[H05] %s 没有任何情绪片段可观察阶段" % name)
        return failures
    for ep_id, path in paths.items():
        for phase in path:
            if phase not in PHASES:
                failures.append("[H05] %s 片段 %s 出现非法阶段 %r"
                                % (name, ep_id, phase))
        if len(set(path)) < 2:
            failures.append("[H05] %s 片段 %s 从未转移（路径 %r）"
                            % (name, ep_id, path))
    transitions = [line for step in steps for line in (step.get("inner") or [])
                   if "阶段：" in line]
    if not transitions:
        failures.append("[H05] %s 没有任何阶段转移记录" % name)
    for line in transitions:
        if "→" not in line or "因为" not in line or "抽中概率" not in line:
            failures.append("[H05] %s 转移记录没说清「从 X 到 Y，因为…，概率 p」：%r"
                            % (name, line))
    # 固定种子可复现：同一输入重跑，阶段路径必须逐字一致。
    if _phase_paths(run(name)) != paths:
        failures.append("[H05] %s 同一输入重跑阶段路径不一致（随机源没锁死）" % name)
    return failures


def _branch_signature(steps):
    """逐拍的 (情绪集合, 阶段集合) 签名：能看出新片段与阶段差异。"""
    return [(tuple(step.get("episode_emotions") or []),
             tuple(step.get("episode_phases") or [])) for step in steps]


def _check_h05_branches(runs):
    """betrayal 两个分支（道歉 / 反击）的阶段路径必须不同。"""
    apology = _branch_signature(runs.get("betrayal_apology") or [])
    fight = _branch_signature(runs.get("betrayal_fight") or [])
    if not apology or not fight:
        return ["[H05] betrayal 两分支没有可对比的心层摘要"]
    if apology == fight:
        return ["[H05] betrayal 两分支阶段路径完全相同（阶段转移没吃到回应差异）"]
    return []


# ── H07：行为谱（speak / quiet / silence 家族真的落到拍上）────────────────
def _check_h07(name, steps):
    failures = []
    families = set()
    for step in steps:
        behavior = step.get("behavior")
        if not isinstance(behavior, dict):
            continue
        family = str(behavior.get("family") or "")
        families.add(family)
        names = [str(item).split(":", 1)[1]
                 for item in (step.get("actions") or []) if ":" in str(item)]
        if family == "silence":
            # 沉默那一拍：不许有任何说话类动作（沉默不是「没抽到」，是这一拍的选择）。
            spoken = [n for n in names if n.startswith("speak.")]
            if spoken:
                failures.append("[H07] %s 第 %d 拍选了沉默却仍出声：%r"
                                % (name, step["i"], spoken))
    if name == "happy":
        if "speak" not in families:
            failures.append("[H07] happy 从没出现 speak 家族行为（实际 %s）"
                            % sorted(families))
        said = [item for step in steps for item in (step.get("actions") or [])
                if str(item).endswith(":speak.heart")]
        if not said:
            failures.append("[H07] happy 没有真的说出过一句心里话（speak.heart）")
    if name == "sad":
        if "silence" not in families:
            failures.append("[H07] sad 从没出现 silence 家族行为（实际 %s）"
                            % sorted(families))
    return failures


# ── H08：行为效果学习（同一行为 bad×2 → 同情境概率下降；合成不改账本）──────
_H08_CONTEXT = {
    "dominant": {"episode_id": "h08ep", "emotion": "joy", "phase": "flare",
                 "intensity": 0.7},
    "tier": "real", "evidence": [], "traits": {},
}
_H08_PICK_SIGNALS = {"mood": [0.2, 0.5], "user_active": True,
                     "at_computer": True}


def _h08_heart(ledger=None, last=None):
    return {
        "episodes": [{
            "id": "h08ep", "emotion": "joy", "phase": "flare",
            "intensity": 0.7, "peak": 0.7, "born_at": START,
            "last_fed_at": START, "phase_since": START,
            "half_life_s": 86400.0, "synthetic": False,
        }],
        "behavior_ledger": dict(ledger or {}),
        "last_behavior": dict(last or {}),
        "last_step_at": START,
    }


def _h08_last(at, judged=False):
    return {"id": "joy.share", "family": "speak", "emotion": "joy",
            "phase": "flare", "episode_id": "h08ep", "synthetic": False,
            "at": at, "judged": judged}


def _h08_step(heart, event, now):
    signals = _build_signals(
        {"events": [event], "at_computer": True, "user_active": True},
        {}, {"heart": heart}, now)
    return heart_mod.heart_step(heart, signals, now=now)


def _h08_event(text, ts, *, origin="user_text", synthetic=False):
    event = {"type": "user_message", "text": text, "ts": ts, "origin": origin,
             "judge": {"l4": {"labels": [
                 {"label": "annoyance", "intensity": 0.9}]}}}
    if synthetic:
        event["synthetic"] = True
    return event


def _check_h08():
    """用一个可复现的小剧本跑完 H08：判 bad×2 → 概率下降；合成回复不改账本。"""
    failures = []
    now = START
    heart = _h08_heart(last=_h08_last(now))
    p_before = repertoire_mod.probability(
        _h08_heart(), _H08_CONTEXT, _H08_PICK_SIGNALS, {}, "joy.share")

    for round_no in (1, 2):
        if round_no == 2:
            # 同一情境又选中同一条行为（新的一次），主人再次回得难听。
            heart["last_behavior"] = _h08_last(now)
        now += 60.0
        heart, frame = _h08_step(heart, _h08_event("你烦不烦", now), now)
        stats = (heart.get("behavior_ledger") or {}).get("joy.share") or {}
        bad = int(stats.get("bad") or 0)
        if bad != round_no:
            failures.append("[H08] 第 %d 次判 bad 后账本 bad=%d（期望 %d）：%r"
                            % (round_no, bad, round_no, stats))
        if not any("行为效果" in line for line in frame.get("inner") or []):
            failures.append("[H08] 第 %d 次判效果没有写进 inner" % round_no)

    p_after = repertoire_mod.probability(
        _h08_heart(ledger=heart.get("behavior_ledger")), _H08_CONTEXT,
        _H08_PICK_SIGNALS, {}, "joy.share")
    if not p_after < p_before:
        failures.append("[H08] 同一行为 bad×2 后同情境概率没下降：%.4f → %.4f"
                        % (p_before, p_after))

    # 合成回复（探针 / 标了 synthetic）绝不改账本，也不把它判成 bad。
    ledger_before = copy.deepcopy(heart.get("behavior_ledger") or {})
    heart["last_behavior"] = _h08_last(now)
    now += 60.0
    heart, frame = _h08_step(
        heart, _h08_event("你烦不烦", now, origin="probe", synthetic=True), now)
    if (heart.get("behavior_ledger") or {}) != ledger_before:
        failures.append("[H08] 合成发言改了行为账本：%r → %r"
                        % (ledger_before, heart.get("behavior_ledger")))
    if any("行为效果" in line for line in frame.get("inner") or []):
        failures.append("[H08] 合成发言被当成了主人回复（inner 出现行为效果）")

    print("[H08] 同一行为 bad×2：同情境抽中概率 p=%.4f → p=%.4f；"
          "合成回复后账本仍是 %r" % (p_before, p_after, ledger_before))
    return failures


# ── H09：话语形态（speak 拍必有 shape；silent 不出声；无原话不 quote）────────
# H10 追加三种多拍形态；单拍形态仍是 1 拍，多拍形态拍数按各自规则。
_H09_SHAPES = {"silent", "mono", "short", "outpour", "trail", "quote",
               "evidence", "burst", "retract", "afterthought"}
_H10_BEAT_RANGE = {"burst": (2, 4), "retract": (2, 2), "afterthought": (1, 1)}


def _check_h09(name, steps):
    failures = []
    seen = set()
    for step in steps:
        shape = step.get("shape")
        behavior = step.get("behavior") if isinstance(step.get("behavior"), dict) else {}
        family = str(behavior.get("family") or "")
        if shape is None:
            if family == "speak":
                failures.append("[H09] %s 第 %d 拍是 speak 行为却没有形态"
                                % (name, step["i"]))
            continue
        if not isinstance(shape, dict):
            failures.append("[H09] %s 第 %d 拍 shape 不是对象：%r"
                            % (name, step["i"], shape))
            continue
        shape_id = str(shape.get("id") or "")
        seen.add(shape_id)
        if shape_id not in _H09_SHAPES:
            failures.append("[H09] %s 第 %d 拍非法形态 %r"
                            % (name, step["i"], shape_id))
        beats = shape.get("beats")
        if shape_id in _H10_BEAT_RANGE:
            low, high = _H10_BEAT_RANGE[shape_id]
            if not (isinstance(beats, int) and low <= beats <= high):
                failures.append("[H10] %s 第 %d 拍 %s 拍数越界：%r"
                                % (name, step["i"], shape_id, beats))
        elif beats != 1:
            failures.append("[H09] %s 第 %d 拍 beats 不是 1：%r"
                            % (name, step["i"], beats))
        if not str(shape.get("instruction") or "").strip():
            failures.append("[H09] %s 第 %d 拍形态没有 instruction"
                            % (name, step["i"]))
        if family != "speak":
            failures.append("[H09] %s 第 %d 拍非 speak 行为也带了形态（%s/%s）"
                            % (name, step["i"], family or "-", shape_id))
        names = [str(item).split(":", 1)[1]
                 for item in (step.get("actions") or []) if ":" in str(item)]
        spoken = [n for n in names if n.startswith("speak.")]
        if shape_id == "silent" and spoken:
            failures.append("[H09] %s 第 %d 拍形态是 silent 却仍出声：%r"
                            % (name, step["i"], spoken))
        if shape_id in ("quote", "evidence"):
            # H15：frame["evidence"] 有真实原话时才允许；没有就必须已降级成 short。
            if not step.get("evidence"):
                failures.append("[H09] %s 第 %d 拍没有原话却用了 %s"
                                % (name, step["i"], shape_id))
    if name == "happy" and not seen:
        failures.append("[H09] happy 从未出现任何话语形态")
    return failures


# ── H10：多拍（三拍依次出、主人插话后作废、合成来源不外显）──────────────
def _h10_heart():
    return {
        "episodes": [{
            "id": "h10ep", "emotion": "joy", "phase": "flare",
            "intensity": 0.7, "peak": 0.7, "born_at": START,
            "last_fed_at": START, "phase_since": START,
            "half_life_s": 86400.0, "synthetic": False,
        }],
        "last_step_at": START,
    }


def _h10_names(result):
    return [str(a.get("action") or "") for a in result.get("actions") or []]


def _h10_beat_actions(result):
    out = []
    for action in result.get("actions") or []:
        tag = action.get("heart") if isinstance(action, dict) else None
        if isinstance(tag, dict) and isinstance(tag.get("beat"), dict):
            out.append(action)
    return out


def _h10_beat_intents(state):
    return [it for it in state.get("intents") or []
            if isinstance(it.get("heart"), dict)
            and isinstance(it["heart"].get("beat"), dict)]


def _h10_first_and_due(start, failures):
    """跑第一拍并返回 (state, 最早一拍到点时间)。"""
    first = choice_tick(
        {"heart": _h10_heart(), "tier": "mid"},
        {"events": [ev("我回来了", ts=start, event_type="user_greet")],
         "at_computer": True, "user_active": True}, now=start)
    beats = (first["state"].get("heart") or {}).get("beats") or []
    if not beats:
        failures.append("[H10fix] 第一拍之后没有排上后续拍")
        return first["state"], start + 6.0
    return first["state"], float(beats[0].get("due_at") or start + 6.0) + 0.5


def _check_h10():
    """离线模拟 beat_due：burst 三拍依次出；主人插话后剩余拍作废；合成拍不外显。"""
    failures = []
    original_select = shape_mod.select_with_notes
    original_pick = repertoire_mod.pick
    burst = dict(shape_mod.SHAPES["burst"])
    burst["beats"] = 3
    burst["plan"] = {
        "total": 3, "defer_first": False,
        "beats": [{"index": 2, "due_in": 5.0, "instruction": "补第二拍"},
                  {"index": 3, "due_in": 12.0, "instruction": "补第三拍"}],
    }
    shape_mod.select_with_notes = lambda *args, **kwargs: (dict(burst), [])
    repertoire_mod.pick = lambda *args, **kwargs: dict(
        repertoire_mod.BEHAVIORS["joy.share"])
    try:
        now = START
        first = choice_tick(
            {"heart": _h10_heart(), "tier": "mid"},
            {"events": [ev("我回来了", ts=now, event_type="user_greet")],
             "at_computer": True, "user_active": True}, now=now)
        if "speak.heart" not in _h10_names(first):
            failures.append("[H10] 第一拍没有说出口：%r" % _h10_names(first))
        beats = (first["state"].get("heart") or {}).get("beats") or []
        if [int(beat.get("index") or 0) for beat in beats] != [2, 3]:
            failures.append("[H10] 后续拍没有按顺序排队：%r" % beats)
        if any(float(beat.get("due_at") or 0) <= now for beat in beats):
            failures.append("[H10] 后续拍的 due_at 不是将来：%r" % beats)

        t2 = float(beats[0]["due_at"]) + 0.5 if beats else now + 6
        second = choice_tick(
            first["state"],
            {"events": [], "at_computer": True, "user_active": True,
             "heart_beat_due": True}, now=t2)
        spoken2 = [name for name in _h10_names(second) if name.startswith("speak.")]
        if spoken2 != ["speak.heart"]:
            failures.append("[H10] 第二拍不是只补一拍：%r" % _h10_names(second))
        beat_actions = _h10_beat_actions(second)
        if not beat_actions or int(
                (beat_actions[0].get("heart") or {}).get("beat", {}).get("index") or 0) != 2:
            failures.append("[H10] 第二拍标签不对：%r" % beat_actions)
        beats = (second["state"].get("heart") or {}).get("beats") or []

        t3 = float(beats[0]["due_at"]) + 0.5 if beats else t2 + 1
        third = choice_tick(
            second["state"],
            {"events": [], "at_computer": True, "user_active": True,
             "heart_beat_due": True}, now=t3)
        spoken3 = [name for name in _h10_names(third) if name.startswith("speak.")]
        if spoken3 != ["speak.heart"]:
            failures.append("[H10] 第三拍不是只补一拍：%r" % _h10_names(third))
        beat_actions = _h10_beat_actions(third)
        if not beat_actions or int(
                (beat_actions[0].get("heart") or {}).get("beat", {}).get("index") or 0) != 3:
            failures.append("[H10] 第三拍标签不对：%r" % beat_actions)
        if (third["state"].get("heart") or {}).get("beats"):
            failures.append("[H10] 三拍出完队列没空：%r"
                            % (third["state"].get("heart") or {}).get("beats"))
        quiet = choice_tick(
            third["state"],
            {"events": [], "at_computer": True, "user_active": True},
            now=t3 + 60)
        if _h10_beat_actions(quiet):
            failures.append("[H10] 没有到点的拍却又补了一拍：%r"
                            % _h10_names(quiet))

        # 主人插话：之前排队的拍全部作废（inner 有记账；本拍新长出的拍不算旧的）。
        now2 = START + 600
        first2 = choice_tick(
            {"heart": _h10_heart(), "tier": "mid"},
            {"events": [ev("我回来了", ts=now2, event_type="user_greet")],
             "at_computer": True, "user_active": True}, now=now2)
        if not ((first2["state"].get("heart") or {}).get("beats") or []):
            failures.append("[H10] 插话前没有排上后续拍")
        interrupt = choice_tick(
            first2["state"],
            {"events": [ev("你在干嘛", ts=now2 + 3)],
             "at_computer": True, "user_active": True}, now=now2 + 3)
        left = (interrupt["state"].get("heart") or {}).get("beats") or []
        stale = [beat for beat in left
                 if float(beat.get("created_at") or 0) < now2 + 3]
        if stale:
            failures.append("[H10] 主人插话后旧拍没作废：%r" % stale)
        inner = (interrupt.get("heart_frame") or {}).get("inner") or []
        if not any("作废" in line for line in inner):
            failures.append("[H10] 插话作废没有写进 inner：%r" % inner[:6])

        # H10fix：取出来的拍被别的门挡住 → 当轮作废，不跨到主人插话后的普通拍。
        # 情况一：补拍轮只有活跃信号（user_return），被安静拍规则挡住。
        now4 = START + 1800
        quiet_state, t_due = _h10_first_and_due(now4, failures)
        quiet_beat = choice_tick(
            quiet_state,
            {"events": [{"type": "user_return", "ts": t_due}],
             "at_computer": True, "user_active": True, "heart_beat_due": True},
            now=t_due)
        if _h10_beat_actions(quiet_beat):
            failures.append("[H10fix] 被安静拍挡住的拍还是说出口了：%r"
                            % _h10_names(quiet_beat))
        if _h10_beat_intents(quiet_beat["state"]):
            failures.append("[H10fix] 被挡住的拍留在意图队列里：%r"
                            % _h10_beat_intents(quiet_beat["state"]))
        held = quiet_beat["state"].get("last_hold") or {}
        if str(held.get("reason_code") or "") != "heart.beat|not_sent_voided":
            failures.append("[H10fix] 被挡住的拍没有记作废：%r" % held)
        later = choice_tick(
            quiet_beat["state"],
            {"events": [ev("你在干嘛", ts=t_due + 3)],
             "at_computer": True, "user_active": True}, now=t_due + 3)
        if _h10_beat_actions(later):
            failures.append("[H10fix] 主人插话后普通拍冒出了旧后续：%r"
                            % _h10_names(later))

        # 情况二：主人说过在上班，补拍被「不闲聊」挡住，同样当轮作废。
        now5 = START + 2400
        work_state, t_work = _h10_first_and_due(now5, failures)
        work_state["owner"] = {"state": "working", "evidence": "在上班",
                               "ts": now5}
        work_beat = choice_tick(
            work_state,
            {"events": [], "at_computer": True, "user_active": True,
             "heart_beat_due": True}, now=t_work)
        if _h10_beat_actions(work_beat):
            failures.append("[H10fix] 主人在上班时补拍还是说出口了：%r"
                            % _h10_names(work_beat))
        if _h10_beat_intents(work_beat["state"]):
            failures.append("[H10fix] 主人在上班时拍留在意图队列里：%r"
                            % _h10_beat_intents(work_beat["state"]))
        held = work_beat["state"].get("last_hold") or {}
        if str(held.get("reason_code") or "") != "heart.beat|not_sent_voided":
            failures.append("[H10fix] 主人在上班时没有记作废：%r" % held)

        # 合成来源的拍到点也不外显（H02 复审义务）。
        now3 = START + 1200
        synthetic_beat = {
            "id": "burst:synthetic:2", "shape_id": "burst", "index": 2,
            "total": 3, "instruction": "补第二拍", "episode_id": "h10ep",
            "synthetic": True, "outward": True,
            "behavior": {"id": "joy.share", "family": "speak",
                         "describe": "想分享", "outward": True},
            "strength": 0.8, "reason": "测试", "created_at": now3,
            "due_at": now3 - 1,
        }
        state3 = {"heart": dict(_h10_heart(), beats=[synthetic_beat]),
                  "tier": "mid"}
        blocked = choice_tick(
            state3, {"events": [], "at_computer": True, "user_active": True,
                     "heart_beat_due": True}, now=now3)
        if _h10_beat_actions(blocked):
            failures.append("[H10] 合成来源的拍外显了：%r"
                            % _h10_names(blocked))
    finally:
        shape_mod.select_with_notes = original_select
        repertoire_mod.pick = original_pick
    print("[H10] burst 三拍依次出、插话作废、合成拍不外显：%s"
          % ("FAIL" if failures else "OK"))
    return failures


# ── H11：冲突弧线（道歉 vs 反击 的阶段路径 / 行为 / 形态）────────────────
def _h11_start(now):
    """同一段已经烧到 ruminating 的 anger，作为两条分支的共同起点。"""
    return {
        "tick": 1,
        "heart": {
            "episodes": [{
                "id": "ep_arc", "emotion": "anger", "cause": "他骗我",
                "target": "owner", "kind": "emotional",
                "intensity": 0.6, "peak": 0.8, "phase": "ruminating",
                "born_at": now - 3600.0, "last_fed_at": now - 3600.0,
                "phase_since": now - 60.0, "half_life_s": 3600.0,
                "synthetic": False,
            }],
            "arc": {"tension": 0.6, "momentum": 0.4, "pride": 0.5,
                    "need": 0.3, "opened_at": now - 3600.0},
            "last_step_at": now - 60.0,
        },
    }


def _h11_branch(reply, now0=START, steps=8, gap=600.0):
    """回一句 → 之后连续安静；返回每拍摘要（全内存、可复现）。"""
    state = _h11_start(now0)
    rows = []
    for i in range(steps):
        now = now0 + gap * (i + 1)
        perceptions = {"at_computer": True, "gap_seconds": gap,
                       "events": [] if i else [ev(reply)]}
        if i == 0:
            perceptions["user_active"] = True
        result = choice_tick(state, perceptions, now=now)
        state = result.get("state") or {}
        frame = result.get("heart_frame") or {}
        heart = state.get("heart") or {}
        behavior = frame.get("behavior") or {}
        shape = frame.get("shape") or {}
        dominant = frame.get("dominant") or {}
        rows.append({
            "arc": heart.get("arc") or {},
            "phase": str(dominant.get("phase") or ""),
            "emotion": str(dominant.get("emotion") or ""),
            "behavior": str(behavior.get("id") or ""),
            "family": str(behavior.get("family") or ""),
            "shape": str(shape.get("id") or ""),
            "inner": frame.get("inner") or [],
        })
    return rows


def _check_h11(runs):
    failures = []
    apology = _h11_branch("对不起，我不该骗你说加班")
    fight = _h11_branch("你烦不烦，别管我")

    ap_arc = apology[-1]["arc"]
    fi_arc = fight[-1]["arc"]
    if not (float(ap_arc.get("tension") or 0.0) <= 0.35):
        failures.append("[H11] 道歉后张力没有大降：%r" % (ap_arc,))
    if not (float(ap_arc.get("momentum") or 0.0) < 0.0):
        failures.append("[H11] 道歉后动量没转负：%r" % (ap_arc,))
    if not (float(fi_arc.get("tension") or 0.0)
            > float(ap_arc.get("tension") or 0.0) + 0.2):
        failures.append("[H11] 反击分支的张力没有明显更高：道歉 %r / 反击 %r"
                        % (ap_arc, fi_arc))
    if not (float(fi_arc.get("momentum") or 0.0) > 0.0):
        failures.append("[H11] 反击后动量没有继续升温：%r" % (fi_arc,))

    # 阶段路径 / 行为 / 形态：两条分支必须走得不一样。
    ap_phases = [row["phase"] for row in apology]
    fi_phases = [row["phase"] for row in fight]
    if ap_phases == fi_phases:
        failures.append("[H11] 道歉与反击的阶段路径一样：%r" % (ap_phases,))
    if [row["behavior"] for row in apology] == [row["behavior"] for row in fight]:
        failures.append("[H11] 道歉与反击的行为序列一样")
    ap_shapes = [row["shape"] for row in apology if row["shape"]]
    fi_shapes = [row["shape"] for row in fight if row["shape"]]
    if ap_shapes == fi_shapes or not (ap_shapes or fi_shapes):
        failures.append("[H11] 道歉与反击的形态没有区别：%r / %r"
                        % (ap_shapes, fi_shapes))

    # 反击把 anger 转成 hurt；道歉分支不该出现这种转法。
    if "hurt" not in [row["emotion"] for row in fight]:
        failures.append("[H11] 反击后没有 anger → hurt")
    if "hurt" in [row["emotion"] for row in apology]:
        failures.append("[H11] 道歉分支不该凭空转成 hurt")

    ap_inner = "；".join("；".join(row["inner"]) for row in apology)
    fi_inner = "；".join("；".join(row["inner"]) for row in fight)
    if "回应评估：真诚道歉" not in ap_inner:
        failures.append("[H11] 道歉分支没有回应评估记录")
    if "回应评估：反击" not in fi_inner:
        failures.append("[H11] 反击分支没有回应评估记录")
    if "转成委屈" not in fi_inner:
        failures.append("[H11] 反击分支没有写 anger → hurt 的来由")
    if "→ softening" in ap_inner and "动量已经转负" not in ap_inner:
        failures.append("[H11] 进了 softening 却没写清动量已转负")

    # 同一分支重复跑：逐字相同（种子只由 tick 决定）。
    if _h11_branch("你烦不烦，别管我") != fight:
        failures.append("[H11] 同一分支重复跑结果不一致")

    # 不同种子（起点差 1 秒）可以不同，但每一步都必须合法。
    other = _h11_branch("对不起，我不该骗你说加班", now0=START + 1.0)
    for row in other:
        if row["phase"] and row["phase"] not in PHASES:
            failures.append("[H11] 不同种子走出了非法阶段：%r" % (row["phase"],))
        if not -1.0 <= float(row["arc"].get("momentum") or 0.0) <= 1.0:
            failures.append("[H11] 动量越界：%r" % (row["arc"],))

    # 既有 betrayal 两分支：最后一步的弧线也要分得开。
    ap_last = (runs.get("betrayal_apology") or [{}])[-1].get("arc") or {}
    fi_last = (runs.get("betrayal_fight") or [{}])[-1].get("arc") or {}
    if not (float(ap_last.get("tension") or 0.0)
            < float(fi_last.get("tension") or 0.0)):
        failures.append("[H11] betrayal 两分支的张力没有分开：%r / %r"
                        % (ap_last, fi_last))
    fi_text = "；".join("；".join(step["inner"] or [])
                       for step in runs.get("betrayal_fight") or [])
    if "回应评估：反击" not in fi_text:
        failures.append("[H11] betrayal_fight 没有记下反击")

    print("[H11] 道歉 vs 反击：阶段 / 行为 / 形态分开，同种子可复现：%s"
          % ("FAIL" if failures else "OK"))
    return failures


def _check_h12():
    """H12 护栏：冷战上限 / 和好 / 强度档门 / 道歉后沉默家族消失。"""
    failures = []

    def ep(phase="holding", born=None, phase_since=None, **overrides):
        born = START - 600.0 if born is None else born
        item = {
            "id": "ep_h12", "emotion": "anger", "cause": "他骗我",
            "target": "owner", "kind": "emotional", "intensity": 0.8,
            "peak": 0.8, "phase": phase, "born_at": born,
            "last_fed_at": born,
            "phase_since": START if phase_since is None else phase_since,
            "half_life_s": 86400.0, "synthetic": False,
        }
        item.update(overrides)
        return item

    def step(heart, signals, now=START):
        return heart_mod.heart_step(heart, dict({"config": {}}, **signals), now=now)

    # 1. 冷战上限：13 小时 → softening；11 小时 → 不动。
    over, over_frame = step(
        {"episodes": [ep(born=START - 13 * 3600.0)]},
        {"config": {"max_cold_hours": 12}})
    if over["episodes"][0]["phase"] != "softening":
        failures.append("[H12] 超过 max_cold_hours 没有强制 softening：%s"
                        % over["episodes"][0]["phase"])
    if not any("冷战上限" in line for line in over_frame.get("inner") or []):
        failures.append("[H12] 冷战上限没有写 inner")
    under, _under_frame = step(
        {"episodes": [ep(born=START - 11 * 3600.0)]},
        {"config": {"max_cold_hours": 12}})
    if under["episodes"][0]["phase"] != "holding":
        failures.append("[H12] 没到上限就软化了：%s"
                        % under["episodes"][0]["phase"])

    # 2. 和好：真实求和原话 → 张力 0 / 动量下限 / 片段 softening；合成不触发。
    reconcile_heart = {"episodes": [ep()], "arc": {
        "tension": 0.9, "momentum": 0.5, "pride": 0.6, "need": 0.5,
        "opened_at": START - 900.0}}
    new, frame = step(reconcile_heart, {"user_texts": [{
        "origin": "user_text", "text": "别生气了好不好", "ts": START}]})
    if new["arc"]["tension"] != 0.0 or new["arc"]["momentum"] != -1.0:
        failures.append("[H12] 和好没有收弧线：%r" % (new["arc"],))
    if new["episodes"][0]["phase"] != "softening":
        failures.append("[H12] 和好没有让片段转 softening")
    if not any("和好" in line for line in frame.get("inner") or []):
        failures.append("[H12] 和好没有写 inner")
    synth, _synth_frame = step(reconcile_heart, {"user_texts": [{
        "origin": "probe", "synthetic": True,
        "text": "别生气了好不好", "ts": START}]})
    if synth["arc"]["tension"] != 0.9:
        failures.append("[H12] 合成求和原话改了真实弧线")

    # 3. 强度档门：在上班 + 时间线对得上 → 不生成 anger；对不上照常生气。
    calm, calm_frame = step({}, {"owner_state": "working",
                                 "evidence_match": "match"})
    if any(item["emotion"] == "anger" for item in calm["episodes"]):
        failures.append("[H12] 在上班 + 对得上仍生成 anger")
    if not any("强度档门" in line for line in calm_frame.get("inner") or []):
        failures.append("[H12] 强度档门没有写 inner")
    hot, _hot_frame = step({}, {"owner_state": "working",
                               "evidence_match": "mismatch"})
    if not any(item["emotion"] == "anger" for item in hot["episodes"]):
        failures.append("[H12] 在上班 + 对不上没有生气")

    # 4. 观察②：真诚道歉后 6 拍不再抽到「憋着 / 冷处理」两个沉默行为。
    heart = {"episodes": [ep(intensity=0.9, peak=0.9, phase_since=START - 600.0)],
             "arc": {
                 "tension": 0.7, "momentum": 0.5, "pride": 0.5, "need": 0.4,
                 "opened_at": START - 900.0}}
    heart, _apology_frame = step(heart, {"user_texts": [{
        "origin": "user_text", "text": "对不起，我不该骗你说加班，是我的错",
        "ts": START}]})
    behavior_ids = []
    for i in range(1, 7):
        heart, tick_frame = step(
            heart, {"at_computer": True, "user_active": True},
            now=START + 60.0 * i)
        behavior_ids.append(str((tick_frame.get("behavior") or {}).get("id") or "-"))
    if any(bid in ("anger.cold_treatment", "anger.hold_back")
           for bid in behavior_ids):
        failures.append("[H12] 真诚道歉后仍选憋着 / 冷处理：%r" % (behavior_ids,))

    print("[H12] 冷战上限 13h→softening / 11h→holding；和好张力 0.90→0.00、"
          "动量 →−1.00；强度档门 working+match 无 anger；道歉后 6 拍行为=%s"
          % ("/".join(behavior_ids)))
    return failures


# ── H15：心思回灌（翻到对不上 → 憋不住；原话逐字可追回输入）─────────────
def _scenario_input_texts(name):
    """剧本里主人真正说过的文字（只取 events[].text）。

    返工 3-B：回灌结果 ``heart_thoughts[].items`` 不算「输入」——那是宿主只读翻出来
    的记录，若把它也当输入源，evidence 的「逐字可追溯」就变成自我引用，证明不了
    原话来自主人。
    """
    out = []
    for step in SCENARIOS[name]:
        perceptions = step.get("perceptions") or {}
        for event in perceptions.get("events") or []:
            if isinstance(event, dict) and str(event.get("text") or "").strip():
                out.append(str(event["text"]))
    return out


def _check_h15(name, steps):
    """betrayal_recall：mismatch + holding → flare；evidence 每条都能追回输入原文。"""
    if name != "betrayal_recall":
        return []
    failures = []
    inner = "；".join("；".join(step.get("inner") or []) for step in steps)
    if "翻到对不上" not in inner:
        failures.append("[H15] betrayal_recall 没有「翻到对不上」的回灌记录")
    if "立刻转 flare" not in inner or "憋不住了" not in inner:
        failures.append("[H15] betrayal_recall 没有走「holding → flare（憋不住）」路径")

    injected = [step for step in steps if "翻到聊天记录" in str(step.get("label") or "")]
    if not injected:
        failures.append("[H15] betrayal_recall 缺少回灌那一拍")
    else:
        dominant = injected[0].get("dominant") or {}
        if str(dominant.get("phase") or "") != "flare":
            failures.append("[H15] 回灌当拍主导片段不是 flare：%r" % (dominant,))

    evidence = [item for step in steps for item in (step.get("evidence") or [])
                if isinstance(item, dict)]
    if not evidence:
        failures.append("[H15] frame[\"evidence\"] 没有拿到可引用原话")
    texts = _scenario_input_texts(name)
    for item in evidence:
        source = str(item.get("source") or "")
        quote = str(item.get("quote") or "").strip()
        if source not in ("chat", "timeline"):
            failures.append("[H15] evidence 来源不是真实聊天 / 活动记录：%r" % (item,))
            continue
        if not quote or not any(quote in text or text in quote for text in texts):
            failures.append("[H15] evidence 原话在输入里找不到：%r" % (item,))

    print("[H15] betrayal_recall：翻到「今晚加班，晚点聊」→ mismatch + holding → "
          "flare；evidence %d 条均可追回输入：%s"
          % (len(evidence), "FAIL" if failures else "OK"))
    return failures


def _check_h16(name, steps):
    """H16：凌晨两点还在写代码 —— 看得到关心候选；授权关闭时 info.* 不出现。"""
    if name not in ("late_night_coding", "late_night_coding_noauth"):
        return []
    failures = []
    first = steps[0] if steps else {}
    inner = "；".join(first.get("inner") or [])
    if "为他着想：熬夜" not in inner:
        failures.append("[H16] %s 没有推断出「熬夜」：%r" % (name, first.get("inner")))
    if not any(str(src).startswith("heart:care:") for src in first.get("spec_sources") or []):
        failures.append("[H16] %s 没有关心候选（spec_sources=%r）"
                        % (name, first.get("spec_sources")))
    if "关心候选：speak.heart" not in inner:
        failures.append("[H16] %s 没有关心话候选：%r" % (name, first.get("inner")))
    if name == "late_night_coding":
        if not any(str(a).startswith("info.") for a in first.get("spec_actions") or []):
            failures.append("[H16] 授权开启时缺少 info.* 候选：%r"
                            % (first.get("spec_actions"),))
        if "do:info.window.list" not in (first.get("actions") or []):
            failures.append("[H16] 授权开启时 info.window.list 没有执行：%r"
                            % (first.get("actions"),))
    else:
        if any(str(a).startswith("info.") for a in first.get("spec_actions") or []):
            failures.append("[H16] 授权关闭时仍出现 info.* 候选：%r"
                            % (first.get("spec_actions"),))
        if any(":info." in str(a) for a in first.get("actions") or []):
            failures.append("[H16] 授权关闭时仍执行了 info.*：%r"
                            % (first.get("actions"),))
        if "关心候选：info." in inner:
            failures.append("[H16] 授权关闭时 inner 仍写着 info 关心候选")
    # 边沿触发：同一件事还在继续的下一拍不重复劝，也不重复出候选。
    if len(steps) > 1:
        second = steps[1]
        if second.get("spec_actions"):
            failures.append("[H16] %s 第二拍又出了关心候选：%r"
                            % (name, second.get("spec_actions")))
        if "已经记在心里" not in "；".join(second.get("inner") or []):
            failures.append("[H16] %s 第二拍没有「还在、已记心里」的记录" % name)
    print("[H16] %s：关心候选 %d 条，info.* %s，第二拍不重复：%s"
          % (name, len(first.get("spec_sources") or []),
             "有" if any(str(a).startswith("info.") for a in first.get("spec_actions") or [])
             else "无（授权关闭 / 未映射）",
             "FAIL" if failures else "OK"))
    return failures


def _check_h17(name, steps):
    """冷 war + 深夜：憋着、同一段冷战只破一次、和好后 afterthought 带出。"""
    if name != "cold_war_night":
        return []
    failures = []
    breaks = [(step["i"], src) for step in steps
              for src in step.get("spec_sources") or []
              if str(src).startswith("heart:care:break:")]
    if len(breaks) != 1:
        failures.append("[H17] 冷战里破防次数不是 1：%r" % (breaks,))
    else:
        first = steps[breaks[0][0]]
        held_before = any("冷着，先把关心记在心里：熬夜" in "；".join(step.get("inner") or [])
                          for step in steps[:breaks[0][0]])
        if not held_before:
            failures.append("[H17] 破防前没有「先把关心记在心里」的记录")
        if "破防：冷战里没忍住" not in "；".join(first.get("inner") or []):
            failures.append("[H17] 破防那一拍没有记下「没忍住」")
        coding = [step for step in steps
                  if "冷战凌晨" in str(step.get("label") or "")]
        if len(coding) == 2:
            second = coding[1]
            if any("break" in str(src) for src in second.get("spec_sources") or []):
                failures.append("[H17] 同一段冷战破了第二次：%r"
                                % (second.get("spec_sources"),))
            if "气还没消，不重复提" not in "；".join(second.get("inner") or []):
                failures.append("[H17] 第二次凌晨没有「还憋着」的记录")
        silent_ticks = [step for step in steps
                        if "不理你态" in str(step.get("label") or "")]
        if len(silent_ticks) != 1:
            failures.append("[H17] 缺少「不理你态」那一拍")
        for step in silent_ticks:
            leaked = [src for src in step.get("spec_sources") or []
                      if str(src).startswith("heart:care:break:")]
            if leaked:
                failures.append("[H17] 不理你态破了防：%r" % (leaked,))

    # 和好后：把剧本真实攒下的 care_held 交给一次「afterthought 拍到点」的补拍，
    # 关心应以「当时看到的事实」进参考、并标 said（台词仍由主人物模型自己说）。
    wanted = None
    for index, step in enumerate(SCENARIOS[name]):
        if "主人道歉" in str(step.get("label") or ""):
            wanted = index
            break
    if wanted is None:
        failures.append("[H17] cold_war_night 缺少和好那一拍")
        return failures
    now = START
    state = None
    frame = None
    for index, step in enumerate(SCENARIOS[name]):
        if step.get("at") is not None:
            now = float(step["at"])
        else:
            now += float(step.get("dt") or 0.0)
        result = choice_tick(state, step.get("perceptions") or {}, now=now)
        state = result.get("state")
        frame = result.get("heart_frame") or {}
        if index >= wanted:
            break
    heart = (state or {}).get("heart") or {}
    unsaid = [item for item in heart.get("care_held") or []
              if isinstance(item, dict) and item.get("said") is not True]
    if not unsaid:
        failures.append("[H17] 和好后 care_held 里没有还没说出口的关心")
        return failures
    episode_id = str(unsaid[0].get("episode_id") or "")
    due = now + 60.0
    heart["beats"] = [{
        "id": "afterthought:%s:1" % (episode_id or "unknown"),
        "shape_id": "afterthought",
        "behavior": {"id": "anger.soften", "family": "speak",
                     "describe": "嘴上还硬，语气已经软了一点",
                     "outward": True},
        "episode_id": episode_id, "synthetic": False, "due_at": due - 1.0,
        "index": 1, "total": 1,
        "instruction": shape_mod.SHAPES["afterthought"]["instruction"],
        "strength": 0.5, "reason": "刚才那句还没说完",
    }]
    result = choice_tick(state, {"at_computer": True, "gap_seconds": 600.0,
                                 "heart_beat_due": True, "events": []},
                         now=due)
    after = result.get("heart_frame") or {}
    beat_spec = next((spec for spec in after.get("specs") or []
                      if isinstance(spec, dict)
                      and str(spec.get("source") or "").startswith("heart:beat:")),
                     None)
    carried = []
    if beat_spec is None:
        failures.append("[H17] afterthought 拍没有生成补拍候选")
    else:
        if "想起之前看到的" not in str(beat_spec.get("reason") or ""):
            failures.append("[H17] 憋着的关心没有进 afterthought 的参考：%r"
                            % (beat_spec.get("reason"),))
        carried = ((beat_spec.get("heart") or {}).get("care") or {}).get("held") or []
        if not carried:
            failures.append("[H17] 带出时没有把 care_held 挂进补拍：%r" % (beat_spec,))
    if not any("和好后带出憋着的关心" in line for line in after.get("inner") or []):
        failures.append("[H17] afterthought 拍没有「和好后带出」的记录")
    # said 标记：带出当拍已写 said=True；这条需要此刻已不成立，按 H16 边沿规则
    # 同一拍被收拾掉，所以从补拍携带的清单 + inner 验证（单测直接看 state 的 said）。
    said = [item for item in (((result.get("state") or {}).get("heart") or {})
                              .get("care_held") or [])
            if isinstance(item, dict) and item.get("said") is True]
    print("[H17] cold_war_night：破防 %d 次，和好后 afterthought 带出 %d 条关心"
          "（state 里仍留着 %d 条 said）：%s"
          % (len(breaks), len(carried if beat_spec else []), len(said),
             "FAIL" if failures else "OK"))
    return failures


LAYER_CHECKS = {
    "H01": _check_h01,
    "H04": _check_h04,
    "H05": _check_h05,
    "H07": _check_h07,
    "H09": _check_h09,
    "H15": _check_h15,
    "H16": _check_h16,
    "H17": _check_h17,
}

# H18：与单个剧本无关、整轮只跑一次的层（原先散在 run_checks 里，统一登记，
# 这样「全层齐备」可以被下面的 LAYER_COVERAGE 结构化核对，而不是靠人记）。
GLOBAL_CHECKS = {
    "H05b": _check_h05_branches,
    "H08": lambda runs: _check_h08(),
    "H10": lambda runs: _check_h10(),
    "H11": _check_h11,
    "H12": lambda runs: _check_h12(),
}

# H01–H17 每一层在哪里被检查：值是该层对应的检查键。
# 空元组 = 离线剧本跑不了，由单测覆盖（写在这里是为了让缺口一眼可见）。
LAYER_COVERAGE = {
    "H01": ("H01",),
    "H02": (),                      # 宿主接线：test_heart_host_wiring.py
    "H03": (),                      # 性格参数：test_heart_traits.py / 配置重载
    "H04": ("H04",),
    "H05": ("H05", "H05b"),
    "H06": (),                      # 片段到心境：test_heart_mood_source.py
    "H07": ("H07",),
    "H08": ("H08",),
    "H09": ("H09",),
    "H10": ("H10",),
    "H11": ("H11",),
    "H12": ("H12",),
    "H13": (),                      # 陪伴联动：test_heart_companion.py
    "H14": (),                      # 心思流通道：test_heart_thoughts.py
    "H15": ("H15",),
    "H16": ("H16",),
    "H17": ("H17",),
}


def coverage_failures():
    """核对 H01–H17 是否每层都有登记，且登记的检查键真实存在。"""
    failures = []
    expected = {"H%02d" % i for i in range(1, 18)}
    missing = sorted(expected - set(LAYER_COVERAGE))
    extra = sorted(set(LAYER_COVERAGE) - expected)
    if missing:
        failures.append("[H18] LAYER_COVERAGE 缺少层：%s" % ", ".join(missing))
    if extra:
        failures.append("[H18] LAYER_COVERAGE 有未知层：%s" % ", ".join(extra))
    known = set(LAYER_CHECKS) | set(GLOBAL_CHECKS)
    referenced = set()
    for layer, keys in LAYER_COVERAGE.items():
        for key in keys:
            referenced.add(key)
            if key not in known:
                failures.append("[H18] %s 登记的检查 %s 不存在" % (layer, key))
    for key in sorted(known - referenced):
        failures.append("[H18] 检查 %s 已实现但没登记进 LAYER_COVERAGE" % key)
    return failures


def run_checks():
    runs = {name: run(name) for name in SCENARIOS}
    failures = coverage_failures()
    for name, steps in runs.items():
        for layer in sorted(LAYER_CHECKS):
            failures.extend(LAYER_CHECKS[layer](name, steps))
    for layer in sorted(GLOBAL_CHECKS):
        failures.extend(GLOBAL_CHECKS[layer](runs))
    return failures


def _print_steps(name, steps):
    print("== %s ==" % name)
    for step in steps:
        print("#%d %s" % (step["i"], step["label"]))
        print("   actions=%s" % (step["actions"] or "[]"))
        print("   dominant=%s behavior=%s shape=%s"
              % (step["dominant"], step["behavior"], step["shape"]))
        print("   inner=%s" % "；".join(step["inner"] or []))


def main(argv):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):  # 旧解释器 / 非文本流：照常打印
        pass

    args = [a for a in argv[1:] if not a.startswith("--")]
    want_assert = "--assert" in argv[1:]
    names = args or ["all"]

    if want_assert:
        failures = run_checks()
        for line in failures:
            print("[FAIL] %s" % line)
        if failures:
            print("共 %d 条失败" % len(failures))
            return 1
        print("PASS：%d 个剧本，%d 层单剧本断言 + %d 层全局断言（H01–H17 已登记）"
              % (len(SCENARIOS), len(LAYER_CHECKS), len(GLOBAL_CHECKS)))
        return 0

    for name in names:
        if name == "all":
            for key, steps in run("all").items():
                _print_steps(key, steps)
        elif name in SCENARIOS:
            _print_steps(name, run(name))
        else:
            print("未知剧本：%s（可选：all, %s）" % (name, ", ".join(SCENARIOS)))
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
