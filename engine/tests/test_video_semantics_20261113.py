# -*- coding: utf-8 -*-
"""视频语义判定（2026-11-13）单测：素材组装 + 结论解析 + 分支覆盖。"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for p in (_PLUGIN, _ENGINE):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine import video_semantics as vs  # noqa: E402
from engine import scene_probe as sp  # noqa: E402
from engine import followup_ladder as ladder  # noqa: E402


# ── 弹幕整理 ─────────────────────────────────────────────
def test_summarize_danmaku_strips_timestamps_and_dedupes():
    raw = ["[0:00] 哈哈", "[0:01] 哈哈", "[0:02] 这个函数我懂了"]
    text = vs.summarize_danmaku(raw)
    assert "0:00" not in text
    assert text.count("哈哈") == 1
    assert "这个函数我懂了" in text


def test_summarize_danmaku_empty_is_empty():
    assert vs.summarize_danmaku([]) == ""
    assert vs.summarize_danmaku(None) == ""


def test_desktop_context_prefers_foreground():
    windows = [
        {"app": "Code.exe", "title": "main.py", "foreground": True, "minimized": False},
        {"app": "msedge.exe", "title": "B站", "foreground": False, "minimized": False},
    ]
    text = vs.desktop_context(windows)
    assert "Code.exe" in text
    assert "B站" not in text


def test_desktop_context_skips_minimized():
    windows = [{"app": "Hidden.exe", "title": "x", "minimized": True}]
    assert vs.desktop_context(windows) == ""


# ── 结论解析 ─────────────────────────────────────────────
def test_parse_verdict_work():
    assert vs.parse_verdict("这个视频是编程教程，属于工作。")[0] == vs.VERDICT_WORK


def test_parse_verdict_entertainment():
    assert vs.parse_verdict("纯娱乐，跟工作没关系。")[0] == vs.VERDICT_ENTERTAINMENT


def test_parse_verdict_last_word_wins():
    # 两句都出现时，以最后给出的结论为准
    assert vs.parse_verdict("虽然是工作相关的话题，但整体是娱乐向。")[0] == vs.VERDICT_ENTERTAINMENT


def test_parse_verdict_unknown_on_empty():
    assert vs.parse_verdict("")[0] == vs.VERDICT_UNKNOWN
    assert vs.parse_verdict(None)[0] == vs.VERDICT_UNKNOWN


def test_parse_verdict_unknown_on_irrelevant():
    assert vs.parse_verdict("我看不出这是什么。")[0] == vs.VERDICT_UNKNOWN


def test_parse_verdict_real_model_answer_negative_wording():
    # 2026-11-13 实跑真实回答：「与桌面上的工作内容基本无关，属于娱乐」
    # （「工作」出现在「娱乐」之前，旧逻辑会误判成工作）
    real = ("这个视频与桌面上的工作内容基本无关，属于娱乐。页面文字显示正在播放B站"
            "VOCALOID电波曲视频，弹幕多为趣味吐槽。")
    assert vs.parse_verdict(real)[0] == vs.VERDICT_ENTERTAINMENT


def test_parse_verdict_negative_about_entertainment_is_work():
    assert vs.parse_verdict("这不是娱乐，是他工作需要看的教程。")[0] == vs.VERDICT_WORK


# ── 提问组装 ─────────────────────────────────────────────
def test_build_question_contains_all_materials():
    q, page = vs.build_question("Python 教程 - 哔哩哔哩", "老师讲得好", "Code.exe main.py")
    assert "工作" in q and "娱乐" in q
    assert "Python 教程" in page
    assert "老师讲得好" in page
    assert "Code.exe" in page


def test_build_question_omits_empty_sections():
    _, page = vs.build_question("标题", "", "")
    assert "标题" in page
    assert "弹幕" not in page
    assert "桌面" not in page


# ── 画面理解素材（2026-11-13 补漏）──────────────────────────
def test_vision_text_extracted_from_observation():
    got = {"ok": True,
           "observation": "画面是一个视频播放器，正在播放动画",
           "screen_text": "弹幕：好看"}
    text = vs.vision_text_from(got)
    assert "视频播放器" in text
    assert "弹幕：好看" in text


def test_vision_text_empty_when_missing():
    assert vs.vision_text_from(None) == ""
    assert vs.vision_text_from({}) == ""
    assert vs.vision_text_from({"ok": True}) == ""


def test_build_question_includes_vision_section():
    _, page = vs.build_question("标题", "弹幕内容", "Code.exe", vision_text="画面是编程教程")
    assert "【视频画面】" in page
    assert "画面是编程教程" in page
    # 画面排在标题之后、弹幕之前
    assert page.index("【视频标题】") < page.index("【视频画面】") < page.index("【弹幕】")


def test_build_question_without_vision_is_unchanged():
    # 画面缺失时，素材与旧版一致（不出现【视频画面】段）
    _, page = vs.build_question("标题", "弹幕内容", "Code.exe", vision_text="")
    assert "【视频画面】" not in page
    assert "【视频标题】" in page and "【弹幕】" in page


def test_vision_missing_does_not_block_fallback_chain():
    # 画面缺失 → 判定链仍能继续；语义失败则回落标题规则，再判不出 → unknown 不打扰
    scene, _ = sp.detect_scene([{"app": "msedge.exe", "title": "鬼畜 12:34_哔哩哔哩_bilibili",
                                 "foreground": True, "minimized": False}])
    assert scene == sp.SCENE_AMUSEMENT
    assert ladder.scene_branch(sp.SCENE_UNKNOWN)["action"] == "skip"


# ── 分支可达性（语义结论 → 场景分支）────────────────────
def test_semantic_work_maps_to_skip_branch():
    assert ladder.scene_branch(sp.SCENE_WORK_VIDEO)["action"] == "quiet"


def test_semantic_entertainment_maps_to_ask_branch():
    assert ladder.scene_branch(sp.SCENE_AMUSEMENT)["speak"] is True


def test_fallback_to_title_rule_when_semantic_fails():
    # 语义判定返回 None（失败/超时）→ 调用方沿用标题规则结论
    scene, reason = sp.detect_scene([{"app": "msedge.exe", "title": "鬼畜 12:34_哔哩哔哩_bilibili",
                                      "foreground": True, "minimized": False}])
    assert scene == sp.SCENE_AMUSEMENT  # 标题规则仍可判出


def test_failsafe_unknown_means_no_interruption():
    assert ladder.scene_branch(sp.SCENE_UNKNOWN)["action"] == "skip"
