# -*- coding: utf-8 -*-
"""通用页面活动判定 —— 不只 B 站，任何网页/窗口都能判「在工作还是娱乐」。

2026-11-13 用户要求：非 B 站视频站、普通网页、文章页、文档页也要能判。

素材分四类（缺哪类跳过哪类，绝不因为一个素材失败就放弃整条链）：
  A 前台页面身份：浏览器标签标题 + 域名（非浏览器用窗口标题）
  B 页面文字片段：静态页正文首几段（web_research）或截图 OCR 文字
  C 视频内容：B站弹幕（仅 B 站有 BV 时）
  D 桌面上下文：他手上开着的窗口

本模块只做纯函数组装与解析；真正的 IO 在 __init__ 侧。
"""
from __future__ import annotations

from typing import Any

VERDICT_WORK = "work"
VERDICT_ENTERTAINMENT = "entertainment"
VERDICT_UNKNOWN = "unknown"

MAX_TITLE = 120
MAX_PAGE_TEXT = 600
MAX_SCREEN_TEXT = 400
MAX_DANMAKU = 500
MAX_DESKTOP = 260

# 含糊标题：需要补一次检索上下文（只补一次，不循环）。
VAGUE_TITLE_WORDS = ("合集", "在线视频", "视频", "首页", "首页推荐", "推荐", "热门", "直播", "频道")


def _clip(text: Any, limit: int) -> str:
    s = " ".join(str(text or "").split())
    return s[:limit]


def keywords_from_title(title: str, limit: int = 4) -> list[str]:
    """从标题抽关键词片段（用于检索/片段证据）。

    去掉常见噪声（站点后缀、分隔符），按分隔符切段，取较长的几段。
    """
    raw = str(title or "").strip()
    if not raw:
        return []
    # 去掉 "- 哔哩哔哩" / "_百度" 这类站点后缀
    for sep in (" - ", "_", "｜", "|", "—", "–"):
        if sep in raw:
            head = raw.split(sep)[0].strip()
            if head:
                raw = head
            break
    segs = [s.strip() for s in raw.replace("（", " ").replace("）", " ").replace("(", " ")
            .replace(")", " ").split() if s.strip()]
    segs = [s for s in segs if len(s) >= 2]
    segs.sort(key=len, reverse=True)
    return segs[:limit]


def is_vague_title(title: str) -> bool:
    """标题太含糊（只有「某某合集」「在线视频」），需要补检索上下文。"""
    t = str(title or "").strip()
    if len(t) <= 2:
        return True
    return any(w in t for w in VAGUE_TITLE_WORDS) and len(t) <= 12


def page_identity(tabs: list[dict[str, Any]] | None,
                  windows: list[dict[str, Any]] | None = None) -> str:
    """**活动**页面身份：只认当前活动标签 / 当前活动窗口。

    2026-11-13 用户口径：必须定位用户"现在正在浏览"的那个标签页，
    历史页面、后台标签一律不参与判定（否则会误判）。所以这里**不再**用
    `tabs[0]` 兜底——拿不到活动标签就退回活动窗口标题，两者都没有返回空串。
    """
    tabs = [t for t in (tabs or []) if isinstance(t, dict)]
    # 严格：只取明确标记为前台/活动的那一个标签
    front_tab = next((t for t in tabs if t.get("foreground") is True), None)
    if front_tab is None:
        front_tab = next((t for t in tabs if t.get("active") is True), None)
    if front_tab is not None:
        title = _clip(front_tab.get("title"), MAX_TITLE)
        site = _clip(front_tab.get("site"), 60)
        if title or site:
            return ("%s（%s）" % (title, site)) if site else title
    rows = [w for w in (windows or []) if isinstance(w, dict) and not w.get("minimized")]
    if not rows:
        return ""
    # 严格：只取前台窗口，不拿"第一个非最小化窗口"凑数
    front = next((w for w in rows if w.get("foreground") is True), None)
    if front is None:
        return ""
    app = _clip(front.get("app"), 40)
    title = _clip(front.get("title"), MAX_TITLE)
    return ("%s · %s" % (app, title)) if app and title else (title or app)


def active_tab(tabs: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """取当前活动标签（供上层取标题/域名做检索）。拿不到返回 None。"""
    for tab in (tabs or []):
        if isinstance(tab, dict) and tab.get("foreground") is True:
            return tab
    for tab in (tabs or []):
        if isinstance(tab, dict) and tab.get("active") is True:
            return tab
    return None


def is_video_page(title: str) -> bool:
    """这个活动页面**是不是在放视频**（不是"网站是视频站"）。

    2026-11-13 用户口径：只有确认在看视频才进视频模式。所以首页、列表页、
    频道页一律不算——必须标题里出现具体视频的迹象（BV 号、时长、播放器等）。
    """
    t = str(title or "")
    if not t:
        return False
    low = t.lower()
    # 明确的视频页标记
    if "bv" in low and any(ch.isdigit() for ch in low):
        return True
    if any(w in low for w in ("youtube.com/watch", "播放器", "player", "正在播放")):
        return True
    # 时长格式（12:34）常见于视频标题
    import re
    if re.search(r"\d{1,2}:\d{2}", t):
        return True
    return False


def is_listing_page(title: str) -> bool:
    """首页 / 列表页 / 频道页：不是具体内容页，不当作"在看视频"。"""
    t = str(title or "")
    if not t:
        return False
    # 纯站名（去掉站点后缀后没有实质内容）
    stripped = t
    for sep in (" - ", "_", "｜", "|"):
        if sep in stripped:
            stripped = stripped.split(sep)[0]
            break
    stripped = stripped.strip()
    markers = ("首页", "推荐", "热门", "频道", "排行", "直播", "分区", "搜索")
    if any(m in t for m in markers):
        return True
    # 纯站名（如"哔哩哔哩 (゜-゜)つロ 干杯~"）：去掉站点后缀后没有具体内容标记
    if any(m in t for m in ("哔哩哔哩", "bilibili", "抖音", "youtube")):
        # 有 BV 号 / 时长 → 是真视频页，不是列表页
        if "bv" in t.lower() or __import__("re").search(r"\d{1,2}:\d{2}", t):
            return False
        return len(stripped) <= 30
    return False


def page_text_fragment(sections: list[Any] | None, limit: int = MAX_PAGE_TEXT) -> str:
    """web_research 的 sections → 前几段正文片段（不求全文）。"""
    bits = []
    total = 0
    for sec in sections or []:
        text = ""
        if isinstance(sec, dict):
            text = str(sec.get("text") or "")
        elif isinstance(sec, str):
            text = sec
        text = " ".join(text.split())
        if len(text) < 8:      # 跳过「模块 |」这类导航残片
            continue
        bits.append(text)
        total += len(text)
        if total >= limit:
            break
    return _clip("／".join(bits), limit)


def screen_fragment(screen_text: Any, limit: int = MAX_SCREEN_TEXT) -> str:
    """截图 OCR 文字 → 前若干行片段。"""
    raw = str(screen_text or "").strip()
    if not raw:
        return ""
    lines = [" ".join(x.split()) for x in raw.splitlines()]
    lines = [x for x in lines if len(x) >= 2]
    return _clip("／".join(lines[:12]), limit)


def build_question(identity: str, page_text: str, screen_text: str,
                   danmaku: str, desktop: str,
                   search_terms: str = "", work_context: str = "") -> tuple[str, str]:
    """组装提问与素材。空素材整段跳过。

    2026-11-13 用户口径：要和「他现在正在进行、不可打扰的工作」比对——
    与工作无关且属于娱乐，才判娱乐。所以把工作上下文和搜索词都带进去。
    """
    q = ("他现在正在看这个页面/视频。请判断：这跟他手上正在做的事情有关吗？"
         "如果无关、且内容属于娱乐消遣，就判「娱乐」；如果和他在做的事相关（查资料、"
         "工作、学习），判「工作」；实在看不出就判「不确定」。"
         "请只回答两行：第一行一个词——「工作」「娱乐」或「不确定」；"
         "第二行用不超过十个字描述他在做什么。")
    parts = []
    if identity:
        parts.append("【当前活动页面】" + _clip(identity, MAX_TITLE + 80))
    if search_terms:
        parts.append("【他刚搜索过】" + _clip(search_terms, 160))
    if work_context:
        parts.append("【他手上在做的事】" + _clip(work_context, MAX_DESKTOP))
    if page_text:
        parts.append("【页面文字片段】" + _clip(page_text, MAX_PAGE_TEXT))
    if screen_text:
        parts.append("【屏上文字】" + _clip(screen_text, MAX_SCREEN_TEXT))
    if danmaku:
        parts.append("【弹幕】" + _clip(danmaku, MAX_DANMAKU))
    if desktop:
        parts.append("【他桌面】" + _clip(desktop, MAX_DESKTOP))
    return q, "\n".join(parts)


def extract_search_terms(screen_text: str, page_text: str, title: str = "") -> str:
    """从屏上文字/页面文字里找「搜索框里的词」——判断他刚搜了什么。

    只做保守提取：出现「搜索」「搜」等字样附近的一小段，或页面标题本身就是
    搜索结果的形态（"xxx - 搜索"）。取不到返回空串。
    """
    import re
    bits = []
    hay = " ".join([str(screen_text or ""), str(page_text or ""), str(title or "")])
    for m in re.finditer(r"(?:搜索|搜了|查询)[:：\s]*([^\s，。；／|]{2,20})", hay):
        tok = m.group(1).strip()
        if tok and tok not in bits:
            bits.append(tok)
        if len(bits) >= 3:
            break
    return " / ".join(bits)


def parse_verdict(advice: Any) -> tuple[str, str]:
    """辅助模型回答 → (verdict, activity_label)。

    沿用已修好的否定语境逻辑：先判「跟娱乐无关」→工作，再判「跟工作无关」→娱乐。
    activity_label 取第二行（模型的简要描述）；没有就返回空串。
    """
    text = str(advice or "").strip()
    if not text:
        return VERDICT_UNKNOWN, ""
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    head = lines[0] if lines else text
    label = ""
    for line in lines[1:]:
        # 取「两行」格式里的第二行，去掉可能的序号/前缀
        cand = line.lstrip("0123456789.、:： ").strip()
        if cand and len(cand) <= 30:
            label = cand
            break
    low = text.lower()

    # 反向否定优先（否则「跟桌面工作无关，属于娱乐」会被「工作」误吞）
    for neg in ("不是娱乐", "跟娱乐无关", "和娱乐无关", "与娱乐无关", "娱乐无关"):
        if neg in low:
            return VERDICT_WORK, label
    for neg in ("跟工作无关", "和工作无关", "与工作无关", "与工作内容无关",
                "跟工作内容无关", "工作内容基本无关", "不是工作", "不相关", "没关系", "无关"):
        if neg in low:
            return VERDICT_ENTERTAINMENT, label

    # 首行单字回答最可靠（含「不确定」这一档）
    h = head.lower()
    if h.startswith("不确定") or h in ("unknown", "看不出来"):
        return VERDICT_UNKNOWN, label
    if h.startswith("工作") or h in ("work", "学习"):
        return VERDICT_WORK, label
    if h.startswith("娱乐") or h in ("entertainment", "fun"):
        return VERDICT_ENTERTAINMENT, label

    work_pos = max((low.rfind(w) for w in ("工作", "学习", "编程", "教程", "文档", "代码", "work")), default=-1)
    ent_pos = max((low.rfind(w) for w in ("娱乐", "游戏", "搞笑", "综艺", "短视频", "直播", "entertainment")), default=-1)
    if work_pos < 0 and ent_pos < 0:
        return VERDICT_UNKNOWN, label
    if ent_pos < 0:
        return VERDICT_WORK, label
    if work_pos < 0:
        return VERDICT_ENTERTAINMENT, label
    return (VERDICT_WORK if work_pos > ent_pos else VERDICT_ENTERTAINMENT), label


def to_scene(verdict: str) -> str:
    """verdict → followup_ladder 的场景常量。"""
    if verdict == VERDICT_WORK:
        return "work_video"          # 工作相关 → 不出声
    if verdict == VERDICT_ENTERTAINMENT:
        return "amusement"           # 娱乐 → 继续追问
    return "unknown"                 # 判不出 → 不打扰
