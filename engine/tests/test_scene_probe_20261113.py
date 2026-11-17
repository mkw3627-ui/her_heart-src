# -*- coding: utf-8 -*-
"""屏幕情境判定（2026-11-13）单测：A~E 分支 + fail-safe。"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
for p in (_PLUGIN, _ENGINE):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine import scene_probe as sp  # noqa: E402


def _w(app, title, fg=False, minimized=False):
    return {"app": app, "title": title, "foreground": fg, "minimized": minimized}


def test_foreground_editor_is_important_work():
    scene, reason = sp.detect_scene([_w("Code.exe", "her_heart - Visual Studio Code", fg=True)])
    assert scene == sp.SCENE_IMPORTANT_WORK


def test_foreground_terminal_is_important_work():
    scene, _ = sp.detect_scene([_w("WindowsTerminal.exe", "PowerShell", fg=True)])
    assert scene == sp.SCENE_IMPORTANT_WORK


def test_amusement_video_detected():
    scene, _ = sp.detect_scene([_w("msedge.exe", "鬼畜视频 12:34_哔哩哔哩", fg=True)])
    assert scene == sp.SCENE_AMUSEMENT


def test_work_video_detected():
    scene, _ = sp.detect_scene([_w("msedge.exe", "Python 教程_BV1xx411c7mD_哔哩哔哩", fg=True)])
    assert scene == sp.SCENE_WORK_VIDEO


def test_phone_screen_detected():
    scene, _ = sp.detect_scene([_w("scrcpy.exe", "手机投屏", fg=True)])
    assert scene == sp.SCENE_ON_PHONE


def test_static_screen_is_idle():
    scene, _ = sp.detect_scene([_w("explorer.exe", "文件夹")], screen_static=True)
    assert scene == sp.SCENE_IDLE


def test_empty_windows_is_unknown():
    assert sp.detect_scene([])[0] == sp.SCENE_UNKNOWN
    assert sp.detect_scene(None)[0] == sp.SCENE_UNKNOWN


def test_unrecognized_window_is_unknown_failsafe():
    scene, reason = sp.detect_scene([_w("foo.exe", "看不懂的东西")], screen_static=False)
    assert scene == sp.SCENE_UNKNOWN
    assert reason == "no_rule_matched"


def test_minimized_noise_is_ignored():
    # 最小化的 B 站窗口不该让她误判成在看视频
    scene, _ = sp.detect_scene([_w("Code.exe", "main.py - Visual Studio Code", fg=True),
                                _w("msedge.exe", "鬼畜 - 哔哩哔哩", minimized=True)])
    assert scene == sp.SCENE_IMPORTANT_WORK


def test_unknown_scene_maps_to_skip_branch():
    from engine import followup_ladder as ladder
    assert ladder.scene_branch(sp.SCENE_UNKNOWN)["action"] == "skip"
