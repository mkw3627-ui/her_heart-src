"""主人发言前的「现状快照」：把窗口清单压成一段静默的内部参考文本（纯函数）。

只做格式化，不做 I/O。调用方（``__init__``）负责取窗口清单、决定何时注入。
注入时走 ``visibility=[] + ai_behavior="read"``：只进上下文、不出声、不逼她播报。
"""
from __future__ import annotations

from typing import Any

# 快照里最多列几个窗口：太多会把提示词撑胖，且多数是残留/不可见窗口。
MAX_LISTED = 8

# 宿主自己的窗口（她所在的 N.E.K.O 进程）。这些窗口是她自己的界面，不是主人的活动，
# 必须标注清楚，否则她会把「自己的窗口」当成主人在用、去评论（如「你在那个窗口里折腾啥」）。
SELF_APP_NAMES = frozenset({"n.e.k.o.exe"})
SELF_WINDOW_NOTE = "（这是你自己的窗口/宿主程序，不是主人在用的窗口，别把它当成主人的活动）"


def _is_self_window(row: dict[str, Any]) -> bool:
    """宿主自己的窗口：进程名（不区分大小写）属于 SELF_APP_NAMES。"""
    return str(row.get("app") or "").strip().lower() in SELF_APP_NAMES


def _describe(row: dict[str, Any]) -> str:
    """一行窗口的描述；宿主自己的窗口追加语义注释。"""
    base = "%s · %s" % (row.get("app") or "未知应用", row.get("title") or "无标题")
    return base + (" " + SELF_WINDOW_NOTE if _is_self_window(row) else "")


def _visible_rows(windows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只留没最小化的窗口；前台窗口排最前，其余保持原有 z 序。"""
    rows = [w for w in windows if isinstance(w, dict) and not w.get("minimized")]
    rows.sort(key=lambda w: 0 if w.get("foreground") else 1)
    return rows


def build_presence_snapshot(windows: list[dict[str, Any]] | None) -> str:
    """把窗口清单压成一段中文内部参考；清单为空返回空串（调用方据此不注入）。"""
    if not windows:
        return ""
    rows = _visible_rows(windows)
    if not rows:
        return ""
    head = rows[0]
    front = head.get("foreground")
    lines = [
        "（内部参考，不要原样复述）刚拍到的你屏幕现状（%s）：" % (
            "前台是" if front else "前台不确定，可见窗口如下"),
    ]
    if front:
        lines.append("- 前台：" + _describe(head))
    for row in rows[1:MAX_LISTED] if front else rows[:MAX_LISTED]:
        lines.append("- 可见：" + _describe(row))
    lines.append("这是快照，不是实时画面；说“看到/关了”前请以它为准，拿不准就别断言。")
    return "\n".join(lines)
