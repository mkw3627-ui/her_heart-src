# -*- coding: utf-8 -*-
"""复合情绪短语的确定性数据表（GoEmotions 标签集 + Plutchik 情绪轮）。

本模块只搬"表"，不含任何模型调用、网络访问或第三方依赖。

出处（均已审核并打包到
``chat-2026-11-08-1/audit_oss_tmp/oss_tables_goemotion_plutchik.md``）：

* GoEmotions —— Demszky et al. 2020, arXiv:2005.00547；
  HuggingFace ``google-research-datasets/go_emotions``（Apache 2.0）。
  27 个细粒度情绪标签 + neutral 的原样字段名与顺序取自数据集 features。
* Plutchik 情绪轮 —— Plutchik 1980/2001；28 组 dyad（24 常序 + 4 反向）
  取自 Wikipedia《Emotion classification》§4.6 "Plutchik's wheel of emotions"。

★ 中文译名、标签→八基归类、dyad 中文名均为本项目自拟，不是上述来源的字段或官方译文。
★ 这里保留 her_heart 旧版 MIXED_ZH 的全部词条，且旧词优先（同一标签不被 GoEmotions 译名覆盖），
  保证升级后既有措辞与测试基线不受影响。
"""

from __future__ import annotations

# GoEmotions 27 标签 + neutral（权威顺序）
GOEMOTION_LABELS = (
    "admiration", "amusement", "anger", "annoyance", "approval", "caring",
    "confusion", "curiosity", "desire", "disappointment", "disapproval",
    "disgust", "embarrassment", "excitement", "fear", "gratitude", "grief",
    "joy", "love", "nervousness", "optimism", "pride", "realization",
    "relief", "remorse", "sadness", "surprise", "neutral",
)

# 1a. GoEmotions 标签 → 中文（★本项目自拟译名）
GOEMOTION_ZH = {
    "admiration": "钦佩", "amusement": "逗趣", "anger": "愤怒",
    "annoyance": "烦躁", "approval": "赞许", "caring": "关切",
    "confusion": "困惑", "curiosity": "好奇", "desire": "渴望",
    "disappointment": "失望", "disapproval": "不以为然", "disgust": "厌恶",
    "embarrassment": "尴尬", "excitement": "兴奋", "fear": "害怕",
    "gratitude": "感激", "grief": "悲恸", "joy": "喜悦",
    "love": "爱", "nervousness": "紧张", "optimism": "乐观",
    "pride": "自豪", "realization": "恍然", "relief": "释然",
    "remorse": "懊悔", "sadness": "难过", "surprise": "惊讶",
    "neutral": "平静",
}

# 旧版 MIXED_ZH 原样保留（含英文旧标签与中文同义词）；合并时优先级高于 GoEmotions。
LEGACY_ZH = {
    "happy": "开心", "joy": "开心", "开心": "开心", "高兴": "开心", "愉快": "开心",
    "sad": "难过", "难过": "难过", "伤心": "难过", "低落": "低落",
    "angry": "生气", "生气": "生气", "愤怒": "生气",
    "anxious": "担心", "worried": "担心", "担心": "担心", "焦虑": "担心",
    "uneasy": "不安", "不安": "不安",
    "tired": "累", "疲倦": "累", "疲惫": "累", "困倦": "困",
    "excited": "兴奋", "兴奋": "兴奋",
    "curious": "好奇", "好奇": "好奇",
    "calm": "平静", "neutral": "平静", "平静": "平静", "安定": "平静", "中性": "平静",
    "lonely": "寂寞", "寂寞": "寂寞",
    "sulky": "别扭", "闹别扭": "别扭",
    "frustrated": "受挫", "受挫": "受挫", "沮丧": "沮丧",
}

# 台账里“若出现”的八基英文名（GoEmotions 27 标签本身不含），一并给出中文词。
BASIC_LABELS_ZH = {"trust": "信任", "anticipation": "期待", "hope": "希望"}

# 标签 → 中文词：旧词优先（BASIC_LABELS_ZH 只补缺，不覆盖旧词）。
LABEL_ZH = {**GOEMOTION_ZH, **BASIC_LABELS_ZH, **LEGACY_ZH}

# 1b. 标签 → Plutchik 八基（★本项目自拟归类）。
# GoEmotions 27 标签按台账 1b；台账未列的 admiration 按强度梯归入 trust。
# her_heart 旧标签（GoEmotions 没有）按最接近的八基归类；neutral / calm 不归类。
_LABEL_BASIC = {
    # GoEmotions
    "admiration": "trust", "amusement": "joy", "anger": "anger",
    "annoyance": "anger", "approval": "trust", "caring": "trust",
    "confusion": "surprise", "curiosity": "anticipation", "desire": "anticipation",
    "disappointment": "sadness", "disapproval": "disgust", "disgust": "disgust",
    "embarrassment": "fear", "excitement": "joy", "fear": "fear",
    "gratitude": "trust", "grief": "sadness", "joy": "joy",
    "love": "trust", "nervousness": "fear", "optimism": "anticipation",
    "pride": "anticipation", "realization": "surprise", "relief": "anticipation",
    "remorse": "sadness", "sadness": "sadness", "surprise": "surprise",
    "neutral": "",
    # 台账里“若出现”的八基英文名
    "trust": "trust", "anticipation": "anticipation", "hope": "anticipation",
    # her_heart 旧标签
    "happy": "joy", "sad": "sadness", "angry": "anger", "anxious": "fear",
    "worried": "fear", "uneasy": "fear", "tired": "sadness", "excited": "joy",
    "curious": "anticipation", "calm": "", "lonely": "sadness",
    "sulky": "anger", "frustrated": "anger",
}

PLUTCHIK_BASIC = dict(_LABEL_BASIC)
# 中文词也直接可归基：由上面的标签译名反推（如 开心→joy、担心→fear）。
for _label, _basic in _LABEL_BASIC.items():
    _zh = LABEL_ZH.get(_label)
    if _zh and _basic and _zh not in PLUTCHIK_BASIC:
        PLUTCHIK_BASIC[_zh] = _basic
# 八基本身的中文名，以及台账未覆盖但旧表会产出的词。
PLUTCHIK_BASIC.update({
    "喜悦": "joy", "信任": "trust", "恐惧": "fear", "惊讶": "surprise",
    "悲伤": "sadness", "厌恶": "disgust", "愤怒": "anger", "期待": "anticipation",
    "困": "sadness",
})

# 2. 八基强度梯（温和 / 基本 / 强烈），★中文为本项目自拟译名。
INTENSITY_ZH = {
    "joy": ("宁静", "喜悦", "狂喜"),
    "trust": ("接纳", "信任", "钦佩"),
    "fear": ("忧虑", "恐惧", "惊恐"),
    "surprise": ("分神", "惊讶", "惊叹"),
    "sadness": ("沉思", "悲伤", "悲恸"),
    "disgust": ("厌倦", "厌恶", "憎恶"),
    "anger": ("烦躁", "愤怒", "暴怒"),
    "anticipation": ("兴趣", "期待", "警觉"),
}

# 3/4. Plutchik dyads：无序八基对 → 中文组合名（24 常序 + 4 反向，共 28 组）。
# ★中文组合名为本项目自拟译名；英文原名为 Plutchik / Wikipedia 表内名称。
DYAD_ZH = {
    frozenset(("anticipation", "joy")): "乐观",            # Optimism
    frozenset(("anticipation", "trust")): "希望",          # Hope
    frozenset(("anticipation", "fear")): "焦虑",           # Anxiety
    frozenset(("joy", "trust")): "爱",                     # Love
    frozenset(("joy", "fear")): "内疚",                    # Guilt
    frozenset(("joy", "surprise")): "欣喜",                # Delight
    frozenset(("trust", "fear")): "顺从",                  # Submission
    frozenset(("trust", "surprise")): "好奇",              # Curiosity
    frozenset(("trust", "sadness")): "多愁善感",            # Sentimentality
    frozenset(("fear", "surprise")): "敬畏",               # Awe
    frozenset(("fear", "sadness")): "绝望",                # Despair
    frozenset(("fear", "disgust")): "羞耻",                # Shame
    frozenset(("surprise", "sadness")): "不满",            # Disapproval
    frozenset(("surprise", "disgust")): "不信",            # Unbelief
    frozenset(("surprise", "anger")): "愤慨",              # Outrage
    frozenset(("sadness", "disgust")): "懊悔",             # Remorse
    frozenset(("sadness", "anger")): "嫉妒",               # Envy
    frozenset(("sadness", "anticipation")): "悲观",        # Pessimism
    frozenset(("disgust", "anger")): "轻蔑",               # Contempt
    frozenset(("disgust", "anticipation")): "愤世",        # Cynicism
    frozenset(("disgust", "joy")): "病态",                 # Morbidness
    frozenset(("anger", "anticipation")): "攻击性",        # Aggressiveness
    frozenset(("anger", "joy")): "自豪",                   # Pride
    frozenset(("anger", "trust")): "支配",                 # Dominance
    # 反向组合（四瓣相对）
    frozenset(("joy", "sadness")): "苦乐参半",             # Bittersweetness
    frozenset(("trust", "disgust")): "矛盾心态",           # Ambivalence
    frozenset(("fear", "anger")): "僵住",                  # Frozenness
    frozenset(("surprise", "anticipation")): "困惑",       # Confusion
}

__all__ = [
    "GOEMOTION_LABELS", "GOEMOTION_ZH", "LEGACY_ZH", "LABEL_ZH",
    "PLUTCHIK_BASIC", "INTENSITY_ZH", "DYAD_ZH",
]
