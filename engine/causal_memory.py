# -*- coding: utf-8 -*-
"""因果来由层 —— 事件 → 重要性累积 → 因果反思（带证据）→ 检索加权。

完整搬自 Stanford「generative agents」（Joon Sung Park 等，Apache-2.0）的反思子系统，
机制逐项对应源文件；原实现里的 GPT 调用全部换成本项目的确定性模板：

| 本模块 | 源文件（reverie/backend_server/persona/） | 搬了什么 |
| --- | --- | --- |
| ``CausalMemory.add_event`` | ``memory_structures/associative_memory.py`` | 节点结构（importance / evidence / last_accessed）、按类型分 seq、关键词索引思路 |
| ``score_importance`` | ``cognitive_modules/reflect.py::generate_poig_score`` | 事件重要性打分；**原设计此处调 GPT（run_gpt_prompt_event_poignancy），本项目自拟确定性启发式** |
| ``CausalMemory.update`` / ``focal_points`` / ``make_reflections`` | ``cognitive_modules/reflect.py`` | 滚动窗口 importance 累积过阈值才反思（importance_trigger_curr）、最近高重要事件当焦点、thought→evidence 证据链；**原设计的 focal point / insight 生成调 GPT，本项目自拟模板** |
| ``retrieve`` | ``cognitive_modules/retrieve.py`` | 时近 × 重要 × 相关 三因子各自归一后加权（gw=[0.5, 3, 2]）；余弦相似度用纯 Python 关键词/二元组重合度实现，不引 numpy |

差异（如实标注）：

* 原实现用 numpy 做 embedding 余弦；这里没有 embedding 模型，改用中英文关键词 + 汉字二元组
  的余弦式重合度（``math`` 纯实现），保持「相关度」这一因子的语义。
* 原实现 ``extract_recency`` 以 ``last_accessed`` 升序乘 ``decay**i``，方向与「越新越近」相反；
  这里按检索语义实现为**越新分越高**。
* 原实现反思阈值是按 1–10 poignancy 累计到 150；her_heart 每 tick 事件少，阈值取 20
  （可调常量 ``REFLECT_IMPORTANCE_THRESHOLD``），机制不变。

硬约束：纯标准库、确定性、不调模型、不联网；只写 ``her_heart/data/causal_memory.json``，
绝不读写宿主记忆库（宿主记忆仍只经 ``engine/memory.py`` 的白名单只读接口）。
"""

from __future__ import annotations

import json
import math
import os
import re
import time

__all__ = [
    "CausalMemory", "RECENCY_DECAY", "REFLECT_IMPORTANCE_THRESHOLD",
    "importance_breakdown", "relevance_score", "retrieve", "score_importance", "terms",
]

SCHEMA = "her_heart.causal.v1"
# 滚动窗口累积到这么多 importance 就触发一次反思（见模块头「差异」）。
REFLECT_IMPORTANCE_THRESHOLD = 20.0
RECENCY_DECAY = 0.995
# 三因子权重，取自 retrieve.py 的 gw = [0.5, 3, 2]（recency_w/relevance_w/importance_w 均为 1）。
WEIGHT_RECENCY = 0.5
WEIGHT_RELEVANCE = 3.0
WEIGHT_IMPORTANCE = 2.0
FOCAL_POINTS = 3
EVIDENCE_TOP = 3
RETRIEVE_TOP_N = 30
MAX_NODES = 200
# 同一段文本在这么短的时间内重复投递时不再建节点（宿主事件窗口会跨 tick 重放）。
DEDUP_WINDOW = 600.0
TEXT_MAX = 160
_MAX_KEYWORDS = 64

# 事件类型基准重要性（0–10）：越可能改变她对主人的判断，分越高。
EVENT_IMPORTANCE = {
    "praise": 6,
    "critique": 5,
    "delete_request": 5,
    "music_request": 4,
    "goal": 4,
    "payment_request": 4,
    "external_send_request": 4,
    "user_message": 3,
    "user_greet": 3,
    "user_return": 3,
    "reject": 3,
    "accept": 3,
    "outcome": 3,
    "result": 3,
    "intent": 2,
    "action": 2,
    "want": 2,
    "idle": 1,
}
DEFAULT_IMPORTANCE = 2

# 关键词加权（自拟）：夸 / 唱 / 情绪词这些更「扎心」的事权重更高。
IMPORTANCE_KEYWORDS = (
    ("唱", 1), ("练歌", 2), ("歌", 1), ("好听", 2), ("夸", 2), ("喜欢", 2),
    ("难过", 2), ("累", 1), ("心情", 1), ("计划", 1), ("明天", 1),
    ("陪", 1), ("想你", 1), ("晚安", 1),
)
_IMPORTANCE_KEYWORD_CAP = 3

# 证据文本 → 动作（自拟；与 choice.py / memory.py 的词汇一致）。
ACTION_KEYWORDS = {
    "music.practice": ("唱", "练歌", "录音", "音轨", "副歌", "尾音", "重录"),
    "music.play": ("听歌", "放歌", "音乐", "歌曲"),
    "memory.organize": ("记忆", "回忆", "整理", "文件夹", "备忘录"),
    "mood.reflect": ("心情", "难过", "累", "情绪", "不开心", "安慰"),
    "goal.plan": ("计划", "安排", "明天", "准备", "打算"),
    "speak.greet": ("想你", "陪着", "抱", "亲", "早安", "晚安"),
}
# 「所以……」的确定性说法（替原实现的 GPT insight 文本）。
ACTION_PHRASES = {
    "music.practice": "想练一会儿歌",
    "music.play": "想放首歌听听",
    "memory.organize": "想把记忆理一理",
    "mood.reflect": "想静一静、理一理心情",
    "goal.plan": "想排一下接下来的计划",
    "speak.greet": "想跟你说说话",
}

_ASCII_WORD = re.compile(r"[a-z0-9]+")


# ══════════════════════════════════════════════════════════════════════
# 基础工具（纯函数）
# ══════════════════════════════════════════════════════════════════════

def _as_float(value, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return number


def _clamp(value, low, high):
    return max(low, min(high, value))


def terms(text) -> set:
    """文本 → 关键词集合（ASCII 词 + 汉字二元组），不依赖任何分词库。"""
    raw = str(text or "").lower()
    found = set(_ASCII_WORD.findall(raw))
    han = "".join(ch for ch in raw if "一" <= ch <= "鿿")
    if len(han) <= 2 and han:
        found.add(han)
    for index in range(len(han) - 1):
        found.add(han[index:index + 2])
    return found


def score_importance(event_type, text, mood=None) -> int:
    """事件重要性 1–10（替代原实现的 GPT poignancy 打分，本项目自拟）。"""
    kind = str(event_type or "").strip().lower()
    base = EVENT_IMPORTANCE.get(kind, DEFAULT_IMPORTANCE)
    body = str(text or "")
    bonus = 0
    for keyword, weight in IMPORTANCE_KEYWORDS:
        if keyword in body:
            bonus += weight
    bonus = min(bonus, _IMPORTANCE_KEYWORD_CAP)
    mood_bonus = 0
    if isinstance(mood, dict):
        valence = _as_float(mood.get("valence"), None)
        # her_heart 心境 valence 是 -1..1（mood_engine 输出），0 为中性。
        if valence is not None and abs(valence) >= 0.45:
            mood_bonus = 1
    return int(round(_clamp(base + bonus + mood_bonus, 1, 10)))


def importance_breakdown(event_type, text, mood=None) -> dict:
    """只读诊断：拆开 ``score_importance`` 的每一项（demo 展示用），不改打分。"""
    kind = str(event_type or "").strip().lower()
    base = EVENT_IMPORTANCE.get(kind, DEFAULT_IMPORTANCE)
    body = str(text or "")
    keyword = 0
    for word, weight in IMPORTANCE_KEYWORDS:
        if word in body:
            keyword += weight
    keyword = min(keyword, _IMPORTANCE_KEYWORD_CAP)
    mood_bonus = 0
    if isinstance(mood, dict):
        valence = _as_float(mood.get("valence"), None)
        if valence is not None and abs(valence) >= 0.45:
            mood_bonus = 1
    return {
        "base": base,
        "keyword": keyword,
        "mood": mood_bonus,
        "total": int(round(_clamp(base + keyword + mood_bonus, 1, 10))),
    }


def relevance_score(node, focal) -> float:
    """关键词/二元组余弦式重合度（替代原实现的 embedding 余弦）。"""
    node_terms = set(node.get("keywords") or []) or terms(node.get("text"))
    focal_terms = terms(focal)
    if not node_terms or not focal_terms:
        return 0.0
    overlap = len(node_terms & focal_terms)
    if overlap == 0:
        return 0.0
    return overlap / math.sqrt(len(node_terms) * len(focal_terms))


def normalize_dict_floats(values, target_min, target_max) -> dict:
    """照搬 retrieve.py::normalize_dict_floats（range=0 时全部取区间中点）。"""
    if not values:
        return {}
    low = min(values.values())
    high = max(values.values())
    span = high - low
    if span == 0:
        fill = (target_max - target_min) / 2.0
        return {key: fill for key in values}
    return {
        key: ((val - low) * (target_max - target_min) / span + target_min)
        for key, val in values.items()
    }


def top_highest_x(values, x) -> dict:
    """照搬 retrieve.py::top_highest_x_values。"""
    ordered = sorted(values.items(), key=lambda item: item[1], reverse=True)
    return dict(ordered[: max(int(x), 0)])


def recency_scores(nodes) -> dict:
    """按 last_accessed 排序后做指数衰减；越新分越高（模块头已注明与原实现的差异）。"""
    ordered = sorted(
        nodes,
        key=lambda node: (_as_float(node.get("last_accessed"), 0.0),
                          _as_float(node.get("created_at"), 0.0)),
    )
    scores = {}
    for age_rank, node in enumerate(reversed(ordered)):
        scores[str(node.get("node_id"))] = RECENCY_DECAY ** age_rank
    return scores


def retrieve(nodes, focal, n=RETRIEVE_TOP_N, now=None) -> list:
    """时近 × 重要 × 相关 三因子归一加权，返回排序后的节点列表。

    照搬 retrieve.py::new_retrieve 的结构（三个 dict 各自归一，再按 gw 加权），
    只是相关度换成纯 Python 重合度，且跳过 idle 节点。
    """
    pool = [node for node in list(nodes or [])
            if isinstance(node, dict) and "idle" not in str(node.get("text") or "")]
    if not pool:
        return []
    recency = normalize_dict_floats(recency_scores(pool), 0.0, 1.0)
    importance = normalize_dict_floats(
        {str(node.get("node_id")): _as_float(node.get("importance"), 0.0) for node in pool},
        0.0, 1.0,
    )
    relevance = normalize_dict_floats(
        {str(node.get("node_id")): relevance_score(node, focal) for node in pool},
        0.0, 1.0,
    )
    master = {}
    for node in pool:
        key = str(node.get("node_id"))
        master[key] = (
            WEIGHT_RECENCY * recency.get(key, 0.0)
            + WEIGHT_RELEVANCE * relevance.get(key, 0.0)
            + WEIGHT_IMPORTANCE * importance.get(key, 0.0)
        )
    top = top_highest_x(master, n)
    by_id = {str(node.get("node_id")): node for node in pool}
    chosen = [by_id[key] for key in top if key in by_id]
    if now is not None:
        for node in chosen:
            node["last_accessed"] = round(_as_float(now, 0.0), 3)
    return chosen


def _pick_action(texts) -> str:
    """证据文本 → 动作；命中次数最多的那个，完全确定（同分按动作名排序）。"""
    hits = {}
    for text in texts:
        body = str(text or "")
        for action in sorted(ACTION_KEYWORDS):
            for keyword in ACTION_KEYWORDS[action]:
                if keyword in body:
                    hits[action] = hits.get(action, 0) + 1
    if not hits:
        return ""
    return sorted(hits.items(), key=lambda item: (-item[1], item[0]))[0][0]


# ══════════════════════════════════════════════════════════════════════
# 记忆流：节点 + 触发计数 + 持久化
# ══════════════════════════════════════════════════════════════════════

class CausalMemory:
    """她的因果记忆流。``path`` 为空时只驻内存（单测用）。"""

    def __init__(self, path="", *, threshold=REFLECT_IMPORTANCE_THRESHOLD,
                 max_nodes=MAX_NODES):
        self.path = str(path or "")
        self.threshold = float(threshold)
        self.max_nodes = int(max_nodes)
        self.nodes: list[dict] = []
        self.trigger_curr = float(threshold)
        self.ele_count = 0
        self._next = 0

    # ---- 持久化 ----

    @classmethod
    def load(cls, path, **kwargs):
        store = cls(path, **kwargs)
        if not store.path:
            return store
        try:
            with open(store.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            return store
        if not isinstance(payload, dict):
            return store
        nodes = payload.get("nodes")
        if isinstance(nodes, list):
            store.nodes = [node for node in nodes if isinstance(node, dict) and node.get("node_id")][-store.max_nodes:]
        store.trigger_curr = _clamp(
            _as_float(payload.get("trigger_curr"), store.threshold), 0.0, store.threshold
        )
        store.ele_count = max(int(_as_float(payload.get("ele_count"), 0)), 0)
        store._next = max(int(_as_float(payload.get("next_id"), len(store.nodes))), 0)
        return store

    def save(self) -> bool:
        if not self.path:
            return False
        payload = {
            "schema": SCHEMA,
            "version": 1,
            "nodes": self.nodes[-self.max_nodes:],
            "trigger_curr": round(self.trigger_curr, 3),
            "trigger_max": self.threshold,
            "ele_count": int(self.ele_count),
            "next_id": int(self._next),
            "updated_at": round(time.time(), 3),
        }
        temp = "%s.tmp" % self.path
        try:
            parent = os.path.dirname(self.path)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            with open(temp, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=1)
            os.replace(temp, self.path)
            return True
        except (OSError, ValueError):
            try:
                if os.path.exists(temp):
                    os.remove(temp)
            except OSError:
                pass
            return False

    # ---- 节点 ----

    def _new_node(self, kind, text, now, importance, *, evidence=None,
                  action="", event_type="") -> dict:
        self._next += 1
        node = {
            "node_id": "node_%d" % self._next,
            "kind": kind,
            "text": str(text or "")[:TEXT_MAX],
            "created_at": round(_as_float(now, 0.0), 3),
            "importance": int(_clamp(_as_float(importance, 1), 1, 10)),
            "last_accessed": round(_as_float(now, 0.0), 3),
            "evidence": [str(item) for item in (evidence or [])][:EVIDENCE_TOP],
            "keywords": sorted(terms(text))[:_MAX_KEYWORDS],
        }
        if event_type:
            node["event_type"] = str(event_type)[:40]
        if action:
            node["action"] = str(action)
        return node

    def event_nodes(self) -> list:
        return [node for node in self.nodes if node.get("kind") == "event"]

    def thought_nodes(self) -> list:
        return [node for node in self.nodes if node.get("kind") == "thought"]

    def _trim(self) -> None:
        if len(self.nodes) > self.max_nodes:
            del self.nodes[: len(self.nodes) - self.max_nodes]

    # ---- 事件写入（importance 累积）----

    def add_event(self, event, mood=None, now=None):
        """写入一条事件节点；重复 / 空文本返回 None。"""
        if not isinstance(event, dict):
            return None
        moment = _as_float(now, time.time())
        kind = str(event.get("type") or "").strip().lower()
        text = " ".join(str(event.get("text") or "").split())[:TEXT_MAX]
        if not text:
            # user_return 只是「安静一阵后又有了动静」的活跃信号，不是主人说过的话；
            # 以前在这里写成「主人回来了」，等于把她没听见的事记成事实，反思时还会
            # 当作证据引用。没有真实文本的活跃信号不建节点。
            text = {"idle": "安静了一会儿"}.get(kind, "")
        if not text:
            return None
        for node in reversed(self.nodes[-40:]):
            if (node.get("kind") == "event" and node.get("text") == text
                    and moment - _as_float(node.get("created_at"), 0.0) <= DEDUP_WINDOW):
                return None
        importance = score_importance(kind, text, mood)
        node = self._new_node("event", text, moment, importance, event_type=kind)
        self.nodes.append(node)
        self.trigger_curr -= importance
        self.ele_count += 1
        self._trim()
        return node

    # ---- 焦点 / 反思（reflect.py）----

    def focal_points(self, n=FOCAL_POINTS) -> list:
        pool = [node for node in self.nodes if "idle" not in str(node.get("text") or "")]
        if not pool:
            return []
        window = max(int(self.ele_count), 10)
        recent = sorted(
            pool,
            key=lambda node: (_as_float(node.get("last_accessed"), 0.0),
                              _as_float(node.get("created_at"), 0.0)),
        )[-window:]
        ranked = sorted(
            recent,
            key=lambda node: (-_as_float(node.get("importance"), 0.0),
                              -_as_float(node.get("last_accessed"), 0.0)),
        )
        points: list[str] = []
        for node in ranked:
            text = str(node.get("text") or "")
            if text and text not in points:
                points.append(text)
            if len(points) >= max(int(n), 0):
                break
        return points

    def make_reflections(self, now=None, focal_points=None) -> list:
        """对每个焦点检索证据，生成「因为〔证据〕，所以〔倾向〕」thought（带证据链）。"""
        moment = _as_float(now, time.time())
        focals = list(focal_points or self.focal_points(FOCAL_POINTS))
        existing = {str(node.get("text") or "") for node in self.thought_nodes()}
        thoughts: list[dict] = []
        for focal in focals[:FOCAL_POINTS]:
            # 证据只取事件节点：反思本身（thought）若被当证据，会出现「因为因为…」。
            retrieved = retrieve(self.event_nodes(), focal, n=8, now=moment)
            if not retrieved:
                continue
            evidence = retrieved[:EVIDENCE_TOP]
            texts = [str(node.get("text") or "") for node in evidence]
            action = _pick_action(texts)
            phrase = ACTION_PHRASES.get(action, "心里留下了一点痕迹")
            evidence_text = texts[0] if texts else str(focal)
            thought_text = "因为%s，所以%s" % (evidence_text[:48], phrase)
            if thought_text in existing:
                continue
            existing.add(thought_text)
            importance = int(_clamp(
                max((_as_float(node.get("importance"), 1) for node in evidence), default=1), 1, 10
            ))
            node = self._new_node(
                "thought", thought_text, moment, importance,
                evidence=[str(item.get("node_id")) for item in evidence],
                action=action,
            )
            self.nodes.append(node)
            thoughts.append(self._reflection_view(node))
        self._trim()
        return thoughts

    @staticmethod
    def _reflection_view(node) -> dict:
        importance = int(_as_float(node.get("importance"), 1))
        strength = round(min(0.30 + 0.02 * importance, 0.50), 3)
        text = str(node.get("text") or "")
        return {
            "node_id": str(node.get("node_id") or ""),
            "text": text,
            "action": str(node.get("action") or ""),
            "strength": strength,
            # 原因只写「这是因果反思+证据几条」；完整句子放 cause，避免出口重复同一句。
            "reason": "因果反思（证据 %d 条）" % len(node.get("evidence") or []),
            "cause": text,
            "evidence": list(node.get("evidence") or []),
            "importance": importance,
        }

    # ---- 主动浮现（每次检索都按三因子挑最相关的 thought）----

    def active_candidates(self, focal, now=None, limit=1) -> list:
        """按当前语境浮现旧反思；与语境毫无词面关联的不浮现（避免随机联想）。"""
        if not str(focal or "").strip():
            return []
        thoughts = [
            node for node in self.thought_nodes()
            if node.get("action") and relevance_score(node, focal) > 0
        ]
        if not thoughts:
            return []
        ranked = retrieve(thoughts, focal, n=len(thoughts), now=now)
        return [self._reflection_view(node) for node in ranked[: max(int(limit), 0)]]

    # ---- 主入口 ----

    def update(self, events, mood=None, focal="", now=None) -> dict:
        """写事件 → 够阈值就反思 → 汇总候选 / 先验。永不抛异常。"""
        moment = _as_float(now, time.time())
        added = []
        for event in list(events or [])[:50]:
            node = self.add_event(event, mood, moment)
            if node is not None:
                added.append(node)

        reflections = []
        if self.trigger_curr <= 0 and self.nodes:
            reflections = self.make_reflections(moment)
            self.trigger_curr = self.threshold
            self.ele_count = 0

        # 本轮真正可用的候选：新反思 + 按当前语境浮现的旧反思（同动作取高分）。
        merged = {}
        for item in reflections + self.active_candidates(focal, now=moment):
            if not item.get("action"):
                continue
            key = item["action"]
            current = merged.get(key)
            if current is None or item["strength"] > current["strength"]:
                merged[key] = item
        candidates = list(merged.values())

        priors = {}
        for item in candidates:
            importance = int(_as_float(item.get("importance"), 1))
            value = round(min(0.20, 0.08 + 0.015 * importance), 4)
            priors[item["action"]] = round(min(0.20, priors.get(item["action"], 0.0) + value), 4)

        if added or reflections:
            self.save()

        return {
            "ok": True,
            "schema": SCHEMA,
            "added": [str(node.get("node_id")) for node in added],
            "reflections": reflections,
            "candidates": candidates,
            "priors": priors,
            "trigger": {
                "curr": round(self.trigger_curr, 3),
                "max": self.threshold,
                "fired": bool(reflections),
            },
            "nodes": len(self.nodes),
        }

    def snapshot(self) -> dict:
        """给 innerlog / 诊断用的只读摘要。"""
        return {
            "nodes": len(self.nodes),
            "events": len(self.event_nodes()),
            "thoughts": len(self.thought_nodes()),
            "trigger_curr": round(self.trigger_curr, 3),
            "trigger_max": self.threshold,
        }
