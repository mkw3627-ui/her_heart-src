# -*- coding: utf-8 -*-
"""感知闸门纯函数测试：屏幕 / 声音 / 视频 / 在场 → 情境卡 → 候选动作。

全部纯内存，不调用任何宿主接口、不读文件、不联网。
覆盖：
- 空快照 / 坏形状不抛异常，卡片字段退化为空；
- 工作窗口 → task_importance 高、打扰代价上浮；休闲窗口 → 低；
- 素材价值 × (1 − 打扰代价) 的强度计算；
- 只有 fresh 素材才生成候选（同一首歌不每拍复读）；
- 窗口标题当数据：换行压平、超长截断。
"""

import os
import sys

import pytest

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from engine.situation import build_card, candidates, material_key  # noqa: E402


def snap(**parts):
    return {"at": 1000.0, "parts": parts, "errors": []}


def test_empty_snapshot_is_safe():
    card = build_card({})
    assert card["what_you_do"] == ""
    assert card["task_importance"] == 0.45
    assert card["speakable_material"] == []
    assert candidates({}) == []
    assert material_key({}) == ""


def test_work_window_raises_importance_and_cost():
    card = build_card(snap(
        screen={"ok": True, "fresh": True,
                "windows": [{"app": "Code", "title": "her_heart — choice.py", "minimized": False}]},
        presence={"ok": True, "state": "busy_active", "state_label": "你在用电脑"},
    ))
    assert card["app_category"] == "work"
    assert card["task_importance"] == 0.85
    # busy_active 0.65 + 工作窗口 0.15
    assert card["interruptibility"] == 0.80
    # 工作场景下「顺着在做的事问一句」素材价值 0.30，扣打扰后 0.06 → 低于承诺阈值
    context = [m for m in card["speakable_material"] if m["kind"] == "context"][0]
    assert context["value"] == 0.30
    assert candidates(snap(
        screen={"ok": True, "fresh": True,
                "windows": [{"app": "Code", "title": "choice.py", "minimized": False}]},
        presence={"ok": True, "state": "busy_active"},
    ))[0]["strength"] == 0.06


def test_leisure_video_and_music_make_speakable_material():
    raw = snap(
        screen={"ok": True, "fresh": True,
                "windows": [{"app": "bilibili", "title": "某视频", "minimized": False}]},
        presence={"ok": True, "state": "watching", "state_label": "你在、在看东西"},
        audio={"ok": True, "available": True, "title": "晴天", "artist": "周杰伦",
               "scene_kind": "music", "fresh": True},
        video={"ok": True, "playing": True, "title": "某视频", "fresh": True},
    )
    card = build_card(raw)
    assert card["app_category"] == "leisure"
    kinds = [m["kind"] for m in card["speakable_material"]]
    assert kinds == ["music", "video", "context"]
    # watching 0.30 + 视频 0.20 = 0.50
    assert card["interruptibility"] == 0.50
    got = {c["action"]: c for c in candidates(raw)}
    assert set(got) == {"speak.comment.music", "speak.comment.video", "speak.ask.context"}
    # 歌/视频是轻旁白：只看四成打扰代价（0.50 × 0.45 = 0.225），
    # 顺着情境问一句仍吃全额代价（0.50）。
    assert got["speak.comment.music"]["strength"] == pytest.approx(0.75 * 0.775, abs=1e-4)
    assert got["speak.comment.video"]["strength"] == pytest.approx(0.70 * 0.775, abs=1e-4)
    assert got["speak.ask.context"]["strength"] == pytest.approx(0.50 * 0.50, abs=1e-4)
    assert got["speak.comment.music"]["reason_code"] == "L7.situation.music"


def test_coding_with_music_comments_song_not_code():
    """验收：写代码+放歌 → 评歌不评代码。

    工作窗口把「顺着代码问一句」压到 0.06（低于承诺阈值），
    但同一时刻的歌曲旁白仍过线（> 0.3），所以她只会提歌、不会打扰代码。
    """
    raw = snap(
        screen={"ok": True, "fresh": True,
                "windows": [{"app": "Code", "title": "her_heart — choice.py",
                             "minimized": False}]},
        presence={"ok": True, "state": "busy_active"},
        audio={"ok": True, "available": True, "title": "晴天", "artist": "周杰伦",
               "fresh": True},
    )
    card = build_card(raw)
    assert card["app_category"] == "work"
    music = [m for m in card["speakable_material"] if m["kind"] == "music"][0]
    context = [m for m in card["speakable_material"] if m["kind"] == "context"][0]
    assert music["cost"] < context["cost"]  # 轻旁白不吃全额工作惩罚
    got = {c["action"]: c["strength"] for c in candidates(raw)}
    assert got["speak.comment.music"] > 0.3          # 歌可以说
    assert got["speak.ask.context"] < 0.3           # 代码不打扰
    assert got["speak.comment.music"] > got["speak.ask.context"] * 5


def test_not_fresh_material_is_not_repeated():
    raw = snap(
        audio={"ok": True, "available": True, "title": "晴天", "artist": "周杰伦",
               "fresh": False},
        presence={"ok": True, "state": "chatting"},
    )
    assert [m["kind"] for m in build_card(raw)["speakable_material"]] == ["music"]
    assert candidates(raw) == []


def test_title_is_data_flattened_and_truncated():
    raw = snap(
        screen={"ok": True, "fresh": True,
                "windows": [{"app": "Code", "title": "a\nb\tc " + "x" * 200,
                             "minimized": False}]},
        presence={"ok": True, "state": "idle_unknown"},
    )
    card = build_card(raw)
    assert "\n" not in card["what_you_do"]
    assert "\t" not in card["what_you_do"]
    assert len(card["what_you_do"]) <= 80
    assert card["what_you_do"].startswith("a b c")


def test_material_key_tracks_window_and_media():
    base = snap(audio={"ok": True, "available": True, "title": "晴天", "artist": "周杰伦"})
    other = snap(audio={"ok": True, "available": True, "title": "七里香", "artist": "周杰伦"})
    assert material_key(base) != material_key(other)
    assert material_key(base) == material_key(base)


# ── 深素材（2026-11-11 判断闸门补完）────────────────────────────────────－
def test_music_deep_material_makes_evaluation_material():
    """歌名 + 节拍/情绪/歌词候选 → 素材是「可评价」的，不再只是『正在听《X》』。"""
    raw = snap(
        presence={"ok": True, "state": "idle_unknown"},
        audio={"ok": True, "available": True, "title": "晴天", "artist": "周杰伦",
               "fresh": True,
               "context_summary": "约 96 BPM；情绪线索 nostalgic；歌词候选「故事的小黄花」",
               "context": {"bpm": 96.0, "mood": "nostalgic",
                           "lyrics": ["故事的小黄花"]}},
    )
    music = [m for m in build_card(raw)["speakable_material"] if m["kind"] == "music"][0]
    assert "96 BPM" in music["text"]
    assert "歌词候选" in music["text"]
    # 有深素材时素材价值略升（0.75 → 0.78），但不是新的闸门。
    assert music["value"] == 0.78
    got = {c["action"]: c for c in candidates(raw)}["speak.comment.music"]
    assert "96 BPM" in got["reason"]


def test_music_without_deep_material_keeps_old_value():
    raw = snap(
        presence={"ok": True, "state": "idle_unknown"},
        audio={"ok": True, "available": True, "title": "晴天", "artist": "周杰伦",
               "fresh": True},
    )
    music = [m for m in build_card(raw)["speakable_material"] if m["kind"] == "music"][0]
    assert music["value"] == 0.75
    assert music["text"] == "主人正在听《晴天》— 周杰伦"


def test_video_deep_material_enriches_reason_and_cost():
    """简介/弹幕高峰/热评/梗接进候选理由；看得投入时打扰代价再抬一点。"""
    raw = snap(
        presence={"ok": True, "state": "watching"},
        video={"ok": True, "playing": True, "title": "离谱实验", "fresh": True,
               "current_context": {
                   "intro": "用家用材料复现离谱实验",
                   "hotspots": [{"at": 12.3, "label": "00:12", "emotion": "吐槽",
                                 "sample": "这也行？"}],
                   "hot_comments": ["UP 主自己都笑了"],
                   "meme_hints": ["离谱"],
               }},
    )
    card = build_card(raw)
    video = [m for m in card["speakable_material"] if m["kind"] == "video"][0]
    assert "简介" in video["text"]
    assert "热评" in video["text"]
    assert "梗" in video["text"]
    assert "这也行？" in video["text"]
    assert video["value"] == 0.74
    # watching 0.30 + 视频 0.20 + 深素材 0.05 = 0.55
    assert card["interruptibility"] == 0.55
    got = {c["action"]: c for c in candidates(raw)}["speak.comment.video"]
    assert "离谱实验" in got["reason"] and "简介" in got["reason"]


def test_video_without_deep_material_keeps_old_behavior():
    raw = snap(
        presence={"ok": True, "state": "watching"},
        video={"ok": True, "playing": True, "title": "某视频", "fresh": True},
    )
    card = build_card(raw)
    video = [m for m in card["speakable_material"] if m["kind"] == "video"][0]
    assert video["text"] == "主人正在看视频《某视频》"
    assert video["value"] == 0.70
    assert card["interruptibility"] == 0.50   # watching 0.30 + 视频 0.20，没有额外加成


# ── 前台窗口识别（2026-11-12）：build_card 复用 _pick_front_window ──────

def test_foreground_window_is_used_for_context_material():
    """foreground=true 窗口即使排在置顶的 N.E.K.O 之后，也作为 what_you_do / context 素材。"""
    raw = snap(
        screen={"ok": True, "fresh": True,
                "windows": [
                    {"app": "N.E.K.O.exe", "title": "示例角色", "minimized": False, "foreground": False},
                    {"app": "msedge.exe", "title": "翻译 - 搜索", "minimized": False,
                     "foreground": True},
                ]},
        presence={"ok": True, "state": "idle_unknown"},
    )
    card = build_card(raw)
    assert card["app"] == "msedge.exe"
    assert card["what_you_do"] == "翻译 - 搜索"
    ctx = [m for m in card["speakable_material"] if m["kind"] == "context"][0]
    assert "翻译 - 搜索" in ctx["text"]
    assert "N.E.K.O" not in ctx["text"]


def test_missing_foreground_falls_back_to_first_non_minimized():
    """旧版 window.list 没给 foreground → 退回第一个非最小化窗口（原行为不变）。"""
    raw = snap(
        screen={"ok": True, "fresh": True,
                "windows": [
                    {"app": "a.exe", "title": "最小化", "minimized": True},
                    {"app": "b.exe", "title": "可见", "minimized": False},
                ]},
        presence={"ok": True, "state": "idle_unknown"},
    )
    card = build_card(raw)
    assert card["app"] == "b.exe"
    assert card["what_you_do"] == "可见"
