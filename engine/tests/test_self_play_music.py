# -*- coding: utf-8 -*-
"""自播标记（2026-11-12）单测。

背景：11:39:05 她说「这歌节奏挺稳」，但歌是**她自己** music.play 放的，
主人根本没在听（11:39:38 主人说「宝宝我没有放歌哦」）。
这里锁死：自播的歌不再被说成「主人在听」。
"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_PLUGIN = os.path.abspath(os.path.join(_HERE, "..", ".."))
if _PLUGIN not in sys.path:
    sys.path.insert(0, _PLUGIN)

from engine.situation import _music_text  # noqa: E402

import importlib.util as _ilu  # noqa: E402


def _load_same_track():
    """从 her_heart/__init__.py 里只取出 _same_track（不导入整个插件，避免宿主依赖）。"""
    import ast
    init_path = os.path.join(_PLUGIN, "__init__.py")
    src = open(init_path, encoding="utf-8").read()
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "_same_track":
            ns: dict = {}
            exec(compile(ast.Module(body=[node], type_ignores=[]), init_path, "exec"), ns)
            return ns["_same_track"]
    raise AssertionError("_same_track not found")


def test_self_played_music_is_not_described_as_owner_listening():
    text = _music_text({"title": "Let my music Play", "artist": "AAPKASmusic",
                        "self_played": True, "played_by": "self"})
    assert not text.startswith("主人正在听")
    assert "我自己刚放的" in text
    assert "不是主人在听" in text


def test_owner_music_keeps_original_wording():
    text = _music_text({"title": "星海远航", "artist": "某歌手"})
    assert text.startswith("主人正在听《星海远航》")
    assert "我自己刚放的" not in text


def test_self_played_flag_false_falls_back_to_owner_wording():
    text = _music_text({"title": "歌", "self_played": False})
    assert text.startswith("主人正在听《歌》")


def test_same_track_matches_exact_and_substring_variants():
    same = _load_same_track()
    assert same("Let my music Play", "Let my music Play")
    assert same("Let my music Play", "Let my music Play（with u.）")
    assert same("let  my music play", "LET MY MUSIC PLAY")


def test_same_track_rejects_different_songs_and_blanks():
    same = _load_same_track()
    assert not same("星海远航", "Let my music Play")
    assert not same("", "任意")
    assert not same("任意", "")
