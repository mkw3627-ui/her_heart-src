# -*- coding: utf-8 -*-
"""H14 心思流：这一拍她想翻什么、想重想哪句话。

**纯函数**：不读文件 / 时钟 / 全局随机；``rng`` 由调用方按拍种子传入。
只从**真实**主导片段里挑（合成片段是测试输入留下的，不在心里翻旧账）。
宿主负责真正去读（全部只读），结果下一拍从 ``signals["thought_results"]`` 回来。

形状见 PLAN 2.2：

- ThoughtReq：``id`` / ``kind`` / ``query`` / ``episode_id`` / ``created_at``
- ThoughtResult：``req_id`` / ``kind`` / ``ok`` / ``items`` / ``verdict`` / ``error``
"""
from __future__ import annotations

MAX_PER_TICK = 2

# 只有这些阶段才会「在心里翻」：spark 太新、softening / aftertaste 已经在放下。
AWAKE_PHASES = ("flare", "holding", "ruminating")
# 怀疑类：主导片段是嫉妒 / 担心，或矛头指向别人。
DOUBT_EMOTIONS = ("jealousy", "worry")
# 反复想的多半是负面情绪。
RUMINATE_EMOTIONS = ("anger", "hurt", "sadness", "jealousy", "worry")

KIND_LABELS = {
    "recall.chat": "翻聊天",
    "recall.timeline": "翻活动记录",
    "recall.diary": "翻日记",
    "replay": "重想他那句话",
    "imagine": "想象",
    "self.check": "自问",
}


def _text(value):
    return str(value or "").strip()


def _episode_of(heart, episode_id):
    """按 id 找回片段本体（frame.dominant 只有摘要，没有 synthetic / target）。"""
    target = _text(episode_id)
    if not target:
        return None
    for episode in heart.get("episodes") or []:
        if not isinstance(episode, dict):
            continue
        if _text(episode.get("id")) == target:
            return episode
    return None


def _is_doubt(episode):
    if _text(episode.get("emotion")) in DOUBT_EMOTIONS:
        return True
    return _text(episode.get("target")) == "other"


def _candidates(episode):
    """按情绪 / 阶段给出**有序**候选：第一条是主请求，第二条从剩下的里抽。"""
    emotion = _text(episode.get("emotion"))
    phase = _text(episode.get("phase"))
    evidence = [str(item).strip() for item in episode.get("evidence") or []
                if str(item).strip()]

    if _is_doubt(episode):
        kinds = ["recall.timeline", "recall.chat"]
        if evidence:
            kinds.append("replay")
        return kinds
    if emotion == "longing":
        return ["recall.chat", "recall.diary", "imagine"]
    if phase == "ruminating" and emotion in RUMINATE_EMOTIONS:
        kinds = ["recall.chat"]
        if evidence:
            kinds.append("replay")
        kinds.extend(["self.check", "recall.timeline"])
        return kinds
    return []


def _query_for(kind, episode):
    cause = _text(episode.get("cause"))
    evidence = [str(item).strip() for item in episode.get("evidence") or []
                if str(item).strip()]
    if kind == "replay" and evidence:
        return evidence[-1][:80]
    if cause:
        return cause[:80]
    emotion = _text(episode.get("emotion")) or "情绪"
    return ("%s %s" % (emotion, _text(episode.get("phase")))).strip()[:80]


def _request(kind, episode, episode_id):
    return {
        "id": "th:%s:%s" % (kind.replace(".", "-"), episode_id or "ep"),
        "kind": kind,
        "query": _query_for(kind, episode),
        "episode_id": episode_id,
        "created_at": 0.0,
        "synthetic": False,
    }


def select(heart, frame, traits, rng):
    """返回这一拍的心思请求（最多 ``MAX_PER_TICK`` 条）。

    没有主导片段 / 主导片段是合成的 / 阶段还没到「翻旧账」的时候 → 空列表。
    每条请求的 ``created_at`` 由调用方（step）按拍时间补。
    """
    heart = heart if isinstance(heart, dict) else {}
    frame = frame if isinstance(frame, dict) else {}
    dominant = frame.get("dominant") if isinstance(frame.get("dominant"), dict) else {}
    episode_id = _text(dominant.get("episode_id"))
    episode = _episode_of(heart, episode_id)
    if episode is None:
        return []
    if bool(episode.get("synthetic")):
        return []
    if _text(episode.get("phase")) not in AWAKE_PHASES:
        return []

    kinds = _candidates(episode)
    if not kinds:
        return []
    picked = [kinds[0]]
    rest = list(kinds[1:])
    if rest:
        chooser = rng if hasattr(rng, "choice") else None
        second = chooser.choice(rest) if chooser is not None else rest[0]
        if second != picked[0]:
            picked.append(second)
    picked = picked[:MAX_PER_TICK]
    return [_request(kind, episode, episode_id) for kind in picked]


def describe_request(request):
    """一条请求的内心描述（inner_log 用）。"""
    if not isinstance(request, dict):
        return ""
    label = KIND_LABELS.get(_text(request.get("kind")), _text(request.get("kind")))
    query = _text(request.get("query"))
    if len(query) > 20:
        query = query[:20] + "…"
    return "心思请求：%s（%s）" % (label, query or "没留下由头")


def describe_results(results):
    """上一拍回灌结果的内心描述；没有结果时返回空串。"""
    rows = [item for item in results or [] if isinstance(item, dict)]
    if not rows:
        return ""
    parts = []
    for item in rows[:4]:
        label = KIND_LABELS.get(_text(item.get("kind")), _text(item.get("kind")))
        if item.get("ok"):
            count = len(item.get("items") or [])
            verdict = _text(item.get("verdict"))
            if verdict == "neutral":
                verdict = ""
            parts.append("%s 拿到 %d 条%s" % (label, count,
                                              "（%s）" % verdict if verdict else ""))
        else:
            reason = _text(item.get("error")) or "没翻到"
            parts.append("%s 没拿到（%s）" % (label, reason))
    return "心思回灌：上一拍 %d 条结果（%s）" % (len(rows), "；".join(parts))
