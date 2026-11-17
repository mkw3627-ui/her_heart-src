# -*- coding: utf-8 -*-
"""视频语义判定 —— 判断「这个视频和工作有没有关系」。

2026-11-13 用户要求：不要只看标题，要把
  视频标题 + 弹幕（拉取后总结）+ 桌面/前台窗口上下文
汇成一段文字，交给辅助模型判断「这和他桌面上的工作有关吗」。

本模块只做**组装与解析**（纯函数，不调用任何接口）：
- ``build_question``：把素材拼成给辅助模型的提问；
- ``parse_verdict``：把辅助模型的自由文本回答解析成 work / entertainment / unknown。

真正去拉弹幕、调辅助模型的 IO 在 ``__init__`` 侧（保持本模块可离线单测）。
"""
from __future__ import annotations

from typing import Any

VERDICT_WORK = "work_video"
VERDICT_ENTERTAINMENT = "amusement"
VERDICT_UNKNOWN = "unknown"

# 素材长度上限：辅助模型只看关键内容，不能把整页塞进去。
MAX_TITLE = 120
MAX_DANMAKU_CHARS = 600
MAX_DESKTOP_CHARS = 300
MAX_VISION_CHARS = 400


def _clip(text: Any, limit: int) -> str:
    s = " ".join(str(text or "").split())
    return s[:limit]


def summarize_danmaku(danmakus: list[Any], limit: int = MAX_DANMAKU_CHARS) -> str:
    """弹幕列表 → 一段紧凑文字（去掉时间戳，去重，控长）。"""
    seen = set()
    bits = []
    for raw in danmakus or []:
        s = " ".join(str(raw or "").split())
        # 去掉开头的 [mm:ss] 时间点
        if s.startswith("[") and "]" in s:
            s = s.split("]", 1)[1].strip()
        if not s or s in seen:
            continue
        seen.add(s)
        bits.append(s)
        if sum(len(b) for b in bits) >= limit:
            break
    return _clip("／".join(bits), limit)


def build_question(title: str, danmaku_text: str, desktop_text: str,
                   vision_text: str = "") -> tuple[str, str]:
    """组装 (question, page_text) 给辅助模型。

    question 短而明确；page_text 放全部素材。返回的 page_text 也会被记进日志，
    便于事后核对「她当时到底看到什么才这么判」。
    ``vision_text`` 是视频画面理解（视觉模型对屏幕/画面的描述），可缺省；
    缺省时输出与旧版逐字一致（不阻塞整条链）。
    """
    q = "下面这段内容里，这个视频跟他桌面上做的事有关吗？只回答「工作」或「娱乐」。"
    parts = ["【视频标题】" + _clip(title, MAX_TITLE)]
    if vision_text:
        parts.append("【视频画面】" + _clip(vision_text, MAX_VISION_CHARS))
    if danmaku_text:
        parts.append("【弹幕】" + _clip(danmaku_text, MAX_DANMAKU_CHARS))
    if desktop_text:
        parts.append("【他桌面/前台】" + _clip(desktop_text, MAX_DESKTOP_CHARS))
    return q, "\n".join(parts)


def vision_text_from(observation: Any) -> str:
    """视觉入口返回 → 可拼进素材的一段画面描述。

    ``observe_desktop_screen`` 返回 {observation: 画面描述, screen_text: 屏上文字}；
    这里把两者合成一段。取不到就返回空串（调用方跳过画面素材，不阻塞判定）。
    """
    if not isinstance(observation, dict):
        return ""
    obs = str(observation.get("observation") or "").strip()
    txt = str(observation.get("screen_text") or "").strip()
    bits = []
    if obs:
        bits.append(obs)
    if txt:
        bits.append("屏上可见文字：" + txt)
    return _clip("；".join(bits), MAX_VISION_CHARS)


def parse_verdict(advice: Any) -> tuple[str, str]:
    """辅助模型的自由文本 → (判定, 依据摘录)。

    优先看「只回答工作/娱乐」这种直接答案；没有的话按关键词数权重判。
    判不出来返回 unknown（调用方回落到标题规则，最终仍可能不打扰）。
    """
    text = str(advice or "").strip()
    if not text:
        return VERDICT_UNKNOWN, "empty_advice"
    low = text.lower()

    # 反向否定优先：「不是娱乐 / 跟娱乐无关」→ 工作。
    # （先判它，避免「跟娱乐无关」被下面的宽泛「无关」误吞成娱乐。）
    for neg in ("不是娱乐", "跟娱乐无关", "和娱乐无关", "与娱乐无关", "娱乐无关"):
        if neg in low:
            return VERDICT_WORK, _clip(text, 60)
    # 再判工作否定：「跟工作没关系 / 和工作无关 / 与工作内容无关」→ 娱乐。
    # （必须先判，否则「与桌面上的工作内容基本无关，属于娱乐」会因「工作」在前被误判成工作。）
    for neg in ("跟工作没关系", "和工作没关系", "跟工作无关", "和工作无关",
                "与工作无关", "与工作内容无关", "跟工作内容无关", "工作内容基本无关",
                "不是工作", "不相关", "没关系", "无关"):
        if neg in low:
            return VERDICT_ENTERTAINMENT, _clip(text, 60)

    # 明确的「只答一个词」类回答：取最后一次出现，避免被提问句本身干扰。
    def _last_hit(words) -> int:
        pos = -1
        for w in words:
            i = low.rfind(w)
            if i > pos:
                pos = i
        return pos

    work_pos = _last_hit(("工作", "编程", "学习", "教程", "开发", "work", "coding"))
    ent_pos = _last_hit(("娱乐", "游戏", "搞笑", "消遣", "entertainment", "fun"))
    if work_pos < 0 and ent_pos < 0:
        return VERDICT_UNKNOWN, _clip(text, 60)
    if ent_pos < 0:
        return VERDICT_WORK, _clip(text, 60)
    if work_pos < 0:
        return VERDICT_ENTERTAINMENT, _clip(text, 60)
    # 两者都出现：谁在后面谁是结论（模型通常最后给答案）。
    if work_pos > ent_pos:
        return VERDICT_WORK, _clip(text, 60)
    return VERDICT_ENTERTAINMENT, _clip(text, 60)


def desktop_context(windows: list[dict[str, Any]] | None) -> str:
    """前台/可见窗口 → 一段「桌面上在干什么」的简短描述。"""
    rows = [w for w in (windows or []) if isinstance(w, dict) and not w.get("minimized")]
    if not rows:
        return ""
    front = next((w for w in rows if w.get("foreground")), None)
    picked = [front] if front is not None else rows[:2]
    bits = []
    for row in picked:
        app = str(row.get("app") or "").strip()
        title = str(row.get("title") or "").strip()
        if app or title:
            bits.append(("%s %s" % (app, title)).strip())
    return _clip("；".join(bits), MAX_DESKTOP_CHARS)
