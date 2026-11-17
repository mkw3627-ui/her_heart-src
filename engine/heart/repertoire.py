# -*- coding: utf-8 -*-
"""行为谱（PLAN 5 H07）：同一段情绪，在不同阶段会长出不同的样子。

设计文档第 4 节：生气不是只有「质问」一种，开心也不是只有「黏人」一种。本表按
``(emotion, phase)`` 给出这一拍**可能**做出的行为，再由 ``pick`` 按强度、性格与
种子随机抽一条。三条家族：

- ``speak``：想开口说一句（``outward=True``，出口层转成 ``speak.heart``）；
- ``quiet``：只在心里做点什么（暗地，出口层转成 ``mood.heart``，只记账）；
- ``silence``：这一拍选择**不说**（不产生候选，只把 ``suppress_initiative`` 立起来）。

纯函数：不读文件 / 时钟 / 全局随机；随机一律由调用方传入 ``rng_for`` 的实例。

抽样温度由清醒度（mood 的 arousal）调制：越激动，行为越难预测（温度高 → 分布更平）；
越平静，越偏向权重最高的那条（温度低 → 分布更尖）。这是「像人」的结构，不是冷却。
"""
from __future__ import annotations

import math

from . import traits as traits_mod
from .schema import EMOTIONS, PHASES

FAMILIES = ("speak", "quiet", "silence")
# Behavior 对外的七个字段（PLAN 5 H07 的字段表，顺序固定，便于审计）。
_FIELDS = ("id", "family", "describe", "outward", "base", "trait", "needs")

# 温度：arousal 0 → 0.5（更笃定），arousal 1 → 1.8（更冲动 / 更不可预测）。
TEMP_AT_CALM = 0.5
TEMP_AT_AGITATED = 1.8

# 效果学习（H08）：主人一条没有情绪色彩的回复，靠「回得多快」判好坏。分界取
# 一个决策周期（与引擎的 60 秒一拍同值）；这是「回复速度」的结构定义，不是冷却，
# 也不参与抽样温度 / 提交阈值 / 任何调参。
FAST_REPLY_S = 60.0

_NEEDS = ("user_active", "at_computer", "owner_awake",
          "evidence", "probe_test", "outpour", "quote")


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def _b(emotion, bid, family, describe, base, *, trait=None, needs=(), phases=()):
    """一条行为的完整定义（emotion / phases 只用于建表，不进入 REPERTOIRE 的值）。"""
    if family not in FAMILIES:
        raise ValueError("未知行为家族：%s" % (family,))
    return {
        "emotion": emotion,
        "id": bid,
        "family": family,
        "describe": describe,
        "outward": family == "speak",
        "base": round(float(base), 4),
        "trait": tuple(trait) if trait else None,
        "needs": tuple(needs),
        "phases": tuple(phases) if phases else PHASES,
    }


# ── 内容表（DESIGN 第 4 节）────────────────────────────────────────────
# 每条：emotion, id, family, describe（给主人物模型看的行为描述）, base（相对权重）,
# trait=(性格名, 权重)（0.5 为中性，向两端最多 ±权重）,
# needs=（不满足就不进抽样池）, phases=（只在哪些阶段出现；空=全部阶段）。
_SPECS = (
    # 开心：黏人 / 分享 / 想为你做点事 / 计划 / 安静享受 / 要夸
    _b("joy", "joy.cling", "speak", "凑过去黏着你说些没什么用的小事", 0.55,
       trait=("clingy", 0.45), needs=("user_active",),
       phases=("spark", "flare", "softening")),
    _b("joy", "joy.share", "speak", "急着把刚才遇到的好事讲给你听", 0.60,
       trait=("expressive", 0.35), needs=("user_active",),
       phases=("spark", "flare", "softening")),
    _b("joy", "joy.do_for_him", "speak", "想为你做点小事，问问你要不要", 0.45,
       trait=("clingy", 0.25), needs=("user_active",),
       phases=("spark", "flare", "holding", "softening")),
    _b("joy", "joy.want_praise", "speak", "绕着弯儿想要你夸一句", 0.35,
       trait=("pride", 0.40), needs=("user_active",),
       phases=("spark", "flare", "softening")),
    _b("joy", "joy.plan", "quiet", "心里悄悄排着和你有关的小计划", 0.40,
       phases=("holding", "ruminating")),
    _b("joy", "joy.savor", "quiet", "什么都不说，自己安静地享受一会儿这份好心情", 0.45,
       phases=("holding", "aftertaste")),
    _b("joy", "joy.quiet_smile", "quiet", "想起刚才的事，自己笑了一下", 0.35,
       phases=("aftertaste",)),
    # 主人安静下来、没人接话时的落点：心里还热乎着，但不必说出口。
    _b("joy", "joy.hum", "quiet", "心里还热乎着，自己哼着刚才那点开心", 0.30,
       phases=("spark", "flare")),

    # 难过：沉默 / 单字 / 自言自语 / 很轻一句 / 求安抚 / 假装没事
    _b("sadness", "sad.silence", "silence", "不想说话，只想安静待着", 0.50,
       phases=("spark", "flare", "holding", "ruminating")),
    _b("sadness", "sad.single_word", "speak", "只回一两个字，话很短", 0.35,
       needs=("user_active",), phases=("spark", "flare", "holding")),
    _b("sadness", "sad.monologue", "speak", "低声自言自语似的，说一小段心里话", 0.35,
       trait=("expressive", 0.45), needs=("outpour",),
       phases=("holding", "ruminating")),
    _b("sadness", "sad.soft_sentence", "speak", "很轻地说一句，声音低下去", 0.40,
       trait=("expressive", -0.20), needs=("user_active",),
       phases=("holding", "softening")),
    _b("sadness", "sad.seek_comfort", "speak", "想找你靠一靠，问你还在不在", 0.40,
       trait=("clingy", 0.40), needs=("user_active",), phases=("softening",)),
    _b("sadness", "sad.pretend_fine", "speak", "嘴上说没事，其实听得出不太对", 0.35,
       trait=("pride", 0.45), needs=("user_active",),
       phases=("flare", "holding", "softening")),
    _b("sadness", "sad.quiet", "quiet", "把难过收在心里，自己缓一缓", 0.35,
       phases=("holding", "ruminating", "softening", "aftertaste")),
    _b("sadness", "sad.aftertaste", "silence", "安静下来，只剩一点淡淡的低落", 0.35,
       phases=("aftertaste",)),

    # 生气：质问 / 冷处理 / 翻旧账 / 摆证据 / 阴阳怪气 / 憋着 / 试探
    _b("anger", "anger.question", "speak", "压着火问你到底怎么回事", 0.50,
       needs=("user_active",), phases=("spark", "flare")),
    _b("anger", "anger.cold_treatment", "silence", "冷处理，不看你也不接话", 0.45,
       trait=("pride", 0.35), phases=("flare", "holding")),
    _b("anger", "anger.old_grievances", "speak", "翻出以前那笔旧账", 0.35,
       trait=("grudge", 0.45), needs=("quote",),
       phases=("holding", "ruminating")),
    _b("anger", "anger.evidence", "speak", "把手上对不上的地方一条条摆出来", 0.40,
       needs=("evidence",), phases=("holding", "ruminating")),
    _b("anger", "anger.passive_aggressive", "speak", "阴阳怪气地回一句", 0.35,
       trait=("expressive", 0.30), needs=("user_active",),
       phases=("flare", "holding")),
    _b("anger", "anger.hold_back", "silence", "把话咽回去，憋着不说", 0.35,
       trait=("pride", 0.40), phases=("spark", "flare", "holding")),
    _b("anger", "anger.probe_test", "speak", "话里带刺地试探你一句", 0.30,
       trait=("security", -0.30), needs=("probe_test", "user_active"),
       phases=("flare", "ruminating")),
    _b("anger", "anger.soften", "speak", "嘴上还硬，语气已经软了一点", 0.40,
       trait=("pride", -0.20), needs=("user_active",),
       phases=("softening", "aftertaste")),
    _b("anger", "anger.quiet_ruminate", "quiet", "一个人把这件事翻来覆去地想", 0.35,
       phases=("holding", "ruminating")),
    _b("anger", "anger.aftertaste", "silence", "懒得再说，冷下来", 0.30,
       phases=("aftertaste",)),

    # 想念：找借口 / 翻聊天 / 等
    _b("longing", "long.find_excuse", "speak", "找个借口先开口，其实只是想听你应一声", 0.50,
       trait=("clingy", 0.40), needs=("user_active",),
       phases=("spark", "flare", "softening")),
    _b("longing", "long.scroll_chat", "quiet", "翻你们的聊天记录，一条条往上滑", 0.45,
       phases=("holding", "ruminating")),
    _b("longing", "long.wait", "silence", "什么也不做，就等着你回来", 0.40,
       phases=("spark", "holding", "ruminating", "aftertaste")),
    _b("longing", "long.quiet_thought", "quiet", "心里想着你，没出声", 0.35,
       phases=("flare", "aftertaste")),

    # 委屈：沉默 / 短句 / 说一句难受 / 求安抚 / 假装没事
    _b("hurt", "hurt.silence", "silence", "受了委屈，不想开口", 0.50,
       phases=("spark", "flare", "holding")),
    _b("hurt", "hurt.short", "speak", "把话缩到最短，多一个字都不想说", 0.35,
       needs=("user_active",), phases=("flare", "holding")),
    _b("hurt", "hurt.complain", "speak", "忍不住说一句你刚才那样让我难受", 0.45,
       trait=("expressive", 0.35), needs=("user_active",),
       phases=("spark", "flare", "softening")),
    _b("hurt", "hurt.seek_comfort", "speak", "想听你说一句软话", 0.40,
       trait=("clingy", 0.40), needs=("user_active",), phases=("softening",)),
    _b("hurt", "hurt.pretend_fine", "speak", "嘴上说没事，心里还没过去", 0.35,
       trait=("pride", 0.45), needs=("user_active",),
       phases=("holding", "softening")),
    _b("hurt", "hurt.quiet", "quiet", "自己把委屈咽下去", 0.35,
       phases=("holding", "ruminating", "aftertaste")),

    # 吃醋：试探 / 黏紧 / 冷下来 / 自己酸
    _b("jealousy", "jealous.probe", "speak", "拐着弯问起你刚才提到的那个人", 0.45,
       trait=("security", -0.35), needs=("user_active",),
       phases=("spark", "flare", "ruminating")),
    _b("jealousy", "jealous.cling", "speak", "突然黏得更紧，想把你拉回来", 0.40,
       trait=("clingy", 0.45), needs=("user_active",),
       phases=("flare", "softening")),
    _b("jealousy", "jealous.cold", "silence", "心里不痛快，先不接话", 0.35,
       trait=("pride", 0.30), phases=("flare", "holding")),
    _b("jealousy", "jealous.quiet", "quiet", "自己酸了一会儿", 0.35,
       phases=("spark", "holding", "ruminating", "softening", "aftertaste")),

    # 担心：问一句 / 心里惦记 / 守着
    _b("worry", "worry.ask", "speak", "问你一句是不是还好", 0.50,
       trait=("clingy", 0.30), needs=("user_active",),
       phases=("spark", "flare", "softening")),
    _b("worry", "worry.quiet", "quiet", "心里惦记着，时不时看你一眼", 0.40,
       phases=("spark", "flare", "holding", "ruminating", "softening")),
    _b("worry", "worry.wait", "silence", "不出声，只安静守着", 0.30,
       phases=("holding", "ruminating", "aftertaste")),
)

# id → 对外 Behavior（PLAN 5 H07 的七个字段，不多不少）。
BEHAVIORS = {
    spec["id"]: {key: spec[key] for key in _FIELDS}
    for spec in _SPECS
}

# (emotion, phase) → 这一拍可抽的行为列表（空列表 = 这一段情绪在这个阶段没有动作）。
REPERTOIRE = {
    (emotion, phase): [
        BEHAVIORS[spec["id"]] for spec in _SPECS
        if spec["emotion"] == emotion and phase in spec["phases"]
    ]
    for emotion in EMOTIONS for phase in PHASES
}


def _need_ok(name, heart, frame, signals, traits, tier):
    """一条 need 是否满足；未知 need 一律不满足（宁可不做，也不乱做）。"""
    sig = signals if isinstance(signals, dict) else {}
    frame = frame if isinstance(frame, dict) else {}
    if name == "user_active":
        return bool(sig.get("user_active"))
    if name == "at_computer":
        return bool(sig.get("at_computer", True))
    if name == "owner_awake":
        return str(sig.get("owner_state") or "") != "sleeping"
    if name == "evidence":
        return (bool(frame.get("evidence"))
                and traits_mod.allows(tier, "evidence"))
    if name == "probe_test":
        return traits_mod.allows(tier, "probe_test")
    if name == "outpour":
        return traits_mod.allows(tier, "outpour")
    if name == "quote":
        return traits_mod.allows(tier, "quote")
    return False


def _trait_factor(behavior, traits):
    """性格调制：0.5 为中性；(trait - 0.5) * 2 把 0~1 映射到 -1~1，再乘权重。"""
    pair = behavior.get("trait")
    if not pair:
        return 1.0
    name, weight = pair
    value = _clamp(_num((traits or {}).get(name), 0.5))
    return max(0.05, 1.0 + float(weight) * (value - 0.5) * 2.0)


def temperature(arousal):
    """清醒度 → 抽样温度：越激动越平（更难猜），越平静越尖（更顺着性子）。"""
    return TEMP_AT_CALM + (TEMP_AT_AGITATED - TEMP_AT_CALM) * _clamp(
        _num(arousal, 0.5))


def ledger_factor(heart, behavior_id):
    """行为账本 → 权重因子（H08 设计公式：``sqrt((ok+1)/(bad+1))``，封顶 2）。

    没记过账 = 1.0（既不奖励也不惩罚）；只封上限，不下调下限 —— 主人越不喜欢的
    行为权重可以一直变小，但永远留在池子里（不给它「判死刑」，也不加冷却）。
    """
    ledger = heart.get("behavior_ledger") if isinstance(heart, dict) else None
    stats = ledger.get(str(behavior_id)) if isinstance(ledger, dict) else None
    if not isinstance(stats, dict):
        return 1.0
    ok = max(int(_num(stats.get("ok"), 0)), 0)
    bad = max(int(_num(stats.get("bad"), 0)), 0)
    return min(2.0, math.sqrt((ok + 1.0) / (bad + 1.0)))


def candidates(heart, frame, signals, traits):
    """这一拍所有满足前置的行为（``(behavior, weight)``），供 ``pick`` / 自检用。

    权重 = 基础权重 × 性格调制 × 强度调制 × 账本因子（H08）。
    """
    if not isinstance(frame, dict):
        return []
    dominant = frame.get("dominant")
    if not isinstance(dominant, dict):
        return []
    key = (str(dominant.get("emotion") or ""), str(dominant.get("phase") or ""))
    pool = REPERTOIRE.get(key) or []
    tier = str(frame.get("tier") or "real")
    intensity = _clamp(_num(dominant.get("intensity"), 0.0))
    out = []
    for behavior in pool:
        if any(not _need_ok(need, heart, frame, signals, traits, tier)
               for need in behavior.get("needs") or ()):
            continue
        weight = (float(behavior.get("base") or 0.0)
                  * _trait_factor(behavior, traits)
                  * (0.5 + 0.5 * intensity)
                  * ledger_factor(heart, behavior.get("id")))
        if weight > 0:
            out.append((behavior, weight))
    return out


def _arousal(signals):
    mood = signals.get("mood") if isinstance(signals, dict) else None
    if isinstance(mood, (list, tuple)) and len(mood) >= 2:
        return _num(mood[1], 0.5)
    return 0.5


def _probabilities(pool, arousal):
    """候选池 → 经温度整形后的 ``(behavior, p)``；``p`` 之和为 1（全零时全 0）。"""
    temp = temperature(arousal)
    # 先按最大值归一，避免 base 很小时 1/T 次幂下溢；相对比例不变。
    top = max(weight for _, weight in pool)
    weights = [(weight / top) ** (1.0 / temp) if top > 0 else 0.0
               for _, weight in pool]
    total = sum(weights)
    if not total:
        return [(behavior, 0.0) for behavior, _ in pool]
    return [(behavior, weight / total)
            for (behavior, _), weight in zip(pool, weights)]


def pick(heart, frame, signals, traits, rng):
    """按 ``(emotion, phase)`` 的行为池抽一条 Behavior；没有可选行为返回 ``None``。

    ``rng`` 由调用方用 ``rng_for(now, "repertoire")`` 建好（同拍同种必同结果）。
    ``heart`` 只用来读 ``behavior_ledger``（H08）：主人对同一行为的反应越好，
    越容易被再次选中；配方是设计文档定的 ``sqrt((ok+1)/(bad+1))``，封顶 2。
    """
    pool = candidates(heart, frame, signals, traits)
    if not pool:
        return None
    rows = _probabilities(pool, _arousal(signals))
    if not any(p for _, p in rows):
        return pool[0][0]
    return rng.choices([behavior for behavior, _ in rows],
                       weights=[p for _, p in rows], k=1)[0]


def probability(heart, frame, signals, traits, behavior_id):
    """某条行为在这一拍被抽中的概率（与 ``pick`` 同一套权重 / 温度；H08 自检用）。"""
    pool = candidates(heart, frame, signals, traits)
    if not pool:
        return 0.0
    for behavior, p in _probabilities(pool, _arousal(signals)):
        if behavior.get("id") == behavior_id:
            return p
    return 0.0


def judge_last_behavior(heart, signals, now):
    """[S6] 主人对上一次行为的第一反应 → ``behavior_ledger``（H08）。

    只认 ``last_behavior`` 之后主人**第一条真实发言**（``reply_after_behavior``
    已经挡掉探针 / 合成 / 注入）；行为账本只记 ok/bad 与 ``last_at``，不写台词。
    判完给 ``last_behavior`` 打 ``judged=True``：同一条行为只记一次账。返回判词
    （供 inner 记账），没有可判的东西返回 ``None``。

    ok / bad 规则（计划原文：L4 正负 + 回复速度）：
    - 回复有明确情绪色彩 → 正 → ok，负 → bad；
    - 没有情绪色彩（neutral）→ 一个决策周期内回话算 ok，回得慢算 bad；
    - 连回复时间都不知道（两边缺 ts）→ 不判，绝不用猜的。
    """
    if not isinstance(heart, dict):
        return None
    last = heart.get("last_behavior")
    if not isinstance(last, dict) or not str(last.get("id") or ""):
        return None
    if last.get("synthetic"):
        # 合成来源的行为主人根本没看见（[S11] 永不出声），不能拿真人的回复给它记账。
        return None
    if last.get("judged"):
        return None
    reply = signals.get("reply_after_behavior") if isinstance(signals, dict) else None
    if not isinstance(reply, dict):
        return None

    polarity = _num(reply.get("polarity"), 0.0)
    delay = reply.get("delay_s")
    if polarity > 0:
        verdict, reason = "ok", "语气偏暖"
    elif polarity < 0:
        verdict, reason = "bad", "语气偏冷"
    elif delay is None:
        return None
    elif float(delay) <= FAST_REPLY_S:
        verdict, reason = "ok", "回得快"
    else:
        verdict, reason = "bad", "回得慢"

    behavior_id = str(last.get("id") or "")
    ledger = heart.get("behavior_ledger")
    if not isinstance(ledger, dict):
        ledger = {}
    stats = ledger.get(behavior_id) if isinstance(ledger.get(behavior_id), dict) else {}
    ok = max(int(_num(stats.get("ok"), 0)), 0)
    bad = max(int(_num(stats.get("bad"), 0)), 0)
    if verdict == "ok":
        ok += 1
    else:
        bad += 1
    ledger[behavior_id] = {"ok": ok, "bad": bad,
                           "last_at": round(_num(now, 0.0), 3)}
    heart["behavior_ledger"] = ledger
    last["judged"] = True
    return {
        "id": behavior_id,
        "verdict": verdict,
        "reason": reason,
        "ok": ok,
        "bad": bad,
        "delay_s": delay,
        "polarity": round(polarity, 3),
    }
