# -*- coding: utf-8 -*-
"""四层判定（纯逻辑，无宿主依赖）。

对应主人 2026-11-10 的要求「判断机制整体细化」，并按开源体系分层：

- **L2 对话行为**：照 DailyDialog 的 inform / question / directive / commissive
  分层思想——「请求」是 directive，「提及 / 夸奖」是 inform。这里落成
  directive / mention_praise / care / question / chitchat。
- **L3 意图层级**：照 Banking77 / CLINT150 的两级意图 + out-of-scope 兜底，
  输出 ``family.domain.intent``（如 ``music.play.song``）；范围外统一
  ``chitchat.none``。家族语义仍由 choice.py 的 VISIBLE/HIDDEN/红线决定。
- **L4 情感标签**：照 GoEmotions 的 28 类标签集（27 类 + neutral），
  用中文口语映射表 + 强度 + 混合标记 + 来由归因。映射表集中在本文件，
  以后加词只改这里。

L1（应答判定）在 choice_runtime.py，因为它要读挂起队列。
"""

from __future__ import annotations

import re

__all__ = [
    "GE_LABELS",
    "ACTION_PREDICATES",
    "CONSENT_PREDICATES",
    "classify_text",
    "emotion_tags",
    "emotion_action_hints",
    "is_negated",
    "POSITIVE_EMOTIONS",
    "NEGATIVE_EMOTIONS",
]

# GoEmotions 标签集（google-research/goemotions，27 类 + neutral）。
GE_LABELS = (
    "admiration", "amusement", "anger", "annoyance", "approval", "caring",
    "confusion", "curiosity", "desire", "disappointment", "disapproval",
    "disgust", "embarrassment", "excitement", "fear", "gratitude", "grief",
    "joy", "love", "nervousness", "optimism", "pride", "realization",
    "relief", "remorse", "sadness", "surprise", "neutral",
)

POSITIVE_EMOTIONS = frozenset((
    "admiration", "amusement", "approval", "caring", "desire", "excitement",
    "gratitude", "joy", "love", "optimism", "pride", "realization", "relief",
    "surprise",
))
NEGATIVE_EMOTIONS = frozenset((
    "anger", "annoyance", "confusion", "disappointment", "disapproval",
    "disgust", "embarrassment", "fear", "grief", "nervousness", "remorse",
    "sadness",
))

# ── L4：中文口语 → GoEmotions 标签。集中一处，方便以后扩充。 ──
EMOTION_ZH = {
    "admiration": ("崇拜", "佩服", "厉害", "真棒", "好厉害", "牛", "绝了"),
    "amusement": ("哈哈", "嘎嘎", "好笑", "有趣", "逗", "嘴倒甜", "可爱"),
    "anger": ("生气", "气死", "滚", "火大"),
    "annoyance": ("烦", "讨厌", "别烦", "烦人", "闹心"),
    "approval": ("不错", "可以", "挺好", "满意", "靠谱"),
    "caring": ("关心", "小心", "注意", "别累", "多喝", "早点睡", "保重",
               "嗓子", "辛苦", "别熬夜"),
    "confusion": ("不懂", "没听懂", "困惑", "啥意思"),
    "curiosity": ("为什么", "好奇", "怎么回事", "啥呀"),
    "desire": ("想要", "想听", "想见", "好想", "想吃"),
    "disappointment": ("失望", "可惜", "遗憾", "扫兴"),
    "disapproval": ("不好", "不行", "反对", "不赞同"),
    "disgust": ("恶心", "厌恶", "反胃"),
    "embarrassment": ("害羞", "尴尬", "脸红", "不好意思"),
    "excitement": ("兴奋", "激动", "期待", "迫不及待", "太棒了"),
    "fear": ("害怕", "恐怖", "吓人", "怕怕"),
    "gratitude": ("谢谢", "感谢", "辛苦了", "多谢"),
    "grief": ("去世", "离别", "永别", "走了"),
    "joy": ("开心", "高兴", "快乐", "太好了", "幸福"),
    "love": ("爱你", "喜欢你", "最爱", "想你", "宝宝", "宝贝", "亲亲", "心疼"),
    "nervousness": ("紧张", "忐忑", "心慌"),
    "optimism": ("会好的", "加油", "希望", "未来可期"),
    "pride": ("骄傲", "自豪", "夸我", "被夸", "得意"),
    "realization": ("原来", "懂了", "明白了", "想通了"),
    "relief": ("放心", "松了口气", "安心"),
    "remorse": ("对不起", "抱歉", "后悔", "内疚"),
    "sadness": ("难过", "伤心", "失落", "委屈", "想哭", "低落"),
    "surprise": ("居然", "没想到", "惊讶", "震惊"),
    "neutral": (),
}

# ── L2/L3：请求意图词（directive 必须带「请求」语义，单纯提及不算）──
MUSIC_SONG_REQUEST = (
    "想听", "来首", "来一首", "点首", "点一首", "点歌", "放首", "放一首",
    "放首歌", "听歌", "放歌",
)
MUSIC_SING_REQUEST = (
    "想听你唱", "唱一首", "唱给我听", "开唱", "来一段", "哼一段", "唱两句",
)
MUSIC_MENTION = ("唱", "歌", "音乐", "音轨", "曲子", "旋律", "练歌")
PRAISE_WORDS = ("好听", "唱得", "喜欢听", "厉害", "真棒", "好厉害", "嘴倒甜")
CRITIQUE_WORDS = ("不好听", "难听", "唱错", "跑调", "走音")
REFUSE_WORDS = (
    "先不唱", "不唱了", "不听了", "别唱", "改天", "下次再说", "歇着", "累了",
    "先不放", "别放了", "不想听", "不唱啦", "先歇会儿",
)
CARE_WORDS = ("累着", "嗓子", "休息", "早点睡", "多喝", "注意身体", "保重",
              "辛苦", "别熬夜", "别累")
QUESTION_MARKERS = ("？", "?", "吗", "呢", "为什么", "怎么", "什么", "哪",
                    "谁", "是不是", "要不要", "好不好", "能不能")
GENERIC_EVENT_TYPES = ("user_message", "message", "chat", "human_text", "text", "")

# ── 否定作用域（结构层，不是词表补丁）──
#
# 汉语是否定词前置：否定词只否定**紧跟其后**的谓词。所以判定「这词是不是请求」
# 不能只看字面命中，要看谓词前是否挂着否定词。规则只有三条：
#   1. 否定词与谓词之间只允许情态/副词/助词（_NEG_FILLERS）；
#   2. 中间夹了实词，说明否定管的是别的词（「不**错**，唱吧」不是在否定「唱」）；
#   3. 同一分句里叠加两个否定词 = 双否 = 不否定（「不是不想听」就是请求）。
# 分句按标点切，跨分句的否定不生效（「不累，唱吧」里的「不」管的是「累」）。
NEGATOR_WORDS = ("请勿", "切勿", "不要", "不用", "不必", "不准", "不许",
                 "别", "勿", "甭", "没", "未", "不")
# 否定词和谓词之间允许出现的情态 / 副词 / 助词。
_NEG_FILLERS = frozenset("再想要能会肯准给必得用了着儿是才都也还就")
# 会被「否定」的对象：会触发候选的动作谓词，以及「答应」这类同意谓词。
ACTION_PREDICATES = ("唱", "放歌", "放首", "放一首", "听歌", "听", "练歌", "开嗓",
                     "点歌", "来一首", "来首", "来一段")
CONSENT_PREDICATES = ("答应", "同意")
_CLAUSE_SPLIT = re.compile(r"[，,。！!？?；;…\n、]+")

_INTENSIFIERS = ("很", "太", "最", "真", "非常", "超", "好")

# 负向情绪 → 暗地反思候选（主人看不见，不打扰；L4 的候选消费点）。
NEGATIVE_REFLECTION = {
    "sadness": ("memory.organize", 0.45, "L4.sadness 想在记忆里理一理"),
    "grief": ("memory.organize", 0.48, "L4.grief 想安静整理心事"),
    "disappointment": ("memory.organize", 0.44, "L4.disappointment 想复盘一下"),
    "remorse": ("memory.organize", 0.44, "L4.remorse 想反省刚才的事"),
    "fear": ("mood.reflect", 0.46, "L4.fear 想先稳住心情"),
    "nervousness": ("mood.reflect", 0.44, "L4.nervousness 想静一静"),
    "embarrassment": ("mood.reflect", 0.42, "L4.embarrassment 想缓一缓"),
    "annoyance": ("mood.reflect", 0.45, "L4.annoyance 想理一理情绪"),
    "anger": ("mood.reflect", 0.48, "L4.anger 想先冷静一下"),
    "disapproval": ("mood.reflect", 0.40, "L4.disapproval 想想想哪里不对"),
    "disgust": ("mood.reflect", 0.40, "L4.disgust 想消化一下"),
    "confusion": ("memory.organize", 0.40, "L4.confusion 想理清头绪"),
}


def _has(text: str, words) -> bool:
    return any(word in text for word in words)


def _hit_indexes(text: str, words) -> list[int]:
    """每个词在 text 里所有出现的起始位置（去重排序）。"""
    found = set()
    for word in words:
        if not word:
            continue
        index = text.find(word)
        while index >= 0:
            found.add(index)
            index = text.find(word, index + 1)
    return sorted(found)


_NEGATORS_BY_LEN = tuple(sorted(NEGATOR_WORDS, key=len, reverse=True))
# A 不 A 疑问式里出现的否定字不否定整句（「要不要听歌」是问，不是拒绝）。
_ANOT_A_NEGATORS = frozenset("不没")
_INTERROGATIVE_TAIL = ("？", "?", "吗")


def _is_a_not_a(text: str, index: int) -> bool:
    """``text[index]`` 是否处在「X不X」疑问式中间。"""
    if text[index] not in _ANOT_A_NEGATORS or index <= 0 or index + 1 >= len(text):
        return False
    return text[index - 1] == text[index + 1]


def _is_interrogative(text: str) -> bool:
    """整句是不是疑问句（问号 / 句末「吗」/ A 不 A 疑问式）。疑问句不判拒绝。"""
    body = text.rstrip("。！!…~～ ")
    if body.endswith(_INTERROGATIVE_TAIL):
        return True
    if "？" in body or "?" in body:
        return True
    return any(_is_a_not_a(body, index) for index, char in enumerate(body)
               if char in _ANOT_A_NEGATORS)


def _clause_start(text: str, index: int) -> int:
    """index 所在分句的起点：否定不过逗号/句号作用。"""
    start = 0
    for match in _CLAUSE_SPLIT.finditer(text, 0, index):
        start = match.end()
    return start


def _span_is_question_form(text: str, head: int, word: str) -> bool:
    """命中词里是否含 A 不 A 疑问式的否定字（「不要」在「要不要」里不算否定）。"""
    return any(char in _ANOT_A_NEGATORS and _is_a_not_a(text, head + offset)
               for offset, char in enumerate(word))


def _negation_depth(text: str, index: int) -> int:
    """谓词前紧邻的否定词个数。

    从谓词往前扫，只穿过情态/副词/助词（_NEG_FILLERS）和别的否定词；
    碰到任何实词就停——说明那个否定管的是别的词，不是这里的谓词。
    「要不要 / 有没有」是 A 不 A 疑问式，里面的「不 / 没」不否定。
    """
    start = _clause_start(text, index)
    cursor, depth = index, 0
    while cursor > start:
        for word in _NEGATORS_BY_LEN:
            head = cursor - len(word)
            if head >= start and text[head:cursor] == word:
                if _span_is_question_form(text, head, word):
                    cursor = head          # 疑问式当虚字跳过，不算否定
                    break
                depth += 1
                cursor = head
                break
        else:
            if text[cursor - 1] in _NEG_FILLERS:
                cursor -= 1
                continue
            break
    return depth


def is_negated(text: str, index: int) -> bool:
    """``text[index:]`` 处的谓词是否被前置否定词否定。

    汉语前置否定；双否 = 不否定（「不是不想听」就是要听）。
    """
    text = str(text or "")
    if not 0 <= index < len(text):
        return False
    return _negation_depth(text, index) % 2 == 1


def _positive_hits(text: str, words) -> list[int]:
    """未被否定的命中位置。"""
    return [index for index in _hit_indexes(text, words)
            if not is_negated(text, index)]


def _intensity(text: str, base: float = 0.5) -> float:
    value = base + (0.15 if _has(text, _INTENSIFIERS) else 0.0)
    return round(min(1.0, value), 3)


def emotion_tags(text: str) -> dict:
    """中文口语 → GoEmotions 多标签 + 强度 + 混合标记 + 来由归因。"""
    text = str(text or "")
    scores = {}
    for label, words in EMOTION_ZH.items():
        if label == "neutral":
            continue
        if words and _has(text, words):
            scores[label] = _intensity(text)

    # 「嘴倒甜」按主人要求固定为 amusement + love（口语里是又好笑又被撩到）。
    if "嘴倒甜" in text:
        scores["amusement"] = max(scores.get("amusement", 0.0), 0.62)
        scores["love"] = max(scores.get("love", 0.0), 0.52)

    labels = [
        {"label": label, "intensity": scores[label]}
        for label in sorted(scores, key=lambda k: (-scores[k], k))
    ]
    if not labels:
        return {"labels": [{"label": "neutral", "intensity": 0.0}],
                "mixed": False, "attribution": "",
                "reason_code": "L4.neutral"}

    mixed = (any(item["label"] in POSITIVE_EMOTIONS for item in labels)
             and any(item["label"] in NEGATIVE_EMOTIONS for item in labels))
    if mixed:
        attribution = "情绪复杂"
    elif "love" in scores or "pride" in scores:
        attribution = "被认可"
    elif "caring" in scores:
        attribution = "被关心"
    elif "gratitude" in scores:
        attribution = "想道谢"
    elif any(label in NEGATIVE_EMOTIONS for label in scores):
        attribution = "情绪偏低"
    else:
        attribution = ""
    code = "L4." + "+".join(item["label"] for item in labels)
    return {"labels": labels, "mixed": mixed, "attribution": attribution,
            "reason_code": code}


def emotion_action_hints(emotions) -> list[dict]:
    """聚合后的 L4 情绪 → 暗地反思候选（只产出 memory/mood 家族，永不 ask）。"""
    if not isinstance(emotions, list):
        return []
    hints = []
    seen = set()
    for item in emotions:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "")
        intensity = float(item.get("intensity") or 0.0)
        spec = NEGATIVE_REFLECTION.get(label)
        if not spec or intensity < 0.5 or spec[0] in seen:
            continue
        action, strength, reason = spec
        seen.add(action)
        hints.append({
            "action": action,
            "source": "reflection:emotion",
            "strength": round(min(0.55, strength + 0.1 * (intensity - 0.5)), 3),
            "reason": reason,
            "reason_code": "L4.%s|reflection" % label,
        })
    return hints


_L2_TAG_NOISE = frozenset(("directive", "mention", "praise", "question", "chitchat",
                           "refuse", "critique"))


def _l2(act: str, tags, code: str = "") -> dict:
    """L2 对话行为；命中的额外语义标签（care / refuse…）拼进 reason_code。"""
    extra = [tag for tag in dict.fromkeys(tags or [])
             if tag not in _L2_TAG_NOISE and tag != act]
    base = code or ("L2." + act)
    if extra:
        base += "+" + "+".join(extra)
    return {"act": act, "tags": list(tags or []), "reason_code": base}


def _l3(intent: str, code: str) -> dict:
    return {"intent": intent, "reason_code": code}


def classify_text(text: str) -> dict:
    """L2 对话行为 / L3 意图层级 / L4 情感标签 → 事件类型 + reason_code。

    事件类型只决定候选生成（见 choice.EVENT_CANDIDATES）；回答判定 L1 不在这里。
    """
    text = str(text or "").strip()
    l4 = emotion_tags(text)
    if not text:
        return {"l2": _l2("chitchat", [], "L2.chitchat"),
                "l3": _l3("chitchat.none", "L3.chitchat.none"),
                "l4": l4, "event_type": "user_message", "negated": False,
                "reason_code": "L2.chitchat|L3.chitchat.none|%s" % l4["reason_code"]}

    tags = []
    if _has(text, CARE_WORDS):
        tags.append("care")

    # 1. 明确拒绝 / 推后：不产生点歌候选，只用于清挂起。
    #    「不想听」本身就是否定式，若再被前置否定（「不是不想听」）就要按双否翻回来。
    #    疑问句（「不想听吗？」）不是拒绝，不在这里下结论。
    if _positive_hits(text, REFUSE_WORDS) and not _is_interrogative(text):
        l2 = _l2("chitchat", tags + ["refuse"], "L2.chitchat")
        l3 = _l3("music.decline.none", "L3.music.decline")
        return _result(l2, l3, l4, "music_refuse", negated=True)

    # 2. 批评先于夸奖（「唱得跑调了」同时命中「唱得」）；「不难听」不算批评。
    if _positive_hits(text, CRITIQUE_WORDS):
        l2 = _l2("chitchat", tags + ["critique"], "L2.chitchat")
        l3 = _l3("music.mention.critique", "L3.music.mention")
        return _result(l2, l3, l4, "critique")

    # 3. 真请求（directive）：必须带**未被否定**的请求意图词。
    #    「请勿放歌」「不要唱歌」也命中请求词，但被否定词管住 —— 那是拒绝，不是点歌。
    sing_hits = _hit_indexes(text, MUSIC_SING_REQUEST)
    song_hits = _hit_indexes(text, MUSIC_SONG_REQUEST)
    live_sing = [i for i in sing_hits if not is_negated(text, i)]
    live_song = [i for i in song_hits if not is_negated(text, i)]
    if live_sing or live_song:
        intent = "music.practice.sing" if live_sing else "music.play.song"
        event = "music_sing_request" if live_sing else "music_request"
        l2 = _l2("directive", ["directive"] + tags, "L2.directive")
        l3 = _l3(intent, "L3." + intent)
        return _result(l2, l3, l4, event)
    if (sing_hits or song_hits) and not _is_interrogative(text):
        l2 = _l2("chitchat", tags + ["refuse", "negated"], "L2.chitchat")
        l3 = _l3("music.decline.none", "L3.music.decline")
        return _result(l2, l3, l4, "music_refuse", negated=True)

    # 3.5 被否定的动作谓词 / 同意谓词：「我不唱」「我没答应」「别再放了」。
    #     这里必须先于「提及」判定，否则「我不唱」会被当成 music_mention。
    action_hits = _hit_indexes(text, ACTION_PREDICATES + CONSENT_PREDICATES)
    if (action_hits and not _is_interrogative(text)
            and not _positive_hits(text, ACTION_PREDICATES + CONSENT_PREDICATES)):
        l2 = _l2("chitchat", tags + ["refuse", "negated"], "L2.chitchat")
        l3 = _l3("music.decline.none", "L3.music.decline")
        return _result(l2, l3, l4, "music_refuse", negated=True)

    # 4. 提及 / 夸奖（inform）：永不产生动作候选。
    praise = _has(text, PRAISE_WORDS)
    mention = praise or _has(text, MUSIC_MENTION)
    if mention:
        intent = "music.mention.praise" if praise else "music.mention.none"
        l2 = _l2("mention_praise", ["mention"] + (["praise"] if praise else []) + tags,
                 "L2.mention_praise")
        l3 = _l3(intent, "L3." + intent)
        return _result(l2, l3, l4, "music_mention")

    # 5. 关心（care）：永不产生动作候选。
    if tags:
        l2 = _l2("care", ["care"], "L2.care")
        l3 = _l3("care.physical", "L3.care.physical")
        return _result(l2, l3, l4, "care")

    # 6. 疑问。
    if _has(text, QUESTION_MARKERS):
        l2 = _l2("question", ["question"], "L2.question")
        l3 = _l3("question.general", "L3.question.general")
        return _result(l2, l3, l4, "question")

    # 7. 普通闲聊（范围外兜底）。
    l2 = _l2("chitchat", ["chitchat"], "L2.chitchat")
    l3 = _l3("chitchat.none", "L3.chitchat.none")
    return _result(l2, l3, l4, "user_message")


def _result(l2: dict, l3: dict, l4: dict, event_type: str,
            negated: bool = False) -> dict:
    return {
        "l2": l2,
        "l3": l3,
        "l4": l4,
        "event_type": event_type,
        "negated": bool(negated),
        "reason_code": "%s|%s|%s" % (l2["reason_code"], l3["reason_code"],
                                     l4["reason_code"]),
    }
