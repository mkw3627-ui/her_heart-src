# -*- coding: utf-8 -*-
"""冲突弧线（PLAN 5 H11 / DESIGN 5.1–5.3）。

替代「追问次数 → 情绪阶段」的硬映射：主人每次回应先分类，再按规则表改
``tension``（张力）/ ``momentum``（动量）/ ``pride``（面子）/ ``need``（需要被哄）。

结构（不是调参）：

- ``tension`` 0~1：这段冲突有多紧；
- ``momentum`` -1~1：正在升温还是降温，**有惯性** —— 新值 = 旧值与目标的加权，
  所以一句好话不会让刚满格的她瞬间熄火；但踩到生气点时动量不走惯性，直接翻到
  升温一侧（DESIGN 5.1 明写的机制）；
- ``pride`` 0~1：她多想先低头；越高越嘴硬（哄的效果打折）；
- ``need`` 0~1：需要被哄的程度。

纯函数：不读文件 / 时钟 / 全局随机；``now`` 由调用方给。判定能复用 ``judge``
的 L4 标签，但只读传入的 ``signals``，不自己去感知。
"""
from __future__ import annotations

from ..followup_ladder import (
    STAGE_ANGRY,
    STAGE_IMPATIENT,
    STAGE_PATIENCE,
    STAGE_SILENT,
    STAGE_WRONGED,
)
from ..judge import emotion_tags
from .schema import normalize_arc

# 八类回应（DESIGN 5.2）。顺序即判定优先级（先认「反击」，再认道歉 / 解释 / 哄）。
KINDS = (
    "sincere_apology",
    "perfunctory_apology",
    "explain_match",
    "explain_mismatch",
    "counterattack",
    "coax",
    "ignore",
    "deflect",
)

KIND_LABELS = {
    "sincere_apology": "真诚道歉",
    "perfunctory_apology": "敷衍道歉",
    "explain_match": "解释（对得上）",
    "explain_mismatch": "解释（对不上）",
    "counterattack": "反击",
    "coax": "哄 / 撒娇",
    "ignore": "不回",
    "deflect": "转移话题",
}

# 「进入不理你」的张力线（规则表：张力到这条线、片段还在憋 / 想、这一拍也选了沉默）。
SILENT_TENSION = 0.70
# 踩到生气点时动量直接翻到升温一侧的下限（机制：不走惯性加权）。
ANGER_REVERSAL_FLOOR = 0.6

# ── 判定用词表（集中一处，方便以后扩充；不是行为白名单）─────────────────
_ATTACK_PHRASES = (
    "你烦不烦", "烦不烦", "别烦我", "你别管", "别管我", "你管得着",
    "关你什么事", "无理取闹", "不讲理", "没完没了", "有完没完",
    "闭嘴", "滚开", "滚", "你才", "凭什么",
)
_APOLOGY_PHRASES = (
    "对不起", "抱歉", "我错了", "我不该", "是我不对", "怪我", "我的错",
    "原谅我", "我道歉", "我没考虑到",
)
_APOLOGY_CAUSES = (
    "不该", "因为", "当时", "其实", "骗", "瞒", "忘了", "忘记", "迟到",
    "说好", "答应", "没回", "没接", "没告诉", "没考虑", "忽略", "冷落",
)
_PERFUNCTORY_FILLERS = (
    "好啦好啦", "好啦", "行了行了", "行了", "好好好", "行行行",
    "知道了知道了", "知道了", "别闹了",
)
_EXPLAIN_PHRASES = (
    "因为", "当时", "其实", "只是", "我在", "我没", "我没", "不是你想",
    "看错", "误会", "本来", "说好", "刚才", "刚刚", "那会", "等编译",
    "看了", "两分钟",
)
_COAX_PHRASES = (
    "抱抱", "亲亲", "么么", "摸摸", "别生气", "不生气", "不气了", "别气了",
    "乖", "哄", "喜欢你", "爱你", "想你", "宝贝", "心疼", "我在呢", "别难过",
)
_ATTACK_LABELS = frozenset(("anger", "annoyance", "disapproval", "disgust"))

# 「踩到生气点」的说法（DESIGN 5.1：这时动量直接反转，不走惯性）。
# 注意：旧 choice 里的 ``signals.anger_point_hit`` 指的是「主人这句话在**回应**
# 她的生气点」（道歉 / 解释 / 服软），语义正好相反，不能拿来做反转信号。
_ANGER_POINT_PHRASES = (
    "随便你", "随你便", "你爱怎样", "爱怎样怎样", "你爱信不信", "我不在乎",
    "无所谓", "你活该", "行了吧", "算我错了", "我就这样", "受不了就",
    "不想过就", "分手", "你还有脸",
)

# ── 和好标记（H12）────────────────────────────────────────────────────
# 主人**明确**求和才整段收掉，不是普通哄（「宝宝别生气啦」仍按哄处理）。
# 只认真实发言：step [S2] 用 ``_arc_reply`` 取句，合成 / 测试输入进不到这里。
RECONCILE_PHRASES = (
    "别生气了好不好", "不生气了好不好", "不要生气了好不好",
    "别气了好不好", "我们和好吧", "我们和好", "和好吧",
    "原谅我好不好", "原谅我好吗", "我们别吵了", "别吵了", "不吵了",
)
# 和好是 arc 上的一个**状态标记**，不是第九类回应：``classify_reply`` 不会返回它，
# 但会写进 ``last_reply_kind``，让 soften 的转移条件知道「这次是真收场」。
RECONCILE_KIND = "reconcile"
# 动量下限 = 完全在降温；正面阈值是 1.0，这里取 schema 允许的最小值。
RECONCILE_MOMENTUM = -1.0


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _clamp(value, low, high):
    return max(low, min(high, value))


def _trait(traits, name):
    data = traits if isinstance(traits, dict) else {}
    return _clamp(_num(data.get(name), 0.5), 0.0, 1.0)


def _has(text, words):
    return any(word and word in text for word in words)


def _is_question(text):
    return ("？" in text or "?" in text or "吗" in text
            or "么" in text or "呢" in text)


def _labels_of(user_text, text):
    """优先用 signals 已经判好的 L4；没有就现场按同一张表判（纯函数）。"""
    raw = user_text.get("labels") if isinstance(user_text, dict) else None
    labels = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, dict):
                labels.append((str(item.get("label") or ""),
                               _num(item.get("intensity"), 0.0)))
    if labels:
        return labels
    tags = emotion_tags(text)
    return [(str(item.get("label") or ""), _num(item.get("intensity"), 0.0))
            for item in tags.get("labels") or [] if isinstance(item, dict)]


def hits_anger_point(user_text):
    """这句话有没有**踩到**她的生气点（挑衅、摆烂、翻脸）。

    和 ``classify_reply`` 分开：踩点不是一种回应类型，而是任何回应都可能附带的
    一层刺激；踩到时动量直接反转（见 ``update``）。
    """
    if isinstance(user_text, dict):
        text = str(user_text.get("text") or "")
    else:
        text = str(user_text or "")
    return bool(text) and _has(text, _ANGER_POINT_PHRASES)


def is_reconcile_text(user_text):
    """主人这句话是不是明确求和（H12；只认调用方筛过的真实发言）。"""
    if isinstance(user_text, dict):
        text = str(user_text.get("text") or "")
    else:
        text = str(user_text or "")
    return bool(text) and _has(text, RECONCILE_PHRASES)


def reconcile(arc, now):
    """和好（H12）：张力归零、动量置到下限，这段冲突到此为止。

    只改这两个量 —— 面子 / 需要被哄保持原样（她可以嘴硬一句，但不再升级）。
    ``opened_at`` 归零与 ``update`` 里「张力归零 + 动量降温 → 这次冲突算过去了」
    同一口径；片段本身由 ``episodes.reconcile_soften`` 转 softening。
    """
    before = normalize_arc(arc)
    now = max(0.0, _num(now, 0.0))
    return {
        "tension": 0.0,
        "momentum": RECONCILE_MOMENTUM,
        "pride": before["pride"],
        "need": before["need"],
        "last_reply_kind": RECONCILE_KIND,
        "updated_at": round(now, 3),
        "opened_at": 0.0,
    }


def describe_reconcile(before, after):
    """给 inner 看的一句：这次和好把四个量改成了什么。"""
    old = normalize_arc(before)
    new = normalize_arc(after)
    return ("和好：他主动求和 → 张力 %.2f→%.2f，动量 %+.2f→%+.2f（这次冲突算过去了，"
            "不再升级）"
            % (old["tension"], new["tension"],
               old["momentum"], new["momentum"]))


def classify_reply(user_text, signals=None):
    """把主人这一句归到八类之一（DESIGN 5.2）。

    ``user_text`` 可以是 signals.user_texts 里的一条（dict，带 text / labels），
    也可以直接是字符串；``signals`` 只用来读 ``evidence_match``。
    空文本 = ``ignore``（不回）。
    """
    sig = signals if isinstance(signals, dict) else {}
    if isinstance(user_text, dict):
        text = str(user_text.get("text") or "").strip()
    else:
        text = str(user_text or "").strip()
    if not text:
        return "ignore"

    evidence = str(sig.get("evidence_match") or "").strip().lower()
    labels = _labels_of(user_text, text)
    label_map = {name: intensity for name, intensity in labels if name}

    # 1. 明着反击（「你烦不烦」「别管我」）。
    if _has(text, _ATTACK_PHRASES):
        return "counterattack"

    # 2. 道歉：说得出具体做了什么才算真诚；短句 / 口头禅算敷衍。
    if _has(text, _APOLOGY_PHRASES) or label_map.get("remorse", 0.0) >= 0.5:
        specific = len(text) >= 10 and (
            _has(text, _APOLOGY_CAUSES) or len(text) >= 14)
        if _has(text, _PERFUNCTORY_FILLERS) and len(text) <= 8:
            specific = False
        return "sincere_apology" if specific else "perfunctory_apology"

    # 3. 解释：时间线对不上 → 升；对得上 / 没有反证 → 降。
    if evidence == "mismatch":
        return "explain_mismatch"
    if _has(text, _EXPLAIN_PHRASES):
        # 有时间线对上 → 降；没有时间线（none）也不硬判「对不上」，
        # 按「暂时没有反证」处理；真正的对不上走上面那一支。
        return "explain_match"

    # 4. 哄 / 撒娇（「别生气了」「抱抱」）。放在情绪标签之前：
    #    「别生气」本身会命中 anger 词，但那是哄，不是反击。
    if _has(text, _COAX_PHRASES) or label_map.get("love", 0.0) >= 0.5:
        return "coax"

    # 5. 带情绪的指责（无明面攻击词时，看 L4 + 第二人称 / 命令句）。
    if not _is_question(text):
        hot = max((label_map.get(name, 0.0) for name in _ATTACK_LABELS),
                  default=0.0)
        if hot >= 0.5 and ("你" in text or _has(text, ("滚", "闭嘴", "别"))):
            return "counterattack"

    # 6. 其余有内容的回应 = 转移话题。
    return "deflect"


# ── 更新规则表（DESIGN 5.2；数值是机制的一部分，不随运行调）────────────
_RULES = {
    # tension 增量 / momentum 目标 / 惯性权重（目标占多少）/ pride / need
    "sincere_apology": {"tension": -0.30, "momentum": -0.60,
                        "weight": 0.75, "pride": -0.04, "need": -0.06},
    "perfunctory_apology": {"tension": -0.06, "momentum": 0.10,
                            "weight": 0.45, "pride": 0.03, "need": 0.03},
    "explain_match": {"tension": -0.18, "momentum": -0.32,
                      "weight": 0.60, "pride": 0.00, "need": -0.04},
    "explain_mismatch": {"tension": 0.20, "momentum": 0.42,
                         "weight": 0.60, "pride": 0.04, "need": 0.06},
    "counterattack": {"tension": 0.28, "momentum": 0.62,
                      "weight": 0.70, "pride": 0.08, "need": 0.10},
    "coax": {"tension": -0.12, "momentum": -0.20,
             "weight": 0.50, "pride": 0.00, "need": -0.08},
    "ignore": {"tension": 0.02, "momentum": 0.06,
               "weight": 0.20, "pride": 0.01, "need": 0.02},
    "deflect": {"tension": 0.05, "momentum": 0.08,
                "weight": 0.35, "pride": 0.00, "need": 0.01},
}


def _tension_delta(kind, rule, traits):
    delta = float(rule["tension"])
    if kind == "sincere_apology":
        # 记仇越重，道歉越难一次到位。
        delta *= 1.35 - 0.7 * _trait(traits, "grudge")
    elif kind == "perfunctory_apology":
        # 安全感越低（越敏感），敷衍越会被当成不重视 → 小降甚至反升。
        delta += (0.5 - _trait(traits, "security")) * 0.24
    elif kind == "counterattack":
        delta *= 0.8 + 0.4 * _trait(traits, "expressive")
    elif kind == "coax":
        # 面子高 → 表面不接，张力只降一点点。
        delta *= 1.0 - 0.5 * _trait(traits, "pride")
    elif kind == "ignore":
        delta *= 0.7 + 0.6 * _trait(traits, "grudge")
    elif kind == "deflect" and _trait(traits, "pride") >= 0.5:
        # 顺势下台阶：嘴硬的人也会借岔开话题收一点。
        delta = -0.04
    return delta


def _momentum_target(kind, rule, traits):
    target = float(rule["momentum"])
    if kind == "sincere_apology":
        target *= 1.3 - 0.6 * _trait(traits, "grudge")
    elif kind == "counterattack":
        target *= 0.85 + 0.3 * _trait(traits, "expressive")
    elif kind == "coax":
        target *= 1.0 - 0.5 * _trait(traits, "pride")
    elif kind == "ignore":
        target *= 0.7 + 0.6 * _trait(traits, "grudge")
    elif kind == "deflect" and _trait(traits, "pride") >= 0.5:
        target = -0.06
    return target


def update(arc, kind, traits, now, *, anger_point_hit=False):
    """按回应类型更新冲突弧线，返回新的 arc（不改入参）。

    momentum 有惯性：新值 = 旧值 × (1 − 权重) + 目标 × 权重。
    ``anger_point_hit`` 为真时跳过惯性 —— 踩到生气点直接翻到升温一侧
    （这是机制，不是可调参数）。
    """
    kind = kind if kind in KINDS else "deflect"
    rule = _RULES[kind]
    before = normalize_arc(arc)
    now = max(0.0, _num(now, 0.0))

    tension = _clamp(before["tension"] + _tension_delta(kind, rule, traits), 0.0, 1.0)
    target = _momentum_target(kind, rule, traits)
    if anger_point_hit:
        momentum = _clamp(max(ANGER_REVERSAL_FLOOR, -before["momentum"]), -1.0, 1.0)
    else:
        weight = _clamp(_num(rule.get("weight"), 0.0), 0.0, 1.0)
        momentum = _clamp(before["momentum"] * (1.0 - weight) + target * weight,
                          -1.0, 1.0)
    pride = _clamp(before["pride"] + _num(rule.get("pride"), 0.0), 0.0, 1.0)
    need = _clamp(before["need"] + _num(rule.get("need"), 0.0), 0.0, 1.0)

    opened = before["opened_at"]
    if tension <= 0.0 and momentum <= 0.0:
        opened = 0.0        # 张力归零、动量也在降温 → 这次冲突算过去了
    elif opened <= 0.0 and tension > 0.0:
        opened = now        # 第一次抬头：记下这段弧线从什么时候开始

    return {
        "tension": round(tension, 4),
        "momentum": round(momentum, 4),
        "pride": round(pride, 4),
        "need": round(need, 4),
        "last_reply_kind": kind,
        "updated_at": round(now, 3),
        "opened_at": round(opened, 3),
    }


def is_open(arc):
    """这段冲突还在不在（张力有余温，或动量还在升温）。"""
    data = normalize_arc(arc)
    return data["tension"] >= 0.02 or data["momentum"] >= 0.05


def stage_name(arc):
    """arc 给出的情绪阶段名（沿用阶梯的五个名字，便于旧状态 / 面板对照）。"""
    tension = normalize_arc(arc)["tension"]
    if tension >= 0.75:
        return STAGE_SILENT
    if tension >= 0.55:
        return STAGE_WRONGED
    if tension >= 0.35:
        return STAGE_ANGRY
    if tension >= 0.15:
        return STAGE_IMPATIENT
    return STAGE_PATIENCE


def should_stay_silent(arc, dominant, behavior):
    """「不理你」的结构条件（H11 替代「次数到顶 + 好感见底」）。

    三条同时成立才进入：张力高、主导片段还在 holding / ruminating（憋着或反复想）、
    这一拍选的行为本身就是 silence 家族。
    """
    tension = normalize_arc(arc)["tension"]
    if tension < SILENT_TENSION:
        return False
    dom = dominant if isinstance(dominant, dict) else {}
    if str(dom.get("phase") or "") not in ("holding", "ruminating"):
        return False
    beh = behavior if isinstance(behavior, dict) else {}
    return str(beh.get("family") or "") == "silence"


def describe_change(before, after, kind):
    """给 inner 看的一句：哪一类回应、四项状态各变了多少。"""
    old = normalize_arc(before)
    new = normalize_arc(after)
    return ("回应评估：%s → 张力 %.2f→%.2f，动量 %+.2f→%+.2f，面子 %.2f→%.2f，"
            "需要被哄 %.2f→%.2f"
            % (KIND_LABELS.get(kind, kind),
               old["tension"], new["tension"], old["momentum"], new["momentum"],
               old["pride"], new["pride"], old["need"], new["need"]))
