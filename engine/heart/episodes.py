# -*- coding: utf-8 -*-
"""情绪片段层：生成 / 喂养 / 衰减 / 残留（PLAN 5 H04）。

一条 EmotionEpisode = 「一件事 + 一种情绪 + 一个作用对象」，有强度、有半衰期、
会结束；结束后留下一点余温（residue），由 ``choice`` 写进现有 ``doubts``。

纯函数，不读文件 / 时钟 / 全局随机；``now`` 由调用方给，随机不在本片使用（H05 起）。

硬约束（PLAN 第 1 节 / H02 复审义务）：
- 来源必须是**真实信号**：本模块不编造事件，只读 ``signals``；
- 探针 / 合成发言产生的片段必须 ``synthetic=True`` —— [S11] 据此拦明面动作，
  ``probe.purge`` 据此清理；真实与合成片段**不合并**（``synthetic`` 是片段身份
  的一部分），来源标记从生成到结束都不会被喂养改写；
- 同一句（同 event ts + 同原文）只喂一次：按 evidence 里的结构键去重，
  重复投递不会无限加强同一段情绪。
"""
from __future__ import annotations

from ..judge import NEGATIVE_EMOTIONS, POSITIVE_EMOTIONS
from .schema import (
    EMOTIONS,
    MAX_EPISODES,
    MAX_EVIDENCE,
    MIN_HALF_LIFE_S,
    normalize_episode,
    rng_for,
)

# 情绪强度跌破这条线 = 这段情绪结束了（留下余温）。
END_LINE = 0.05

# 冷战上限（H12）只看负面情绪：开心不需要「冷下来」。
COLD_EMOTIONS = frozenset(name for name in EMOTIONS if name != "joy")

# 测试来源的记账标记：合成片段（synthetic=True）的每一条心理记录都带它，
# 真实片段不带。片段生成（appraise）、阶段转移 / 重新点燃（advance）共用同一句，
# 内心日志里合成与真实一眼可辨（AUDIT_H05 §4-1，与 H02「按念头来源判断」同一条原则）。
SYNTHETIC_MARK = "（测试输入，只在心里，不会说出口）"

# 同一段情绪（同 emotion + cause）再次被同一来源喂一次的增量，按基础强度取比例。
FEED_RATIO = 0.35

# H15 心思回灌：结果 verdict → 喂养 / 削弱这段情绪。两种都沿用 appraise 的同一
# 比例，不另起一套数值；`mismatch` 是真喂（翻到对不上，情绪更实），`match` 是
# 松开（翻到原话，发现没那么糟）。
THOUGHT_FEED_VERDICTS = ("strengthen", "mismatch")
THOUGHT_WEAKEN_VERDICTS = ("weaken", "match")
# 只有这两类结果的原话能进 frame["evidence"]：真实聊天 / 活动记录。imagine、
# self.check、diary、replay 的结果可以影响 inner / verdict，但永不当作「原话」。
EVIDENCE_KINDS = ("recall.chat", "recall.timeline")
EVIDENCE_SOURCES = ("chat", "timeline")
# 状态型信号（等回应 / 久未见面 / 证据对不上）按时间分桶去重：同一桶内只喂一次。
_STATE_BUCKET_S = 600.0
_GAP_BUCKET_S = 900.0
# 「很久没理我」的判定线（秒）。这是规则表，不是调参：半小时没动静才算想念。
LONG_GAP_S = 1800.0

# 半衰期（秒）：未乘性格前的基准。生气 / 委屈 / 嫉妒这类「感情类」本身更长。
HALF_LIFE_BASE_S = {
    "joy": 20 * 60,
    "anger": 45 * 60,
    "hurt": 90 * 60,
    "sadness": 75 * 60,
    "longing": 30 * 60,
    "jealousy": 60 * 60,
    "worry": 40 * 60,
}
DEFAULT_HALF_LIFE_S = 45 * 60
# 记仇度 → 半衰期倍率：0.6 ~ 1.4（规则表；高记仇不是「冷却」，是忘得慢）。
GRUDGE_FACTOR_LOW = 0.6
GRUDGE_FACTOR_HIGH = 1.4
# 感情类片段（会写进 doubts.EMOTIONAL）多留一会儿；其余按普通时长。
EMOTIONAL_FACTOR = 1.5

# 结束余温：占该情绪基础强度的比例。开心不留「余温」（没有可记挂的事）。
RESIDUE_RATIO = {
    "joy": 0.0,
    "anger": 0.22,
    "hurt": 0.25,
    "sadness": 0.20,
    "longing": 0.12,
    "jealousy": 0.22,
    "worry": 0.15,
}

# 否定 L4 标签（主人这句话本身带着的负面情绪）→ 难过。
_NEGATIVE_LABELS = frozenset((
    "annoyance", "disapproval", "anger", "disgust", "sadness",
    "disappointment", "remorse", "embarrassment",
))

# signals → (emotion, cause, target, kind, base_intensity, evidence)
# 模板里的 {text} / {mention} / {action} 由触发源填；evidence 是「真实信号」原文，
# 不带任何推测。改规则只改这张表，不改流程。
APPRAISAL_RULES = {
    # 他说的和看到的对不上：生气 + 委屈，两段并存（PLAN 5 H04）。
    "evidence_mismatch": (
        ("anger", "他说的和看到的对不上", "owner", "emotional", 0.62,
         "timeline:evidence_match=mismatch"),
        ("hurt", "被瞒着的委屈", "owner", "emotional", 0.50,
         "timeline:evidence_match=mismatch"),
    ),
    "other_mention": (
        ("jealousy", "主人提到了{mention}", "other", "emotional", 0.50,
         "chat:{text}"),
    ),
    "critique": (
        ("hurt", "他说的话让我难受", "owner", "emotional", 0.45,
         "chat:{text}"),
    ),
    "negative_label": (
        ("sadness", "他说的话让我难受", "owner", "emotional", 0.40,
         "chat:{text}"),
    ),
    "pending_ask": (
        ("longing", "在等主人回应「{action}」", "owner", "other", 0.35,
         "waits:{action}"),
    ),
    "joy_greet": (
        ("joy", "主人回来了", "owner", "other", 0.50, "chat:{text}"),
    ),
    "joy_praise": (
        ("joy", "主人夸我", "owner", "other", 0.55, "chat:{text}"),
    ),
    "joy_loyal": (
        ("joy", "主人还站在我这边", "owner", "other", 0.50, "signal:loyal_hit"),
    ),
    "care": (
        ("joy", "主人关心我", "owner", "other", 0.45, "chat:{text}"),
    ),
    "longing_gap": (
        ("longing", "主人好久没理我", "owner", "other", 0.30,
         "timeline:gap_seconds={gap}"),
    ),
}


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


def half_life(emotion, traits, kind="other"):
    """这条情绪能持续多久（秒）：情绪类型 × 记仇度 × 感情类。规则表，不调参。"""
    base = HALF_LIFE_BASE_S.get(str(emotion or ""), DEFAULT_HALF_LIFE_S)
    grudge = _trait(traits, "grudge")
    factor = GRUDGE_FACTOR_LOW + (GRUDGE_FACTOR_HIGH - GRUDGE_FACTOR_LOW) * grudge
    if str(kind or "") == "emotional":
        factor *= EMOTIONAL_FACTOR
    return max(MIN_HALF_LIFE_S, round(float(base) * factor, 1))


def _evidence_key(kind, value):
    """结构去重键（存放在 evidence 条目的 ``key|原文`` 前半段）。

    键里只允许 ``:`` / ``@`` / 数字 / 文字：``|`` 是 evidence 条目的分隔符，
    键里出现它会截断比较（H04 首版踩过：同一个等待信号每拍都被喂一次）。
    """
    safe = str(value).replace("|", "/")
    return "%s@%s" % (kind, safe)


def _key_of(evidence_item):
    return str(evidence_item or "").split("|", 1)[0]


def _has_key(episode, key):
    return any(_key_of(item) == key for item in episode.get("evidence") or [])


def _append_evidence(episode, key, text):
    items = list(episode.get("evidence") or [])
    items.append("%s|%s" % (key, str(text)[:100]))
    episode["evidence"] = items[-MAX_EVIDENCE:]


def _new_id(heart, now, emotion, seq):
    """非空且唯一的片段 id（H02 复审义务）。同一秒内多段也不撞。"""
    taken = {str(ep.get("id")) for ep in heart.get("episodes") or []
             if isinstance(ep, dict)}
    base = "ep_%d_%s" % (int(max(0.0, now)), str(emotion or "mood"))
    candidate = base if seq <= 0 else "%s_%d" % (base, seq)
    suffix = 1
    while candidate in taken:
        candidate = "%s_%d" % (base, suffix)
        suffix += 1
    return candidate


def _event_key(text_item):
    ts = _num(text_item.get("ts"), 0.0)
    text = str(text_item.get("text") or "").strip()
    if ts > 0:
        # 按 event ts 去重：同一条消息被重复投递多少次都只喂一次。
        return _evidence_key("chat", "%.3f" % ts)
    return _evidence_key("chat", "text:%s" % text[:32])


def _state_key(rule, now, bucket_s=_STATE_BUCKET_S):
    return _evidence_key("signal", "%s|%d" % (rule, int(max(0.0, now) // bucket_s)))


def _rule_candidates(rule, ctx):
    """取一条规则的 (emotion, cause, target, kind, base, evidence) 并渲染模板。"""
    out = []
    for emotion, cause, target, kind, base, evidence in APPRAISAL_RULES.get(rule, ()):
        try:
            cause_text = str(cause).format(**ctx)
            evidence_text = str(evidence).format(**ctx)
        except (KeyError, IndexError, ValueError):
            cause_text = str(cause)
            evidence_text = str(evidence)
        out.append({
            "rule": rule,
            "emotion": emotion,
            "cause": cause_text[:80],
            "target": target,
            "kind": kind,
            "base": _clamp(_num(base, 0.4), 0.0, 1.0),
            "evidence": evidence_text[:100],
        })
    return out


def _no_anger_gate(signals):
    """强度档门（H12）：他在上班、时间线又对得上 → 合理，不上火。

    返回一句原因（给 inner）；不满足返回空串。规则本身放一处在
    ``_candidates`` 里挡 anger 候选，避免新旧规则各写一份。
    """
    sig = signals if isinstance(signals, dict) else {}
    if str(sig.get("owner_state") or "").strip().lower() != "working":
        return ""
    if str(sig.get("evidence_match") or "").strip().lower() != "match":
        return ""
    return "他在上班，时间线又对得上（合理）"


def _candidates(signals, now):
    """signals → 本拍所有「值得起一段情绪」的候选（真实信号，不猜）。"""
    sig = signals if isinstance(signals, dict) else {}
    out = []

    if str(sig.get("evidence_match") or "") == "mismatch":
        ctx = {"text": "evidence_match=mismatch"}
        for cand in _rule_candidates("evidence_mismatch", ctx):
            cand["key"] = _state_key("evidence_mismatch", now)
            cand["synthetic"] = False
            out.append(cand)

    mention = str(sig.get("other_mention") or "").strip()
    if mention:
        ctx = {"mention": mention, "text": mention}
        for cand in _rule_candidates("other_mention", ctx):
            cand["key"] = _state_key("other_mention", now)
            cand["synthetic"] = False
            out.append(cand)

    if sig.get("loyal_hit"):
        ctx = {"text": ""}
        for cand in _rule_candidates("joy_loyal", ctx):
            cand["key"] = _state_key("joy_loyal", now)
            cand["synthetic"] = False
            out.append(cand)

    pending = sig.get("pending_ask")
    if isinstance(pending, dict) and pending.get("action"):
        ctx = {"action": str(pending.get("action")), "text": ""}
        for cand in _rule_candidates("pending_ask", ctx):
            cand["key"] = _state_key("pending_ask", now)
            cand["synthetic"] = False
            out.append(cand)

    gap = _num(sig.get("gap_seconds"), 0.0)
    if gap >= LONG_GAP_S and bool(sig.get("at_computer", True)):
        ctx = {"gap": int(gap), "text": ""}
        for cand in _rule_candidates("longing_gap", ctx):
            cand["key"] = _state_key("longing_gap", now, _GAP_BUCKET_S)
            cand["synthetic"] = False
            out.append(cand)

    for item in sig.get("user_texts") or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        event_type = str(item.get("event_type") or "").strip().lower()
        labels = [label for label in (item.get("labels") or [])
                  if isinstance(label, dict)]
        synthetic = bool(item.get("synthetic"))
        ctx = {"text": text}
        rule = ""
        if event_type == "critique":
            rule = "critique"
        elif event_type == "care":
            rule = "care"
        elif event_type in ("user_greet", "praise"):
            rule = "joy_greet" if event_type == "user_greet" else "joy_praise"
        elif any(str(label.get("label") or "") in _NEGATIVE_LABELS
                 and _num(label.get("intensity"), 0.0) >= 0.5 for label in labels):
            rule = "negative_label"
        if not rule:
            continue
        key = _event_key(item)
        for cand in _rule_candidates(rule, ctx):
            cand["key"] = key
            cand["synthetic"] = synthetic
            out.append(cand)
    # H12 强度档门：合理的不生气 —— 挡的是「anger」这一类，其它情绪照常。
    if _no_anger_gate(sig):
        out = [cand for cand in out if str(cand.get("emotion") or "") != "anger"]
    return out


def _find_episode(heart, cand):
    """按 (emotion, cause, target, synthetic) 找同源片段。

    ``synthetic`` 是片段身份的一部分（H04 返工，AUDIT_H04 §3-a）：真实情绪和
    测试输入各走各的片段，合并喂养永远不会改写来源标记 —— 否则「合成先、真实后」
    会把一段真实的委屈标成合成，衰减结束后被直接丢掉，余温写不进 doubts。
    """
    for episode in heart.get("episodes") or []:
        if not isinstance(episode, dict):
            continue
        if (str(episode.get("emotion")) == cand["emotion"]
                and str(episode.get("cause")) == cand["cause"]
                and str(episode.get("target")) == cand["target"]
                and bool(episode.get("synthetic")) == bool(cand["synthetic"])):
            return episode
    return None


def _drop_weakest(heart):
    episodes = [ep for ep in heart.get("episodes") or [] if isinstance(ep, dict)]
    if not episodes:
        return None
    weakest = min(episodes, key=lambda ep: _num(ep.get("intensity"), 0.0))
    heart["episodes"] = [ep for ep in episodes if ep is not weakest]
    return weakest


def appraise(heart, signals, traits, now):
    """[S3] 新生 / 喂养：返回给人看的 inner 句子列表（不写 frame）。"""
    now = max(0.0, _num(now, 0.0))
    episodes = heart.setdefault("episodes", [])
    inner = []
    gate = _no_anger_gate(signals)
    if gate:
        inner.append("强度档门：%s → 这一拍不生成 anger" % gate)
    for cand in _candidates(signals, now):
        existing = _find_episode(heart, cand)
        if existing is not None:
            if _has_key(existing, cand["key"]):
                continue  # 同一句 / 同一个信号桶已经喂过：结构去重
            old_intensity = _num(existing.get("intensity"), 0.0)
            step = max(0.04, round(cand["base"] * FEED_RATIO, 3))
            new_intensity = _clamp(old_intensity + step, 0.0, 1.0)
            existing["intensity"] = round(new_intensity, 4)
            existing["peak"] = round(max(_num(existing.get("peak"), 0.0),
                                         new_intensity), 4)
            existing["last_fed_at"] = round(now, 3)
            _append_evidence(existing, cand["key"], cand["evidence"])
            inner.append("同一件事又压上来：%s %.2f → %.2f"
                         % (cand["emotion"], old_intensity, new_intensity))
            continue

        if len(episodes) >= MAX_EPISODES:
            dropped = _drop_weakest(heart)
            episodes = heart["episodes"]
            if dropped is not None:
                inner.append("心里的情绪太多，最弱的一段（%s）先放下了"
                             % str(dropped.get("emotion") or "?"))

        episode = normalize_episode({
            "id": _new_id(heart, now, cand["emotion"], len(episodes)),
            "emotion": cand["emotion"] if cand["emotion"] in EMOTIONS else "worry",
            "cause": cand["cause"],
            "target": cand["target"],
            "kind": cand["kind"],
            "evidence": ["%s|%s" % (cand["key"], cand["evidence"])],
            "intensity": cand["base"],
            "peak": cand["base"],
            "phase": "spark",
            "born_at": now,
            "last_fed_at": now,
            "phase_since": now,
            "half_life_s": half_life(cand["emotion"], traits, cand["kind"]),
            "residue": round(cand["base"] * RESIDUE_RATIO.get(cand["emotion"], 0.15), 4),
            "synthetic": bool(cand["synthetic"]),
        })
        if episode is None:
            continue
        episodes.append(episode)
        inner.append("心里新起一段%s（%s）：强度 %.2f，半衰期 %d 分钟%s"
                     % (cand["emotion"], cand["cause"], cand["base"],
                        int(round(_num(episode.get("half_life_s")) / 60.0)),
                        SYNTHETIC_MARK if cand["synthetic"] else ""))
    return inner


# ── 心思回灌（H15）────────────────────────────────────────────────────
def _result_items(result):
    return [item for item in result.get("items") or [] if isinstance(item, dict)]


def _episode_for_result(heart, result):
    """结果落到哪一段情绪：优先 ``episode_id`` / ``req_id`` 尾部的片段 id。

    旧结果 / 手工结果没带来处时落到**当前最强的一段真实片段**（主导片段）；
    合成片段永远不做回灌对象。
    """
    episodes = [ep for ep in heart.get("episodes") or [] if isinstance(ep, dict)]
    wanted = str(result.get("episode_id") or "").strip()
    if not wanted:
        req_id = str(result.get("req_id") or "").strip()
        if ":" in req_id:
            wanted = req_id.rsplit(":", 1)[-1].strip()
    if wanted:
        for episode in episodes:
            if str(episode.get("id") or "") == wanted:
                return episode
    real = [episode for episode in episodes if not episode.get("synthetic")]
    if not real:
        return None
    return max(real, key=lambda episode: _num(episode.get("intensity"), 0.0))


def _is_mismatch_origin(episode):
    """这段情绪是不是「他说的和看到的对不上」起的（H04 留的结构标记）。"""
    return any("evidence_match=mismatch" in str(item)
               for item in episode.get("evidence") or [])


def _chat_quotes(episode):
    """片段里记下的主人原话（只取 ``chat@`` 结构化键的 evidence 条目）。"""
    quotes = []
    for entry in episode.get("evidence") or []:
        key, _sep, value = str(entry).partition("|")
        if not key.startswith("chat@"):
            continue
        text = str(value).strip()
        if text.startswith("chat:"):
            text = text[len("chat:"):].strip()
        if len(text) >= 2:
            quotes.append(text)
    return quotes


def _matches_chat_quote(episode, items):
    """翻聊天翻到的是不是**这段情绪本来就记着的那句原话**。"""
    quotes = _chat_quotes(episode)
    if not quotes:
        return False
    for item in items:
        text = str(item.get("text") or "").strip()
        if len(text) < 2:
            continue
        for quote in quotes:
            if quote == text or quote in text or text in quote:
                return True
    return False


def _replay_polarity(result):
    """重判原话的情绪走向：negative / positive / ""（中性或没标签）。"""
    for item in _result_items(result):
        labels = item.get("labels")
        if not isinstance(labels, dict):
            continue
        l4 = labels.get("l4") if isinstance(labels.get("l4"), dict) else labels
        negative = positive = False
        for label in l4.get("labels") or []:
            if not isinstance(label, dict):
                continue
            name = str(label.get("label") or "")
            if _num(label.get("intensity"), 0.0) < 0.5:
                continue
            if name in NEGATIVE_EMOTIONS:
                negative = True
            elif name in POSITIVE_EMOTIONS:
                positive = True
        if negative:
            return "negative"
        if positive:
            return "positive"
    return ""


def _text_related(text, targets):
    """两段文字有没有「可判定的关联」：互相包含，或至少连续两字重叠。"""
    text = str(text or "").strip()
    if len(text) < 2:
        return False
    for target in targets:
        target = str(target or "").strip()
        if len(target) < 2:
            continue
        if text in target or target in text:
            return True
        for index in range(len(text) - 1):
            if text[index:index + 2] in target:
                return True
    return False


def _timeline_related(episode, items):
    """活动记录与这段情绪是否相关（返工第二轮：timeline 也要相关性前提）。

    两条结构入口，任一成立才算相关：

    1. **内容相关**：活动记录的 app/title/media 文本（``text``）与片段 cause 或
       片段记着的 ``chat@`` 原话至少连续两字重叠；
    2. **时间相关**：记录发生在片段 ``born_at`` 之前、且不早于一个半衰期内——
       即「当初对不上时看到的那条记录」，不是事后随便翻到的其它活动。

    都没有的无关记录（例如「他在打游戏」）只按普通真实记录加强，不判 mismatch。
    """
    cause = str(episode.get("cause") or "").strip()
    targets = ([cause] if cause else []) + _chat_quotes(episode)
    born = _num(episode.get("born_at"), 0.0)
    life = _num(episode.get("half_life_s"), 0.0)
    for item in items:
        if _text_related(item.get("text"), targets):
            return True
        ts = _num(item.get("ts"), 0.0)
        if ts > 0 and born > 0 and life > 0 and 0.0 <= born - ts <= life:
            return True
    return False


def _derive_verdict(result, episode):
    """``verdict`` 缺省 / neutral 时，按结果种类与片段结构细判（H15）。

    - recall.chat：翻到片段记着的原话 → 片段是 mismatch 起源则 `mismatch`
      （确认对不上），否则 `match`；没命中原话的真实记录 → `strengthen`
      （不构成「对不上」，绝不转 flare）；
    - recall.timeline：同样先判相关（内容重叠 / 时间在片段诞生前一个半衰期内），
      相关的活动记录对 mismatch 起源片段 → `mismatch`；无关记录 → `strengthen`；
    - recall.diary：想他（longing）时才加强；
    - replay：重判出负面 → strengthen，正面 → match；
    - imagine / self.check：只进内心，不改情绪。

    显式的 strengthen / weaken / mismatch / match 一律优先，宿主将来可以细判。
    返工 3-A / 第二轮：`mismatch` 不再对 mismatch 起源片段无条件成立，聊天与活动
    记录都必须先与片段有可判定的关联；无关记录只按普通真实记录加强。
    """
    explicit = str(result.get("verdict") or "").strip().lower()
    if explicit in THOUGHT_FEED_VERDICTS + THOUGHT_WEAKEN_VERDICTS:
        return explicit
    if not result.get("ok"):
        return "neutral"
    items = _result_items(result)
    if not items:
        return "neutral"
    kind = str(result.get("kind") or "").strip()
    if kind in EVIDENCE_KINDS:
        if _matches_chat_quote(episode, items):
            return "mismatch" if _is_mismatch_origin(episode) else "match"
        # 活动记录是「看到的事实」那一侧：只有与片段相关的记录（内容重叠，或
        # 记录就在片段诞生前一个半衰期内）才算回到当初对不上的证据源；事后翻到
        # 的无关活动记录不会走这里。
        if (kind == "recall.timeline" and _is_mismatch_origin(episode)
                and _timeline_related(episode, items)):
            return "mismatch"
        return "strengthen"
    if kind == "recall.diary":
        return "strengthen" if str(episode.get("emotion") or "") == "longing" else "neutral"
    if kind == "replay":
        polarity = _replay_polarity(result)
        if polarity == "negative":
            return "strengthen"
        if polarity == "positive":
            return "match"
    return "neutral"


def _evidence_items(result):
    """可引用原话：只收 recall.chat / recall.timeline 里 source=chat/timeline 的真实条目。"""
    if not result.get("ok"):
        return []
    if str(result.get("kind") or "").strip() not in EVIDENCE_KINDS:
        return []
    out = []
    for item in _result_items(result):
        source = str(item.get("source") or "").strip().lower()
        if source not in EVIDENCE_SOURCES:
            continue
        quote = str(item.get("quote") or item.get("text") or "").strip()
        if not quote:
            continue
        out.append({
            "quote": quote[:120],
            "ts": round(_num(item.get("ts"), 0.0), 3),
            "source": source,
        })
    return out


def _feed_step(episode):
    """喂养 / 削弱一步：沿用 appraise 的 ``基础强度 × FEED_RATIO``，最小 0.04。"""
    base = max(_num(episode.get("peak"), 0.0),
               _num(episode.get("intensity"), 0.0))
    return max(0.04, round(base * FEED_RATIO, 3))


def apply_thoughts(heart, results, now):
    """[S4] 上一拍的心思结果 → 喂养 / 削弱片段、可引用原话、外漏档。

    返回 ``{"inner": [...], "evidence": [...], "note": ""}``；只改 ``heart`` 里的
    片段强度 / 阶段，不生成任何新动作，也不新增 ``speak.*`` 来源。

    外漏三档只看结构：

    1. **只记心里**（默认）：没有可引用原话，结果只写 inner；
    2. **下一句带一句**：有可引用原话且不是当拍触发 → 返回 note，由 step 写进
       这一拍 speak 候选的 ``reason``（「刚翻了以前的聊天」），不是念搜索结果；
    3. **立刻触发**：``mismatch`` 且片段正在 ``holding``（憋着）→ 当拍转 ``flare``，
       ``phase_since=now`` 让 [S5] 不再抽一次转移。``imagine`` / ``self.check``
       的内容既不进 evidence，也不进 spec。
    """
    heart = heart if isinstance(heart, dict) else {}
    now = round(max(0.0, _num(now, 0.0)), 3)
    rows = [item for item in results or [] if isinstance(item, dict)]
    inner = []
    evidence = []
    seen = set()
    triggered = False
    weakened = 0
    strengthened = 0
    for result in rows:
        if result.get("synthetic"):
            continue
        episode = _episode_for_result(heart, result)
        if episode is None or episode.get("synthetic"):
            continue
        # 原话先收：即使这一条没改变情绪，真实聊天记录也可以被下一句引用。
        for item in _evidence_items(result):
            key = (item["source"], item["quote"])
            if key in seen:
                continue
            seen.add(key)
            evidence.append(item)
        verdict = _derive_verdict(result, episode)
        step = _feed_step(episode)
        old = _num(episode.get("intensity"), 0.0)
        phase = str(episode.get("phase") or "")
        if verdict in THOUGHT_FEED_VERDICTS:
            new = _clamp(old + step, 0.0, 1.0)
            episode["intensity"] = round(new, 4)
            episode["peak"] = round(max(_num(episode.get("peak"), 0.0), new), 4)
            episode["last_fed_at"] = now
            strengthened += 1
            inner.append("心思回灌：%s 把「%s」喂了一口 %.2f → %.2f"
                         % (verdict, str(episode.get("cause") or "?"), old, new))
            if verdict == "mismatch" and phase == "holding":
                episode["phase"] = "flare"
                episode["phase_since"] = now
                triggered = True
                inner.append("心思回灌：翻到对不上，正憋着（holding）→ 立刻转 flare，"
                             "憋不住了")
            elif verdict == "mismatch":
                inner.append("心思回灌：翻到对不上，但还不到憋不住的时候（%s）→ 先记心里"
                             % (phase or "?"))
        elif verdict in THOUGHT_WEAKEN_VERDICTS:
            new = _clamp(old - step, 0.0, 1.0)
            episode["intensity"] = round(new, 4)
            episode["last_fed_at"] = now
            weakened += 1
            inner.append("心思回灌：%s 让「%s」松开一点 %.2f → %.2f"
                         % (verdict, str(episode.get("cause") or "?"), old, new))
        else:
            inner.append("心思回灌：%s 没有改变这段情绪（只记心里）"
                         % (str(result.get("kind") or "?")))
    # 外漏档 2：有真实原话、这一拍也没有当场触发 → 下一次开口带一句由头。
    note = "刚翻了以前的聊天" if evidence and not triggered else ""
    if evidence and triggered:
        inner.append("外漏档：立刻触发（不再往下一句加由头）")
    elif note:
        inner.append("外漏档：有可引用原话（下一句开口时带一句由头）")
    elif strengthened or weakened:
        inner.append("外漏档：只记心里（没有可引用原话）")
    return {"inner": inner,
            "evidence": evidence[:MAX_EVIDENCE],
            "note": note}


def decay(heart, now):
    """[S5] 按半衰期衰减；跌破结束线的片段移除并产出 residue_requests。

    用 ``heart["last_step_at"]``（上一拍的 now）当衰减游标：本拍新生 / 本拍刚喂过的
    片段不衰减，其余按真实间隔衰减 —— 不重复扣、也不会漏扣。
    """
    now = max(0.0, _num(now, 0.0))
    since = _num(heart.get("last_step_at"), 0.0)
    dt = now - since if since > 0 else 0.0
    requests = []
    kept = []
    for episode in heart.get("episodes") or []:
        if not isinstance(episode, dict):
            continue
        if dt > 0 and _num(episode.get("born_at"), 0.0) < now \
                and _num(episode.get("last_fed_at"), 0.0) < now:
            hl = _num(episode.get("half_life_s"), 0.0)
            if hl > 0:
                factor = 0.5 ** (dt / hl)
                episode["intensity"] = round(
                    _clamp(_num(episode.get("intensity"), 0.0) * factor, 0.0, 1.0), 4)
        if _num(episode.get("intensity"), 0.0) >= END_LINE:
            kept.append(episode)
            continue
        # 结束了：合成片段直接丢掉（不记账）；开心不留余温；其余留下 residue。
        if episode.get("synthetic") or str(episode.get("emotion")) == "joy":
            continue
        residue = _num(episode.get("residue"), 0.0)
        if residue <= 0:
            continue
        requests.append({
            "kind": str(episode.get("kind") or "other"),
            "topic": str(episode.get("cause") or ""),
            "degree_step": round(residue, 4),
            "emotion": str(episode.get("emotion") or ""),
            "episode_id": str(episode.get("id") or ""),
        })
    heart["episodes"] = kept
    return requests


# ── 护栏（H12）────────────────────────────────────────────────────────
def enforce_cold_limit(heart, max_hours, now):
    """[S5] 冷战上限：负面片段冷了超过 ``max_hours`` → 强制软化。

    规则，不是调参：上限来自 ``heart.max_cold_hours``（默认 12 小时）。
    只动阶段，强度 / 半衰期 / 证据都不改；``phase_since`` 记本拍，保证同一拍
    不会在 ``advance`` 里被再抽一次转移。
    """
    now = round(max(0.0, _num(now, 0.0)), 3)
    hours = _num(max_hours, 0.0)
    if hours <= 0.0:
        return []
    limit_s = hours * 3600.0
    inner = []
    for episode in heart.get("episodes") or []:
        if not isinstance(episode, dict):
            continue
        emotion = str(episode.get("emotion") or "")
        if emotion not in COLD_EMOTIONS:
            continue
        phase = str(episode.get("phase") or "")
        if phase in ("softening", "aftertaste"):
            continue
        # H15：[S4] 刚因「翻到对不上 + 正憋着」当拍转成 flare 的片段，不再按
        # 「冷得太久」压回 softening —— 新信息刚把火点起来，这一拍由它说了算。
        if (phase == "flare"
                and _num(episode.get("phase_since"), 0.0) >= now):
            continue
        if _num(episode.get("intensity"), 0.0) < END_LINE:
            continue
        born = _num(episode.get("born_at"), 0.0)
        if born <= 0.0:
            continue
        cold_s = now - born
        if cold_s < limit_s:
            continue
        episode["phase"] = "softening"
        episode["phase_since"] = now
        mark = SYNTHETIC_MARK if episode.get("synthetic") else ""
        inner.append(
            "冷战上限：%s「%s」已经冷了 %.1f 小时（上限 %.1f 小时）→ 强制转 "
            "softening，不再耗着%s"
            % (emotion, str(episode.get("cause") or "?"),
               cold_s / 3600.0, hours, mark))
    return inner


def reconcile_soften(heart, now):
    """和好（H12）：负面片段从 flare / holding / ruminating 松到 softening。

    本拍因「求和这句话」新起的片段（``born_at >= now``）不硬转，让它走正常
    生成与衰减；已经在 softening / aftertaste 的也不重复写。
    """
    now = round(max(0.0, _num(now, 0.0)), 3)
    inner = []
    for episode in heart.get("episodes") or []:
        if not isinstance(episode, dict):
            continue
        emotion = str(episode.get("emotion") or "")
        if emotion not in COLD_EMOTIONS:
            continue
        phase = str(episode.get("phase") or "")
        if phase in ("softening", "aftertaste"):
            continue
        if _num(episode.get("intensity"), 0.0) < END_LINE:
            continue
        if _num(episode.get("born_at"), 0.0) >= now:
            continue
        episode["phase"] = "softening"
        episode["phase_since"] = now
        mark = SYNTHETIC_MARK if episode.get("synthetic") else ""
        inner.append(
            "和好：%s「%s」%s → softening（他主动求和，不再耗着）%s"
            % (emotion, str(episode.get("cause") or "?"), phase, mark))
    return inner


# ── 阶段转移（PLAN 5 H05 / DESIGN 第 2 节阶段表）─────────────────────────
# 阶段不是固定顺序：spark → flare；flare ⇄ holding / ruminating；ruminating →
# softening；softening → aftertaste；aftertaste 只能被同类事件重新点燃或自己淡完。
# 每条转移是 (next_phase, base_weight, condition)；condition 返回「因为…」字符串
# 表示可去，返回 None 表示这一拍去不了（不是调冷却，是阶段本身的前提）。


def _why_always(episode, signals, now):
    return "情绪自己往下走"


def _why_unfed(episode, signals, now):
    # 这一拍又被同一件事喂了一口时先停在原地，别把刚上头的情绪转走。
    if _num(episode.get("last_fed_at"), 0.0) >= now:
        return None
    return "这一拍没有新的刺激"


def _why_half_faded(episode, signals, now):
    # 气消掉一半才谈得上松动 / 余温（DESIGN：softening 是「气消了一点」）。
    peak = _num(episode.get("peak"), 0.0)
    if peak <= 0.0 or _num(episode.get("intensity"), 0.0) > peak * 0.5 + 1e-9:
        return None
    return "情绪已经淡掉一半"


def _arc(signals):
    data = signals.get("arc") if isinstance(signals, dict) else None
    return data if isinstance(data, dict) else {}


def _why_soften_ready(episode, signals, now):
    """进入 softening 的前提：情绪淡掉一半 **且** 冲突弧线的动量已经转负。

    H11：光有时间过去不算松动 —— 他这一回的话得真在降温（momentum < 0），
    否则宁可继续憋着 / 想（holding / ruminating）。
    H12（观察②）：真诚道歉那一拍由 ``advance`` 直接松口（见 ``_apology_tick``
    分支），不再等「淡掉一半」；这里仍是原来的常态路径。
    """
    reason = _why_half_faded(episode, signals, now)
    if not reason:
        return None
    if _num(_arc(signals).get("momentum"), 0.0) >= 0.0:
        return None
    return reason + "，而且冲突的动量已经转负（他这回的话在降温）"


def _pre_apology(episode, signals):
    """这段情绪是不是在道歉**之前**就存在（道歉带来的新情绪按自然路走）。"""
    arc = _arc(signals)
    return (_num(episode.get("born_at"), 0.0)
            < _num(arc.get("updated_at"), 0.0))


def _apology_accepted(signals):
    """这一拍的弧线是不是停在「真诚道歉 + 动量转负」（H12 观察②）。"""
    arc = _arc(signals)
    return (str(arc.get("last_reply_kind") or "") == "sincere_apology"
            and _num(arc.get("momentum"), 0.0) < 0.0)


def _apology_tick(signals, now):
    """这一拍是不是真诚道歉**刚说出口**的那一拍（与 H11 反击转委屈同一口径）。"""
    if not _apology_accepted(signals):
        return False
    return _num(_arc(signals).get("updated_at"), 0.0) >= now - 1e-6


def _reconciled(signals):
    """这一拍的弧线是不是停在「主人主动和好」（H12）。"""
    return str(_arc(signals).get("last_reply_kind") or "") == "reconcile"


def _why_no_flare(episode, signals, now):
    """道歉被接受 / 已经和好时，别刚从 softening 又被随机转回 flare。"""
    if _apology_accepted(signals) or _reconciled(signals):
        return None
    return "情绪自己往下走"


TRANSITIONS = {
    "spark": (
        ("flare", 1.0, _why_always),
    ),
    "flare": (
        ("holding", 1.0, _why_unfed),
        ("ruminating", 1.2, _why_unfed),
    ),
    "holding": (
        ("flare", 1.0, _why_always),
        ("ruminating", 0.8, _why_unfed),
    ),
    "ruminating": (
        ("flare", 1.0, _why_always),
        ("softening", 1.2, _why_soften_ready),
    ),
    "softening": (
        ("aftertaste", 1.0, _why_half_faded),
        ("flare", 0.8, _why_no_flare),
    ),
    # 余温不再往下转：等它自己淡完（结束），或被同类事件重新点燃回 flare。
    "aftertaste": (),
}

# 性格调制（DESIGN 第 8 节）：嘴硬的人更容易「憋着」，外露的人更容易「上头」。
_PHASE_WEIGHT_TRAIT = {"holding": "pride", "flare": "expressive"}


def _temperature(traits, rng):
    """波动性 → 转移温度的随机扰动（DESIGN：volatility 管阶段转移的随机温度）。

    温度越高，转移分布越平（更容易走出非常规路径）；volatility=0 时最稳。
    规则：温度 = 0.5 + volatility × (0.5 + 本拍随机数)，范围 0.5 ~ 2.0。
    """
    volatility = _trait(traits, "volatility")
    return 0.5 + volatility * (0.5 + rng.random())


def _options(episode, signals, traits, now, temperature=1.0):
    """当前阶段所有可去的转移：``[(next_phase, weight, reason)]``（已按性格调制）。"""
    phase = str(episode.get("phase") or "")
    out = []
    for next_phase, base, condition in TRANSITIONS.get(phase, ()):
        reason = condition(episode, signals, now)
        if not reason:
            continue
        weight = float(base)
        trait_name = _PHASE_WEIGHT_TRAIT.get(next_phase)
        if trait_name:
            weight *= 0.5 + _trait(traits, trait_name)
        weight = weight ** (1.0 / max(0.2, temperature))
        out.append((next_phase, weight, reason))
    return out


def advance(heart, signals, traits, now, rng=None):
    """[S5] 阶段转移（H05）：返回给人看的 inner 句子列表（不写 frame）。

    - 本拍新生（``born_at >= now``）先以 spark 存在一拍，不转移；
    - 同一拍只转移一次（``phase_since >= now`` 说明这一拍已经转过，重放不重复抽签）；
    - 本拍被喂过且处于 softening / aftertaste → 回 flare（被同类事件重新点燃）；
    - H11：``signals["arc"]`` 是这一拍更新后的冲突弧线 —— 动量没转负进不了
      softening；主人这一拍反击时，憋着的 anger 片段转成 hurt；
    - 其余按 TRANSITIONS 过滤、按性格调权、按 ``rng_for(tick, episode_id)`` 抽一个，
      inner 里写清「从 X 到 Y，因为…，抽中概率 p」。
    """
    now = max(0.0, _num(now, 0.0))
    now = round(now, 3)  # 与写入时间戳的精度一致（appraise 存 round(now, 3)）
    sig = signals if isinstance(signals, dict) else {}
    tick = int(now)
    if rng is None:
        rng = rng_for(tick)
    temperature = _temperature(traits, rng)
    inner = []
    for episode in heart.get("episodes") or []:
        if not isinstance(episode, dict):
            continue
        phase = str(episode.get("phase") or "")
        if phase not in TRANSITIONS:
            continue
        if _num(episode.get("born_at"), 0.0) >= now:
            continue
        if _num(episode.get("phase_since"), 0.0) >= now:
            continue  # 这一拍已经转过：同一 now 重放不重复抽签
        emotion = str(episode.get("emotion") or "")
        cause = str(episode.get("cause") or "")
        # 合成片段（测试输入）的转移记录在文本末尾带测试标记，真实片段不带：
        # 两种记录混在同一批内心日志里也能分清是谁在推动（AUDIT_H05 §4-1）。
        mark = SYNTHETIC_MARK if episode.get("synthetic") else ""
        if (_num(episode.get("last_fed_at"), 0.0) >= now
                and phase in ("softening", "aftertaste")):
            episode["phase"] = "flare"
            episode["phase_since"] = round(now, 3)
            inner.append("阶段：%s「%s」%s → flare（同一件事又压上来，被重新点燃）%s"
                         % (emotion, cause, phase, mark))
            continue

        # H11：主人这一拍是**反击** → 正在憋着 / 反复想的 anger 片段转成委屈。
        # 只在这一拍（arc.updated_at == now）生效，避免之后新起的怒气被旧标签持续改写。
        arc = _arc(sig)
        if (emotion == "anger" and phase in ("flare", "holding", "ruminating")
                and str(arc.get("last_reply_kind") or "") == "counterattack"
                and _num(arc.get("updated_at"), 0.0) >= now - 1e-6):
            episode["emotion"] = "hurt"
            episode["phase_since"] = round(now, 3)
            inner.append(
                "阶段：anger「%s」%s → hurt（转成委屈：因为被他这一句反击刺到，"
                "气底下是难过；抽中概率 100%%）%s" % (cause, phase, mark))
            continue

        # H12（观察②）：真诚道歉刚说出口的这一拍，道歉之前就存在的负面片段直接
        # 松口 —— 与上面「反击转委屈」同一种当拍机制，不走加权、不等气消一半，
        # 否则主导片段会停在 flare / holding，后面几拍继续抽到沉默家族。
        if (_apology_tick(sig, now) and emotion in COLD_EMOTIONS
                and phase in ("spark", "flare", "holding", "ruminating")
                and _pre_apology(episode, sig)):
            episode["phase"] = "softening"
            episode["phase_since"] = round(now, 3)
            inner.append(
                "阶段：%s「%s」%s → softening（因为：他这一句是真诚道歉，动量已经转负，"
                "不等气消一半就松口；抽中概率 100%%）%s"
                % (emotion, cause, phase, mark))
            continue

        options = _options(episode, sig, traits, now, temperature)
        if not options:
            continue
        total = sum(weight for _phase, weight, _reason in options)
        episode_id = str(episode.get("id") or "")
        pick = rng_for(tick, episode_id).random() * total
        chosen = options[-1]
        walked = 0.0
        for option in options:
            walked += option[1]
            if pick <= walked:
                chosen = option
                break
        next_phase, weight, reason = chosen
        episode["phase"] = next_phase
        episode["phase_since"] = round(now, 3)
        probability = (weight / total) if total > 0 else 0.0
        inner.append("阶段：%s「%s」%s → %s（因为%s；抽中概率 %.0f%%）%s"
                     % (emotion, cause, phase, next_phase, reason,
                        probability * 100.0, mark))
    return inner


def summarize(heart):
    """[S11] 组装 frame 的 dominant（最强一段）与 blend（全部，强度降序）。"""
    episodes = [ep for ep in heart.get("episodes") or [] if isinstance(ep, dict)]
    episodes.sort(key=lambda ep: -_num(ep.get("intensity"), 0.0))
    if not episodes:
        return None, []
    dominant = {
        "episode_id": episodes[0].get("id"),
        "emotion": episodes[0].get("emotion"),
        "phase": episodes[0].get("phase"),
        "intensity": round(_num(episodes[0].get("intensity"), 0.0), 4),
    }
    blend = [{
        "emotion": str(ep.get("emotion") or ""),
        "phase": str(ep.get("phase") or "spark"),
        "intensity": round(_num(ep.get("intensity"), 0.0), 4),
    } for ep in episodes]
    return dominant, blend
