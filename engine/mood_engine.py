# -*- coding: utf-8 -*-
"""多来源合成心境 —— 可解释、只作参考（simulated）。

搬自「为她所想」mood_engine.py，输入全部可选、全部已净化：

* 原生情绪（valence / arousal / label）；
* 陪伴核心（forever_companion）的连续心境（可选，含余波；两路都有时 0.5/0.5 融合）；
* 时段（深夜担心主人没睡，清早精神，晚上节奏慢）；
* 主人此刻在做什么（只到类别，不读窗口内容）；
* 主人在电脑前却很久没理她（→ 闹别扭 / 想念）；
* 主人离开后回来（→ 高兴）；
* 天气（只有真实来源给了才用，绝不猜）；
* 她自己的喜好命中当前话题（本插件暂无喜好库时留空）。

输出：心境标签、数值、对主人的态度、语气提示、四倾向，以及 ``sources``
出处清单（每一项都写明是哪条来源把心境推向哪里）。

纯函数：同一组入参 + 同一 ``now`` 必得同一结果；不写文件、不联网、不产生台词。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable

try:  # 包内导入（插件运行时）
    from .soul_state import tendencies
except ImportError:  # 以 engine/ 为 sys.path 跑单测时
    from soul_state import tendencies

try:  # 复合情绪短语表（GoEmotions + Plutchik，纯数据，出处见 emotion_tables.py）
    from .emotion_tables import DYAD_ZH, LABEL_ZH, PLUTCHIK_BASIC
except ImportError:  # 以 engine/ 为 sys.path 跑单测时
    from emotion_tables import DYAD_ZH, LABEL_ZH, PLUTCHIK_BASIC

SCHEMA = "her_heart.mood.v2"

MOOD_ZH = {
    "happy": "开心", "calm": "平静", "worried": "担心", "sulky": "闹别扭",
    "curious": "好奇", "tired": "困倦", "lonely": "有点寂寞", "excited": "兴奋",
    "sad": "低落", "neutral": "平常",
}
MOOD_STRENGTH = {"sulky": 0.8, "worried": 0.8, "lonely": 0.5, "tired": 0.35,
                 "excited": 0.7, "happy": 0.6, "curious": 0.5, "sad": 0.6,
                 "calm": 0.4, "neutral": 0.3}

# ── 怀疑系统（2026-11-11 第四期）：数值全部可调 ──────────────────────────
# 怀疑压心情：作为一条「来源」参与合成，不是硬改最终 valence。
SUSPICION_VALENCE_COEF = 0.15
# 证据对照「对不上」：每条额外压 valence（来源同上）。
EVIDENCE_MISMATCH_VALENCE = 0.15
# 语气转烦躁的阈值：0.7 以上明显不耐烦（标可调）。
SUSPICION_IRRITABLE = 0.7
# 沉默加速：每沉默 1 小时，valence 降 0.02 × (1+suspicion)，
# suspicion 涨 0.05 × (1+suspicion)（正反馈，调用方用 silence_suspicion 封顶 1.0）。
SILENCE_VALENCE_PER_HOUR = 0.02
SILENCE_SUSPICION_PER_HOUR = 0.05

# 混合情绪措辞：标签 → 中文情绪词（确定性小表，未知标签保留原文，绝不调模型）。
# 覆盖原生 emotion 原始标签、emotion_cognition 归一后的标签，以及 GoEmotions 27+neutral；
# 旧词优先，全部词条与出处见 emotion_tables.LABEL_ZH。
MIXED_ZH = LABEL_ZH
# 需要软化（"有点…"）的负向词，让短语更像人的说法而不是情绪标签。
_MIXED_SOFT = frozenset({"担心", "难过", "生气", "不安", "别扭", "寂寞", "累", "困", "受挫", "沮丧"})


ACTIVITY_EFFECT: dict[str, tuple[float, float, str]] = {
    # 类别: (valence 增量, arousal 增量, 中文说明)
    "game": (0.05, 0.15, "你在玩游戏，她有点想凑热闹但会克制"),
    "gaming": (0.05, 0.15, "你在玩游戏，她有点想凑热闹但会克制"),
    "music": (0.10, 0.10, "电脑在放歌，她心情跟着轻快了一点"),
    "video": (0.05, 0.05, "你在看视频，她也有点好奇在看什么"),
    "coding": (0.0, -0.05, "你在写代码，她会安静一点不打扰"),
    "office": (0.0, -0.05, "你在处理文档，她会安静一点不打扰"),
    "meeting": (0.0, -0.10, "你在开会，她会尽量不出声"),
    "chat": (-0.03, 0.0, "你在和别人聊天，她有一点点在意"),
}

# 主人真实文本里的「回来」表态。语义状态只认主人说过的话：
# 「安静一阵后又有了动静」只是活跃信号，不是「回来了」（见 compute 第 4 段）。
RETURN_TEXT_MARKERS = (
    "我回来了", "回来了", "到家了", "刚到家", "回到家", "下班了", "下班啦", "下班回来",
)

WEATHER_EFFECT: dict[str, tuple[float, float, str]] = {
    "sunny": (0.10, 0.05, "天气晴，她心情亮一点"),
    "clear": (0.10, 0.05, "天气晴，她心情亮一点"),
    "rain": (-0.05, -0.10, "外面下雨，她有点懒洋洋"),
    "storm": (-0.10, 0.10, "外面打雷下暴雨，她有点不安"),
    "snow": (0.10, 0.10, "下雪了，她有点兴奋"),
    "cloudy": (0.0, -0.05, "阴天，她安静一点"),
    "hot": (-0.05, 0.0, "天很热，她有点蔫"),
    "cold": (-0.03, -0.05, "天很冷，她想缩起来"),
}

# ── 心流片段 → 心境（H06）──────────────────────────────────────────────
# 一条情绪片段 = 「一件事 + 一种情绪 + 一个阶段」。主导片段（强度最高）按情绪
# 推 valence / arousal、按阶段改语气；其余真实片段只进 sources 供回查，不叠加
# （六段同时压分会把心境压穿，也不符合「主导」二字的含义）。
# 合成片段（synthetic=True）一律跳过：测试输入只在心里记账，不能经 tone 影响
# 主人模型（H02 护栏）。``episodes`` 为空 → 以下分支完全不执行，输出与旧版逐字一致。
EPISODE_EFFECT: dict[str, tuple[float, float]] = {
    "joy": (0.25, 0.10),        # 开心：抬心情，略活跃
    "anger": (-0.30, 0.20),     # 生气：压心情，上头
    "hurt": (-0.25, 0.05),      # 委屈：压心情，人反而安静一点
    "sadness": (-0.30, -0.10),  # 难过：压心情，提不起劲
    "longing": (-0.10, 0.05),   # 想念：一点点闷，不激动
    "jealousy": (-0.20, 0.15),  # 吃醋：压心情，心里不踏实
    "worry": (-0.15, 0.10),     # 担心：压心情，注意力被牵走
}

EMOTION_ZH = {
    "joy": "开心", "anger": "生气", "hurt": "委屈", "sadness": "难过",
    "longing": "想念", "jealousy": "吃醋", "worry": "担心",
}

# 阶段 → 语气（DESIGN 第 67–74 行「内心」列；PLAN H06 给出 holding / ruminating /
# softening 三句原文，其余三句按同一写法补齐）。
PHASE_TONE = {
    "spark": "心里刚被碰了一下，说话会顿一顿",
    "flare": "情绪正满，说话短而冲",
    "holding": "表面平静，话变短",
    "ruminating": "心不在焉，可能突然提旧事",
    "softening": "嘴硬但软下来了",
    "aftertaste": "嘴上不提，语气里还剩一点余味",
}

PHASE_ZH = {
    "spark": "刚被触发", "flare": "上头", "holding": "憋着",
    "ruminating": "反刍", "softening": "松动", "aftertaste": "余温",
}


def _episode_rows(episodes: Iterable[Any]) -> list[dict[str, Any]]:
    """上一拍的情绪片段 → 可用的心境来源（脏值 / 合成片段跳过），按强度降序。"""
    if not episodes:
        return []
    try:
        items = list(episodes)
    except TypeError:  # 不是可迭代对象：按没有片段处理，绝不抛异常
        return []
    rows = []
    for raw in items:
        if not isinstance(raw, dict) or bool(raw.get("synthetic")):
            continue
        emotion = str(raw.get("emotion") or "").strip().lower()
        phase = str(raw.get("phase") or "").strip().lower()
        if emotion not in EPISODE_EFFECT or phase not in PHASE_TONE:
            continue
        rows.append({
            "emotion": emotion,
            "phase": phase,
            "cause": str(raw.get("cause") or "").strip()[:40],
            "intensity": _unit(raw.get("intensity")),
        })
    rows.sort(key=lambda row: -row["intensity"])
    return rows



def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if number != number else number


def _unit(value: Any) -> float:
    """任意脏值 → 0~1 的连续值；读不到按 0（不抛异常）。"""
    number = _num(value)
    return 0.0 if number is None else _clamp(number, 0.0, 1.0)


def silence_drift(silent_seconds: Any, suspicion: Any = 0.0) -> tuple[float, float]:
    """沉默的小时级连续效果 → ``(valence 增量, suspicion 增量)``。

    每沉默 1 小时：valence 降 ``0.02 × (1 + suspicion)``，suspicion 涨
    ``0.05 × (1 + suspicion)`` —— 怀疑越高，沉默让心情掉得越快、也越容易更怀疑。
    纯函数：不读时钟、不写状态；"封顶 1.0" 由 :func:`silence_suspicion` 负责。
    """
    hours = max(0.0, _num(silent_seconds) or 0.0) / 3600.0
    factor = 1.0 + _unit(suspicion)
    return (-SILENCE_VALENCE_PER_HOUR * hours * factor,
            SILENCE_SUSPICION_PER_HOUR * hours * factor)


def silence_suspicion(suspicion: Any, silent_seconds: Any) -> float:
    """沉默把怀疑一步步推高；到 1.0 封顶，避免正反馈无限循环。"""
    before = _unit(suspicion)
    return _clamp(before + silence_drift(silent_seconds, before)[1], 0.0, 1.0)


def _mixed_word(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    return MIXED_ZH.get(text.casefold(), text)


def _mixed_basic(raw: Any, word: str) -> str:
    """标签（英文原词或已译中文词）→ Plutchik 八基；未知 / neutral 返回 ""。"""
    return (PLUTCHIK_BASIC.get(str(raw or "").strip().casefold(), "")
            or PLUTCHIK_BASIC.get(word, "") or "")


def _mixed_phrase(primary: Any, secondary: Any) -> str:
    """两路情绪标签 → 一句自然中文。确定性、无模型、未知标签用原文。

    先归到 Plutchik 八基：不同八基查 dyad 表（无序，28 组全覆盖）给出组合名；
    同八基不同标签沿用「既…又…」；归不了基（未知 / neutral）回退原文拼接。
    """
    first, second = _mixed_word(primary), _mixed_word(secondary)
    if not first or not second:
        return ""
    base_first = _mixed_basic(primary, first)
    base_second = _mixed_basic(secondary, second)
    if base_first and base_second and base_first != base_second:
        dyad = DYAD_ZH.get(frozenset((base_first, base_second)))
        if dyad:
            # 组合名放进括号里点明，前半句仍是自然中文。
            return "既%s又%s（%s）" % (first, second, dyad)
    if len(second) > 3:
        # 中文情绪动作标签（满潮欢喜 / 冷战沉默…）：整词带出，不硬塞进"又…"。
        second_part = "又带着「%s」的余波" % second
    elif second in _MIXED_SOFT:
        second_part = "又有点%s" % second
    else:
        second_part = "又%s" % second
    return "既%s，%s" % (first, second_part)



def _taste_hits(tastes: Iterable[dict[str, Any]], hint: str) -> list[dict[str, Any]]:
    text = str(hint or "").casefold()
    if len(text) < 2:
        return []
    hits = []
    for row in tastes:
        if not isinstance(row, dict):
            continue
        subject = str(row.get("subject") or "").strip()
        if len(subject) >= 2 and subject.casefold() in text:
            hits.append(row)
    return hits[:3]


def compute(*, affect: dict[str, Any] | None = None, situation: dict[str, Any] | None = None,
            now: datetime | None = None, since_user_chat_seconds: float | None = None,
            owner_returned: bool = False, weather: str = "",
            tastes: Iterable[dict[str, Any]] = (), activity_hint: str = "",
            owner_state: str = "", suspicion: float = 0.0,
            evidence_mismatch: int = 0,
            episodes: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
    """合成当前心境。所有来源都写进 ``sources``，便于事后核对。

    ``owner_state`` 是主人语义状态（working / home / sleeping / unknown），由调用方
    从主人真实发言推出（choice 里落成 ``state.owner``）；空串表示调用方还没接上，
    此时只按 ``activity_hint``（主人最近一句原话）判断「回来」，绝不靠计时猜。

    ``suspicion``（0~1，第四期）和 ``evidence_mismatch``（证据对照「对不上」的条数）
    都是**来源**：分别按 ``-0.15 × suspicion``、``-0.15 × 条数`` 压 valence，和其他
    来源一起合成，不硬改最终值。缺省 0 → 行为与旧版逐字一致。

    ``episodes`` 是上一拍心流层的情绪片段（H06，可缺省）：主导片段按情绪推
    valence / arousal、按阶段改 tone，每条真实片段进 ``sources``；合成片段与
    脏值跳过。缺省空 → 行为与旧版逐字一致。
    """
    moment = now or datetime.now()
    sit = situation if isinstance(situation, dict) else {}
    aff = affect if isinstance(affect, dict) else {}
    sources: list[dict[str, str]] = []
    attitude = ""
    tone = ""
    susp = _unit(suspicion)

    # 1. 原生情绪基线
    dims = aff.get("affect_dimensions") if isinstance(aff.get("affect_dimensions"), dict) else {}
    v = _num(dims.get("valence")) if dims else None
    a = _num(dims.get("arousal")) if dims else None
    label = str(aff.get("label") or "") if aff.get("status") == "ok" else ""
    action = str((dims or {}).get("self_recorded_tool_state") or "")
    if v is not None and a is not None:
        sources.append({"source": "原生情绪", "text": "情绪维度 愉悦%+.2f / 活跃%.2f" % (v, a)})
    elif label:
        sources.append({"source": "原生情绪", "text": "情绪标签：" + str(aff.get("label_zh") or label)})

    # 1b. 情绪惯性：陪伴核心导出的连续心境（已衰减到当下），与原生情绪 0.5/0.5 融合。
    #     只加不减——没有 companion 或数值不可用（脏值）时，下面分支与旧行为逐字等价。
    companion = aff.get("companion") if isinstance(aff.get("companion"), dict) else {}
    cv = _num(companion.get("valence")) if companion else None
    ca = _num(companion.get("arousal")) if companion else None
    companion_used = cv is not None and ca is not None
    if companion_used:
        cv = _clamp(cv, -1.0, 1.0)
        ca = _clamp(ca, 0.0, 1.0)
        if v is not None and a is not None:
            v = 0.5 * _clamp(v, -1.0, 1.0) + 0.5 * cv
            a = 0.5 * _clamp(a, 0.0, 1.0) + 0.5 * ca
        else:
            v, a = cv, ca
        sources.append({
            "source": "情绪惯性",
            "text": "她的连续心境 愉悦%+.2f / 活跃%.2f（陪伴核心，含余波）" % (cv, ca),
        })
    elif not label:
        sources.append({"source": "默认", "text": "原生情绪没有给出新鲜信号，按平常心情"})
    tend0 = tendencies(valence=v, arousal=a, label=label, action=action,
                       baseline=dims.get("baseline") if dims else None)
    valence, arousal = float(tend0["valence"]), float(tend0["arousal"])
    mood = label if label in MOOD_ZH else ("happy" if valence > 0.35 else
                                            "sad" if valence < -0.35 else "calm")

    presence = str(sit.get("presence") or "unknown")
    owner_active = presence in ("active", "idle")
    hour = moment.hour

    # 2. 时段 + 主人在不在
    if 1 <= hour < 5 and presence == "active":
        valence -= 0.10
        arousal += 0.10
        mood = "worried"
        attitude = "担心你：这么晚了还没睡"
        tone = "轻声、带点担心，劝一句早点休息，但别说教"
        sources.append({"source": "时间", "text": "现在 %d 点，你还在电脑前" % hour})
    elif 1 <= hour < 6:
        arousal -= 0.15
        sources.append({"source": "时间", "text": "深夜，她自己也有点困"})
        if mood in ("calm", "neutral"):
            mood = "tired"
    elif 6 <= hour < 9:
        arousal += 0.05
        sources.append({"source": "时间", "text": "早上，精神比较清爽"})
    elif 22 <= hour or hour < 1:
        arousal -= 0.05
        sources.append({"source": "时间", "text": "晚上了，节奏慢一点"})

    # 3. 主人在电脑前却很久没说话 → 闹别扭 / 想念（人不在时绝不闹别扭）
    #    主人说过「在上班 / 要睡了」时也不闹别扭：那是他自己交代过的状态，不是冷落。
    gap = _num(since_user_chat_seconds)
    owner_busy_state = str(owner_state or "") in ("working", "sleeping")
    if (gap is not None and presence == "active" and gap >= 6 * 3600
            and mood != "worried" and not owner_busy_state):
        valence -= 0.20
        mood = "sulky"
        attitude = attitude or "有点闹别扭：你一直在电脑前却好久没理她"
        tone = tone or "嘴上说没事，语气有点小别扭；不要真的生气或指责"
        sources.append({"source": "被冷落", "text": "你在电脑前，但已经约 %d 小时没和她说话" % int(gap // 3600)})
    elif (gap is not None and presence == "active" and gap >= 3 * 3600
            and mood in ("calm", "neutral") and not owner_busy_state):
        valence -= 0.08
        mood = "lonely"
        sources.append({"source": "被冷落", "text": "有一阵子没聊天了，有点想你"})

    # 3b. 沉默加速（第四期）：不只看固定 3/6 小时阈值，沉默本身按小时连续生效；
    #     怀疑越高，每小时掉得越快（1 + suspicion）。主人交代过在上班 / 睡觉时不算冷落。
    if (gap is not None and presence == "active" and not owner_busy_state
            and gap >= 3600):
        silence_valence, _silence_suspicion = silence_drift(gap, susp)
        valence += silence_valence
        if susp > 0:
            sources.append({
                "source": "沉默加速",
                "text": "已经 %d 小时没说话了；怀疑 %.2f 让心情每小时多降一点"
                        % (int(gap // 3600), susp),
            })

    # 4. 主人「回来了」：只认主人真实说过的话，不认活跃信号。
    #    实测反例（2026-11-10 15:12→15:13）：主人说「好，我专心干活，忙完第一时间
    #    来找你」，一分钟后「安静一阵又活跃」的计时信号把心境写成「你回来了，她挺高兴」，
    #    主人物随即说出「回来了也不吭声」，和她一分钟前刚说的「去吧，我就在这儿」自相矛盾。
    hint = str(activity_hint or "")
    return_hit = next((marker for marker in RETURN_TEXT_MARKERS if marker in hint), "")
    if owner_returned and return_hit and str(owner_state or "") != "working":
        valence += 0.20
        arousal += 0.10
        if mood not in ("worried", "sulky"):
            mood = "happy"
        attitude = attitude or "你回来了，她挺高兴"
        sources.append({"source": "你回来了", "text": "主人说「%s」" % return_hit})
    elif owner_returned:
        # 只有活跃信号：照样记一条出处，但明写「不算回来了」，不改心境、不写态度。
        sources.append({
            "source": "活跃信号",
            "text": "主人那边又有了动静，但没说自己回来了；不当作「回来了」，不改心境",
        })

    # 5. 主人此刻在做什么（只到类别）
    category = str(sit.get("category") or "")
    if owner_active and category in ACTIVITY_EFFECT:
        dv, da, text = ACTIVITY_EFFECT[category]
        valence += dv
        arousal += da
        sources.append({"source": "你在做什么", "text": text})

    # 6. 天气：只有真实来源给了才用
    w = str(weather or "").strip().lower()
    if w in WEATHER_EFFECT:
        dv, da, text = WEATHER_EFFECT[w]
        valence += dv
        arousal += da
        sources.append({"source": "天气", "text": text})

    # 7. 她自己的喜好命中当前话题（没有喜好库时为空）
    hits = _taste_hits(tastes, activity_hint)
    for row in hits:
        stance = str(row.get("stance") or "")
        if stance == "like":
            valence += 0.10
            arousal += 0.05
            if mood in ("calm", "neutral", "lonely"):
                mood = "curious"
            sources.append({"source": "她的喜好", "text": "屏幕上出现了她喜欢的「" + str(row.get("subject"))[:20] + "」"})
        elif stance == "dislike":
            valence -= 0.08
            sources.append({"source": "她的喜好", "text": "屏幕上出现了她不太喜欢的「" + str(row.get("subject"))[:20] + "」"})

    # 8. 怀疑（第四期）：怀疑值本身是一条来源，压心情但不硬改最终值；
    #    suspicion 越高语气越往烦躁方向偏（0.7 以上明显不耐烦，标可调）。
    if susp > 0:
        sources.insert(0, {
            "source": "怀疑",
            "text": "她此刻怀疑度 %.2f，心里有点烦躁" % susp,
        })
        valence -= SUSPICION_VALENCE_COEF * susp
        if susp >= SUSPICION_IRRITABLE:
            tone = (tone + "；" if tone else "") + \
                "有点不耐烦，像在追问：你到底在干嘛，别敷衍我"

    # 8b. 证据对照「对不上」：每条额外压一点心情（仍是来源，不是硬改）。
    mismatch = max(0, int(_num(evidence_mismatch) or 0))
    if mismatch:
        sources.insert(1 if susp > 0 else 0, {
            "source": "证据对照",
            "text": "翻到 %d 条证据和主人说的对不上，心里咯噔一下" % mismatch,
        })
        valence -= EVIDENCE_MISMATCH_VALENCE * mismatch

    # 9. 心里那件事（H06）：上一拍的情绪片段。主导片段按情绪推维度、按阶段改语气；
    #    真实的每条片段都留一条出处；合成片段在 _episode_rows 里已跳过。
    episode_rows = _episode_rows(episodes)
    episode_tone = ""
    if episode_rows:
        lead = episode_rows[0]
        dv, da = EPISODE_EFFECT[lead["emotion"]]
        valence += dv * lead["intensity"]
        arousal += da * lead["intensity"]
        episode_tone = PHASE_TONE.get(lead["phase"], "")
        sources[0:0] = [{
            "source": "心里那件事",
            "text": "%s「%s」正在%s（强度 %.2f）"
                    % (EMOTION_ZH.get(row["emotion"], row["emotion"]),
                       row["cause"] or "说不上来的事",
                       PHASE_ZH.get(row["phase"], row["phase"]),
                       row["intensity"]),
        } for row in episode_rows]

    valence = _clamp(valence, -1.0, 1.0)
    arousal = _clamp(arousal, 0.0, 1.0)
    tend = tendencies(valence=valence, arousal=arousal, label="", action=action,
                      baseline=dims.get("baseline") if dims else None)
    if mood == "sulky":
        # 闹别扭：先少说一点，但不是完全沉默。
        tend["talkative"] = round(min(float(tend["talkative"]), 0.45), 2)
    if mood == "worried":
        tend["talkative"] = round(max(float(tend["talkative"]), 0.6), 2)
    if not tone:
        tone = {"happy": "轻快、自然", "excited": "活泼一点", "tired": "慢悠悠、有点困",
                "sad": "安静、温和", "lonely": "有点想你，但不黏人", "curious": "好奇地问一句",
                }.get(mood, "平常的语气")
    # 心流片段主导的阶段改语气（H06）：追加在已有语气之后，不覆盖别的来源。
    if episode_tone:
        tone = (tone + "；" if tone else "") + episode_tone
    out = {
        "schema": SCHEMA, "simulated": True,
        "mood": mood, "mood_zh": MOOD_ZH.get(mood, mood),
        "strength": MOOD_STRENGTH.get(mood, 0.3),
        "valence": round(valence, 2), "arousal": round(arousal, 2),
        "attitude_to_owner": attitude, "tone_hint": tone,
        "tendencies": {k: tend[k] for k in ("talkative", "curious", "patience", "daring")},
        "reminder_multiplier": tend.get("reminder_multiplier"),
        "silent_mood": bool(tend.get("silent_mood")),
        "plain": tend.get("plain", ""),
        "sources": sources[:8],
        "weather_available": bool(w in WEATHER_EFFECT),
        "advisory_only": True, "does_not_write_her_words": True,
    }
    # 混合情绪第一步：单轮原生情绪与跨时间情绪惯性给出不同说法时，两条都留着，
    # 由下游按 primary/secondary 各自引用；只有真的两路都有标签才写。
    companion_label = str(companion.get("label") or "") if companion_used else ""
    if label and companion_label and companion_label != label:
        out["mixed"] = {"primary": label, "secondary": companion_label}
        phrase = _mixed_phrase(label, companion_label)
        if phrase:
            # 复合情绪落到语气里（只追加；无 mixed 时 tone_hint 逐字不变）。
            out["mixed_phrase"] = phrase
            out["tone_hint"] = str(tone) + "；语气里带着复合情绪：" + phrase
    return out
