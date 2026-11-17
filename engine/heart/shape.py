# -*- coding: utf-8 -*-
"""话语形态（PLAN 5 H09 单拍 / H10 多拍）：同一句话，长短与停顿也可以不一样。

行为谱回答「这一拍想做什么」，形态回答「这句话长什么样子」：只描述长短、停顿、
语气形状，**不是台词**。七种单拍形态：

- ``silent``：这一拍把话咽回去（等价沉默，不产生明面候选）；
- ``mono``：极短一句，声音收着；
- ``short``：一句话说完；
- ``outpour``：话比平时多，连着说几句（需要强度档允许 ``outpour``）；
- ``trail``：话说一半停住 / 尾音拖下去，留白；
- ``quote``：引主人以前的原话（需要 ``frame["evidence"]`` + 强度档允许 ``quote``）；
- ``evidence``：一条条把对不上的地方摆出来（需要 ``frame["evidence"]`` + 强度档允许 ``evidence``）。

H10 再补三种「多拍」形态（第一拍照常出，后续拍写进 ``heart["beats"]``，到点再说）：

- ``burst``：连着说 2~4 拍，一句一停（需要强度档允许 ``outpour``）；
- ``retract``：2 拍，先说一句，隔一会儿又收回；
- ``afterthought``：1 拍，但延后到下一个话题空档才补一句。

多拍形态的 ``schedule`` 只描述「几拍、隔多久」（模拟打字 / 停顿间隔），
``beat_plan`` 用调用方传入的 ``rng`` 排出各拍到点时间；不读时钟、不用全局随机。

规则表按 ``(behavior.id, phase)`` 给出候选顺序，再由性格与阶段调制权重、按传入的
``rng`` 抽一条。``quote / evidence`` 没有可用原话时自动降级成 ``short`` 并说明原因；
H15 起 ``frame["evidence"]`` 由心思回灌填入（``{"quote","ts","source"}``），这两类
形态从此有真实材料可用，空的时候仍走原来的降级。

纯函数：不读文件 / 时钟 / 全局随机；随机一律由调用方传入 ``rng_for`` 的实例。
"""
from __future__ import annotations

from . import traits as traits_mod
from .schema import PHASES

# 形态表（PLAN 5 H09 的字段，顺序固定，便于审计）。
SHAPES = {
    "silent": {
        "id": "silent", "beats": 1,
        "instruction": "这一拍把话咽回去：不开口，最多留一个很轻的停顿。",
        "needs": (),
    },
    "mono": {
        "id": "mono", "beats": 1,
        "instruction": "只说一小句，短到不能再短；声音收着，句尾不要拖长。",
        "needs": (),
    },
    "short": {
        "id": "short", "beats": 1,
        "instruction": "一句话说完，平常的语气和停顿，不解释、不补充。",
        "needs": (),
    },
    "outpour": {
        "id": "outpour", "beats": 1,
        "instruction": "话比平时多：连着说两三句，把压着的部分也带出来，语速略快。",
        "needs": ("outpour",),
    },
    "trail": {
        "id": "trail", "beats": 1,
        "instruction": "话说一半停住，尾音低下去；留白比说满更像真的。",
        "needs": (),
    },
    "quote": {
        "id": "quote", "beats": 1,
        "instruction": "引一句主人以前的原话，再接着说自己的感受；只引真的记录，不编。",
        "needs": ("quote", "evidence"),
    },
    "evidence": {
        "id": "evidence", "beats": 1,
        "instruction": "一条一条把对不上的地方摆出来，语气平，不喊；每条都要有出处。",
        "needs": ("evidence",),
    },
    # ── H10 多拍形态 ──────────────────────────────────────────────────
    # schedule 只给「几拍 / 隔多久」；第一拍照常这一拍出，其余拍由 step 写进
    # heart["beats"]，宿主节拍泵到点再喊一次。
    "burst": {
        "id": "burst", "beats": 3,
        "instruction": "先把最想说的那句说出来，停一下；后面还有没说完的，到点再补。",
        "needs": ("outpour",),
        "schedule": {"min_beats": 2, "max_beats": 4, "gap_s": (6.0, 14.0)},
    },
    "retract": {
        "id": "retract", "beats": 2,
        "instruction": "先说一句，语气别太满；说完会有点后悔，后面那拍要收回来。",
        "needs": (),
        "schedule": {"min_beats": 2, "max_beats": 2, "gap_s": (10.0, 22.0)},
    },
    "afterthought": {
        "id": "afterthought", "beats": 1,
        "instruction": "这一拍先不说；等话题停下来，再像忽然想起一样轻轻补一句。",
        "needs": (),
        "schedule": {"min_beats": 1, "max_beats": 1, "delay_s": (45.0, 120.0),
                     "defer_first": True},
    },
}

# (behavior.id, phase) 规则表：候选顺序 = 先验偏好，越靠前越常见。
_BASE_RULES = {
    "joy.cling": ("mono", "trail", "short"),
    "joy.share": ("short", "burst", "outpour", "mono"),
    "joy.do_for_him": ("short", "mono"),
    "joy.want_praise": ("trail", "mono", "short"),

    "sad.single_word": ("mono",),
    "sad.monologue": ("outpour", "trail", "burst", "short"),
    "sad.soft_sentence": ("trail", "mono", "short"),
    "sad.seek_comfort": ("trail", "short", "mono", "afterthought"),
    "sad.pretend_fine": ("mono", "silent", "retract", "short"),

    "anger.question": ("short", "mono", "outpour"),
    "anger.old_grievances": ("quote", "short", "outpour", "afterthought"),
    "anger.evidence": ("evidence", "quote", "short"),
    "anger.passive_aggressive": ("mono", "trail", "retract", "short"),
    "anger.probe_test": ("trail", "mono", "silent"),
    "anger.soften": ("trail", "short", "mono"),

    "long.find_excuse": ("trail", "retract", "short", "silent"),

    "hurt.short": ("mono",),
    "hurt.complain": ("short", "outpour", "trail"),
    "hurt.seek_comfort": ("trail", "mono", "short"),
    "hurt.pretend_fine": ("mono", "silent", "retract", "short"),

    "jealous.probe": ("trail", "short", "mono", "afterthought"),
    "jealous.cling": ("trail", "short"),

    "worry.ask": ("short", "mono", "trail"),
}
_DEFAULT_RULE = ("short", "mono", "trail")

# 阶段调制：同一行为在冲动 / 反刍 / 收尾时的样子不同。
_PHASE_BIAS = {
    "spark": {"mono": 1.2, "short": 1.1, "trail": 1.0, "outpour": 0.8, "silent": 0.9,
              "burst": 0.9, "retract": 0.8, "afterthought": 0.8},
    "flare": {"short": 1.2, "outpour": 1.4, "trail": 1.0, "mono": 0.8, "silent": 0.6,
              "burst": 1.3, "retract": 0.7, "afterthought": 0.7},
    "holding": {"mono": 1.2, "short": 1.0, "trail": 1.1, "silent": 1.1,
                "burst": 0.9, "retract": 1.1, "afterthought": 1.0},
    "ruminating": {"trail": 1.4, "mono": 1.1, "outpour": 1.0, "silent": 1.0,
                   "burst": 0.9, "retract": 1.2, "afterthought": 1.3},
    "softening": {"trail": 1.2, "short": 1.1, "mono": 1.0, "silent": 0.9,
                  "burst": 0.8, "retract": 1.1, "afterthought": 1.1},
    "aftertaste": {"trail": 1.3, "mono": 1.2, "short": 0.9, "silent": 1.0,
                   "burst": 0.7, "retract": 0.9, "afterthought": 1.4},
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


def rules_for(behavior_id, phase):
    """``(behavior.id, phase)`` → 形态候选顺序（未知行为退回通用顺序）。"""
    base = _BASE_RULES.get(str(behavior_id or ""), _DEFAULT_RULE)
    phase = str(phase or "")
    if phase not in PHASES:
        return base
    # 规则表是「顺序 + 阶段调制」两段合成：先按阶段里明确提到的形态重排，
    # 阶段没提的保持原相对次序（不引入新形态）。
    bias = _PHASE_BIAS.get(phase) or {}
    indexed = list(enumerate(base))
    indexed.sort(key=lambda pair: (-bias.get(pair[1], 1.0), pair[0]))
    return tuple(shape_id for _, shape_id in indexed)


def _tier_blocked(shape_id, tier):
    """强度档是否不允许这个形态（只看需要档位的 needs）。"""
    for need in SHAPES[shape_id]["needs"]:
        if need in ("outpour", "quote", "evidence") \
                and not traits_mod.allows(tier, need):
            return True
    return False


def evidence_quotes(frame):
    """``frame["evidence"]`` → 可引用原话（H15）。

    兼容两种形状：字符串（旧测试 / 旧帧）与 ``{"quote","ts","source"}``（H15
    心思回灌）。空白 / 空 dict 不算原话，避免「有一条 evidence 但其实没字」。
    """
    data = frame.get("evidence") if isinstance(frame, dict) else None
    quotes = []
    for item in data or []:
        if isinstance(item, dict):
            quote = item.get("quote")
            if quote is None:
                quote = item.get("text")
        else:
            quote = item
        text = str(quote or "").strip()
        if text:
            quotes.append(text)
    return quotes


def _evidence_blocked(shape_id, frame):
    """需要原话的形态在 frame["evidence"] 里没有可用原话时不可用。"""
    if "evidence" in SHAPES[shape_id]["needs"]:
        return not evidence_quotes(frame)
    return False


def _trait_factor(shape_id, traits):
    """性格调制：外露的人更容易长篇 / 留白，嘴硬的人更短 / 更沉默。"""
    data = traits if isinstance(traits, dict) else {}
    expressive = _clamp(_num(data.get("expressive"), 0.5))
    pride = _clamp(_num(data.get("pride"), 0.5))
    security = _clamp(_num(data.get("security"), 0.5))
    grudge = _clamp(_num(data.get("grudge"), 0.5))
    volatility = _clamp(_num(data.get("volatility"), 0.5))
    if shape_id == "outpour":
        return 0.6 + 0.9 * expressive + 0.2 * volatility
    if shape_id == "trail":
        return 0.7 + 0.5 * expressive + 0.4 * (1.0 - security)
    if shape_id == "mono":
        return 0.8 + 0.4 * pride + 0.3 * (1.0 - expressive)
    if shape_id == "silent":
        return 0.8 + 0.5 * pride + 0.3 * (1.0 - expressive)
    if shape_id == "quote":
        return 0.7 + 0.7 * grudge
    if shape_id == "evidence":
        return 0.8 + 0.4 * pride
    if shape_id == "burst":
        return 0.6 + 0.9 * expressive + 0.2 * volatility
    if shape_id == "retract":
        return 0.7 + 0.6 * (1.0 - security) + 0.3 * pride
    if shape_id == "afterthought":
        return 0.8 + 0.4 * grudge
    return 1.0  # short


def _shape(shape_id):
    return dict(SHAPES[shape_id])


# 多拍形态：第 2 拍起各自的指示（第 1 拍用 SHAPES 里的 instruction）。
_FOLLOW_INSTRUCTIONS = {
    "burst": "上一句之后停一下再补一句：只说新的一点，不重复、不解释，句尾收住。",
    "retract": "把刚才那半句收回来：改口，声音低一点，像是不小心说多了；别把话说满。",
}


def beat_instruction(shape_id, index):
    """某一拍该是什么样子；第 1 拍用形态自身的 instruction。"""
    shape_id = str(shape_id or "")
    entry = SHAPES.get(shape_id) or {}
    if int(index or 1) <= 1:
        return str(entry.get("instruction") or "")
    return str(_FOLLOW_INSTRUCTIONS.get(
        shape_id, "接着上一句再说一小句：往前说一点，不重复、不解释。"))


def beat_plan(shape, rng, now=0.0):
    """多拍形态 → ``{"total", "defer_first", "beats": [{"index","due_in","instruction"}]}``。

    单拍形态返回 ``total=1``、``beats=[]``。``due_in`` 是相对这一拍的秒数
    （模拟打字 / 停顿间隔），调用方把它加到 ``now`` 上得到 ``due_at``。
    ``defer_first`` 为真表示第一拍不是现在说，而是排进队列等话题空档
    （``afterthought``）。纯函数：只吃传入的 ``rng``。
    """
    shape_id = str((shape or {}).get("id") or "")
    entry = SHAPES.get(shape_id) or {}
    meta = entry.get("schedule")
    if not isinstance(meta, dict):
        return {"total": 1, "defer_first": False, "beats": []}
    low = max(1, int(meta.get("min_beats") or 1))
    high = max(low, int(meta.get("max_beats") or low))
    total = rng.randint(low, high)
    defer_first = bool(meta.get("defer_first"))
    window = meta.get("delay_s") if defer_first else meta.get("gap_s")
    gap_low, gap_high = window if isinstance(window, (list, tuple)) and len(window) == 2 \
        else (0.0, 0.0)
    first_index = 1 if defer_first else 2
    beats = []
    offset = 0.0
    for index in range(first_index, total + 1):
        offset += rng.uniform(float(gap_low), float(gap_high))
        beats.append({"index": index, "due_in": round(offset, 2),
                      "instruction": beat_instruction(shape_id, index)})
    return {"total": total, "defer_first": defer_first, "beats": beats}


def select_with_notes(frame, behavior, traits, tier, rng):
    """返回 ``(Shape, notes)``；``notes`` 是要写进 inner 的中文说明。"""
    frame = frame if isinstance(frame, dict) else {}
    behavior = behavior if isinstance(behavior, dict) else {}
    dominant = frame.get("dominant") if isinstance(frame.get("dominant"), dict) else {}
    phase = str(dominant.get("phase") or "")
    behavior_id = str(behavior.get("id") or "")
    rule = rules_for(behavior_id, phase)
    tier = str(tier or frame.get("tier") or "real")

    notes = []
    tier_blocked = [sid for sid in rule if _tier_blocked(sid, tier)]
    evidence_blocked = [sid for sid in rule if not _tier_blocked(sid, tier)
                        and _evidence_blocked(sid, frame)]
    if evidence_blocked:
        notes.append("形态：没有原话，不翻旧账（%s → short）"
                     % "、".join(evidence_blocked))
    if tier_blocked:
        notes.append("形态：强度档不允许 %s，收着说"
                     % "、".join(tier_blocked))

    usable = [sid for sid in rule
              if not _tier_blocked(sid, tier) and not _evidence_blocked(sid, frame)]
    if evidence_blocked:
        # PLAN H09：缺原话时明确降级成 short，而不是随机换成别的形态。
        usable = ["short"]
    if not usable:
        usable = ["short"]
    rank = {sid: index for index, sid in enumerate(rule)}
    bias = _PHASE_BIAS.get(phase) or {}
    weights = []
    for sid in usable:
        weight = (1.0 / (1.0 + rank.get(sid, len(rule)))
                  * float(bias.get(sid, 1.0))
                  * _trait_factor(sid, traits))
        weights.append(max(0.01, weight))
    shape_id = rng.choices(usable, weights=weights, k=1)[0]
    shape = _shape(shape_id)
    schedule = shape.get("schedule")
    if isinstance(schedule, dict):
        # 多拍（H10）：总拍数与各拍到点间隔都在这里定下来，step 只照着排。
        plan = beat_plan(shape, rng)
        shape["beats"] = int(plan["total"])
        shape["plan"] = plan
        if plan["defer_first"]:
            notes.append("形态：%s，这一拍先不说，等话题空档再补一句"
                         % shape_id)
        else:
            notes.append("形态：%s，共 %d 拍，第一拍现在说，其余到点再补"
                         % (shape_id, plan["total"]))
    return shape, notes


def select(frame, behavior, traits, tier, rng):
    """PLAN H09 的入口：返回一条 Shape（四个字段：id / beats / instruction / needs）。"""
    shape, _notes = select_with_notes(frame, behavior, traits, tier, rng)
    return shape
