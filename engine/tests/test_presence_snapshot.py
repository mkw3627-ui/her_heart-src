# -*- coding: utf-8 -*-
"""主动感知快照（presence_snapshot）单测。

纯函数，不连宿主。覆盖：空清单不注入 / 前台排最前 / 最小化不列 /
前台不确定时的措辞 / 条数上限 / 内部参考前缀与诚实尾注。
"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_PLUGIN = os.path.abspath(os.path.join(_HERE, "..", ".."))
if _PLUGIN not in sys.path:
    sys.path.insert(0, _PLUGIN)

from engine.presence_snapshot import MAX_LISTED, build_presence_snapshot  # noqa: E402


def _w(app, title, *, fg=False, minimized=False):
    return {"app": app, "title": title, "foreground": fg, "minimized": minimized}


def test_empty_windows_returns_empty_so_caller_skips_injection():
    assert build_presence_snapshot(None) == ""
    assert build_presence_snapshot([]) == ""


def test_all_minimized_returns_empty():
    assert build_presence_snapshot([_w("QQ.exe", "QQ", minimized=True)]) == ""


def test_foreground_window_listed_first_and_labelled_as_front():
    text = build_presence_snapshot([
        _w("msedge.exe", "B站", fg=False),
        _w("QQ.exe", "N.E.K.O. -NekoClaw", fg=True),
    ])
    lines = text.splitlines()
    assert "前台是" in lines[0]
    assert lines[1] == "- 前台：QQ.exe · N.E.K.O. -NekoClaw"
    assert lines[2] == "- 可见：msedge.exe · B站"


def test_no_foreground_marked_as_uncertain():
    text = build_presence_snapshot([_w("QQ.exe", "QQ", fg=False)])
    assert "前台不确定" in text.splitlines()[0]
    assert "- 前台：" not in text
    assert "- 可见：QQ.exe · QQ" in text


def test_minimized_window_is_not_listed():
    text = build_presence_snapshot([
        _w("QQ.exe", "QQ", fg=True),
        _w("chrome.exe", "隐藏的标签", minimized=True),
    ])
    assert "隐藏的标签" not in text


def test_listing_is_capped_at_max_listed():
    windows = [_w("app%d.exe" % i, "t%d" % i) for i in range(MAX_LISTED + 5)]
    text = build_presence_snapshot(windows)
    bullet_lines = [line for line in text.splitlines() if line.startswith("- ")]
    assert len(bullet_lines) == MAX_LISTED


def test_snapshot_carries_internal_reference_prefix_and_honesty_tail():
    text = build_presence_snapshot([_w("QQ.exe", "QQ", fg=True)])
    assert text.startswith("（内部参考，不要原样复述）")
    assert "这是快照，不是实时画面" in text.splitlines()[-1]


def test_missing_app_and_title_fall_back_to_placeholders():
    text = build_presence_snapshot([_w("", "", fg=True)])
    assert "未知应用 · 无标题" in text


def test_host_own_window_is_labelled_as_self_not_owner_activity():
    # 11:41 的真实场景：她把自己的 N.E.K.O 窗口当成主人在用，去评论「你在那个窗口里折腾」。
    text = build_presence_snapshot([
        _w("N.E.K.O.exe", "Project N.E.K.O.", fg=True),
        _w("ToDesk.exe", "ToDesk", fg=False),
    ])
    front_line = text.splitlines()[1]
    assert front_line.startswith("- 前台：N.E.K.O.exe · Project N.E.K.O.")
    assert "这是你自己的窗口/宿主程序" in front_line
    todesk_line = [line for line in text.splitlines() if "ToDesk.exe" in line][0]
    assert "这是你自己的窗口" not in todesk_line


def test_self_label_is_case_insensitive_on_app_name():
    text = build_presence_snapshot([_w("n.e.k.o.EXE", "示例角色 Terminal", fg=True)])
    assert "这是你自己的窗口/宿主程序" in text


def test_owner_windows_are_not_labelled_as_self():
    text = build_presence_snapshot([_w("QQ.exe", "N.E.K.O. -NekoClaw开发组", fg=True)])
    assert "这是你自己的窗口" not in text
