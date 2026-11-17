# -*- coding: utf-8 -*-
"""通用页面活动判定（2026-11-13）单测：非 B 站页面 / B1B2 降级 / fail-safe。"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for p in (_PLUGIN, _ENGINE):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine import page_activity as pa  # noqa: E402
from engine import followup_ladder as ladder  # noqa: E402


# ── 关键词 / 含糊标题 ─────────────────────────────────────
def test_keywords_strip_site_suffix():
    assert "哔哩哔哩" not in pa.keywords_from_title("Python 教程 - 哔哩哔哩")
    assert "Python" in pa.keywords_from_title("Python 教程 - 哔哩哔哩")


def test_vague_title_detection():
    assert pa.is_vague_title("某某合集") is True
    assert pa.is_vague_title("在线视频") is True
    assert pa.is_vague_title("Python 官方教程 第三章 函数与模块") is False


# ── 前台页面身份 ─────────────────────────────────────────
def test_page_identity_prefers_foreground_tab():
    tabs = [{"title": "背景页", "site": "bg.com", "foreground": False},
            {"title": "Open Design Cloud", "site": "open-design.ai", "foreground": True}]
    ident = pa.page_identity(tabs)
    assert "Open Design Cloud" in ident
    assert "open-design.ai" in ident


def test_page_identity_falls_back_to_window():
    ident = pa.page_identity([], [{"app": "Code.exe", "title": "main.py",
                                  "foreground": True, "minimized": False}])
    assert "Code.exe" in ident and "main.py" in ident


def test_page_identity_empty_when_nothing():
    assert pa.page_identity([], []) == ""


# ── 文字片段 ─────────────────────────────────────────────
def test_page_text_fragment_skips_nav_noise():
    secs = [{"text": "模块 |"}, {"text": "这是一个编程教程，讲解 Python 语法。"}]
    frag = pa.page_text_fragment(secs)
    assert "模块" not in frag
    assert "编程教程" in frag


def test_screen_fragment_takes_lines():
    frag = pa.screen_fragment("第一行标题\n第二行内容\n第三行")
    assert "第一行标题" in frag and "第二行内容" in frag


def test_fragments_empty_on_missing():
    assert pa.page_text_fragment(None) == ""
    assert pa.screen_fragment(None) == ""


# ── 判定解析 ─────────────────────────────────────────────
def test_parse_two_line_answer():
    v, label = pa.parse_verdict("娱乐\n刷短视频")
    assert v == pa.VERDICT_ENTERTAINMENT
    assert label == "刷短视频"


def test_parse_work_answer():
    v, label = pa.parse_verdict("工作\n查编程资料")
    assert v == pa.VERDICT_WORK
    assert label == "查编程资料"


def test_parse_negation_logic():
    assert pa.parse_verdict("这跟工作无关，属于娱乐。")[0] == pa.VERDICT_ENTERTAINMENT
    assert pa.parse_verdict("这不是娱乐，是工作用的教程。")[0] == pa.VERDICT_WORK


def test_parse_unknown_on_empty():
    assert pa.parse_verdict("")[0] == pa.VERDICT_UNKNOWN
    assert pa.parse_verdict(None)[0] == pa.VERDICT_UNKNOWN


def test_to_scene_mapping():
    assert pa.to_scene(pa.VERDICT_WORK) == "work_video"
    assert pa.to_scene(pa.VERDICT_ENTERTAINMENT) == "amusement"
    assert pa.to_scene(pa.VERDICT_UNKNOWN) == "unknown"


# ── 素材组装 ─────────────────────────────────────────────
def test_build_question_skips_empty_sections():
    q, page = pa.build_question("某页面（a.com）", "", "", "", "")
    assert "【当前活动页面】" in page
    assert "【页面文字片段】" not in page
    assert "【弹幕】" not in page


def test_build_question_includes_non_bili_page_text():
    q, page = pa.build_question("某篇文章（blog.com）", "正文片段：讲前端框架",
                                "屏上文字：点赞 收藏", "", "Code.exe")
    assert "【页面文字片段】" in page
    assert "【屏上文字】" in page
    assert "【他桌面】" in page


# ── 分支可达 + 降级 ──────────────────────────────────────
def test_entertainment_reaches_ask_branch():
    assert ladder.scene_branch(pa.to_scene(pa.VERDICT_ENTERTAINMENT))["speak"] is True


def test_work_reaches_quiet_branch():
    assert ladder.scene_branch(pa.to_scene(pa.VERDICT_WORK))["speak"] is False


def test_unknown_failsafe_no_interruption():
    assert ladder.scene_branch(pa.to_scene(pa.VERDICT_UNKNOWN))["action"] == "skip"


def test_b1_failure_still_has_screen_fragment():
    # B1（静态页）拿不到 → 只剩 B2 截图片段，仍能组成素材
    q, page = pa.build_question("某站（x.com）", "", "屏上文字：正在播放综艺节目", "", "")
    assert "【屏上文字】" in page
    assert "【页面文字片段】" not in page


def test_b2_failure_still_has_page_text():
    q, page = pa.build_question("某站（x.com）", "正文：这是工作文档", "", "", "")
    assert "【页面文字片段】" in page
    assert "【屏上文字】" not in page


def test_both_fail_only_identity_still_judgeable():
    q, page = pa.build_question("某站（x.com）", "", "", "", "")
    assert "【当前活动页面】" in page
    assert page.strip() != ""


# ── 2026-11-13 新口径：只认活动页面 / 只有真在看视频才进视频模式 ──
def test_page_identity_rejects_background_tab():
    # 无活动标签、只有后台标签 → 不再拿 tabs[0] 凑数
    tabs = [{"title": "后台页", "site": "bg.com", "foreground": False, "active": False}]
    assert pa.page_identity(tabs) == ""


def test_page_identity_rejects_non_foreground_window():
    win = [{"app": "Code.exe", "title": "x", "foreground": False, "minimized": False}]
    assert pa.page_identity([], win) == ""


def test_active_tab_picks_foreground_only():
    tabs = [{"title": "后台", "foreground": False, "active": False},
            {"title": "当前", "foreground": True, "active": False}]
    assert (pa.active_tab(tabs) or {}).get("title") == "当前"


def test_is_video_page_distinguishes_listing():
    assert pa.is_video_page("某视频_BV1xx411c7mD") is True
    assert pa.is_video_page("某片 12:34") is True
    assert pa.is_video_page("哔哩哔哩 (゜-゜)つロ 干杯~-bilibili") is False


def test_is_listing_page_detects_home():
    assert pa.is_listing_page("哔哩哔哩 (゜-゜)つロ 干杯~-bilibili") is True
    assert pa.is_listing_page("首页推荐 - 某站") is True
    assert pa.is_listing_page("某视频 12:34") is False


def test_extract_search_terms():
    assert "Python" in pa.extract_search_terms("搜索: Python", "", "")
    assert pa.extract_search_terms("没有任何搜索", "", "") == ""


def test_build_question_includes_work_context_and_search():
    q, page = pa.build_question("某页面（a.com）", "", "", "", "",
                                search_terms="flutter 教程", work_context="近期在用：Code.exe")
    assert "【他刚搜索过】" in page
    assert "【他手上在做的事】" in page
    assert "比对" in q or "有关" in q
