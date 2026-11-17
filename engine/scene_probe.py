# -*- coding: utf-8 -*-
"""屏幕情境判定 —— 「主人在干什么」→ 追问该走哪条分支。

2026-11-13：把 fail-safe 兜底变成真判定。**不调任何辅助模型**，只用宿主已有的
只读窗口清单（app / title / foreground / minimized）做确定性规则判定：
  标题命中「工作/文档/代码」词 → 重要工作
  标题命中「视频站点/播放器」词 → 再按主题词分工作视频 / 娱乐视频
  前台是手机投屏/模拟器 → 看手机
  窗口长时间没变化 → 屏幕不动
  其他（含空清单）→ 未知（调用方按重要工作处理，不打扰）

纯函数、无 I/O、无网络；判定不出来一律返回 unknown（fail-safe 不打扰）。
"""
from __future__ import annotations

from typing import Any

SCENE_IMPORTANT_WORK = "important_work"
SCENE_AMUSEMENT = "amusement"
SCENE_WORK_VIDEO = "work_video"
SCENE_ON_PHONE = "on_phone"
SCENE_IDLE = "idle"
SCENE_UNKNOWN = "unknown"

# 工作类标题词（文档 / 代码 / 办公）。
WORK_TITLE_WORDS = (
    "visual studio", "vscode", "pycharm", "intellij", "idea", "webstorm",
    "terminal", "powershell", "cmd", "命令提示符", "pycharm", "jupyter",
    "word", "excel", "powerpoint", "wps", "文档", "表格", "演示",
    "github", "gitlab", "jira", "confluence", "notion", "飞书", "钉钉",
    "vs code", "sublime", "notepad", "记事本", "代码", "编辑器", "调试",
    "python", "javascript", "typescript", "java", "sql", "sqlite",
)
WORK_APP_WORDS = (
    "code", "pycharm", "idea", "webstorm", "devenv", "terminal", "cmd",
    "powershell", "windowsterminal", "winword", "excel", "powerpnt", "wps",
)

# 视频/播放类标题词。
VIDEO_WORDS = (
    "bilibili", "哔哩哔哩", "youtube", "netflix", "爱奇艺", "优酷",
    "腾讯视频", "抖音", "tiktok", "播放器", "video", "player", "_哔哩哔哩",
    "potplayer", "vlc", "mpv",
)

# 工作主题词（用于区分「工作相关视频」和「娱乐视频」）。
WORK_TOPIC_WORDS = (
    "教程", "tutorial", "教学", "课程", "lesson", "文档", "api", "编程",
    "代码", "开发", "engineer", "技术", "架构", "源码", "调试", "bug",
    "python", "javascript", "rust", "docker", "kubernetes", "sql",
    "论文", "lecture", "讲座", "报告", "复盘", "会议", "review",
)

# 娱乐倾向词（明确娱乐时判 amusement）。
AMUSEMENT_WORDS = (
    "鬼畜", "搞笑", "游戏", "game", "直播", "娱乐", "music", "音乐",
    "翻唱", "vocaloid", "舞蹈", "dance", "meme", "梗", "整活", "吃播",
    "vlog", "综艺", "动漫", "番剧", "anime", "电影", "movie",
)

# 手机投屏 / 模拟器。
PHONE_WORDS = ("手机投屏", "scrcpy", "手机镜像", "手机助手", "模拟器", "emulator",
               "bluestacks", "ldplayer", "mumu", "nox")


def _hay(row: dict) -> str:
    return ("%s %s" % (str(row.get("app") or ""), str(row.get("title") or ""))).lower()


def _has(hay: str, words) -> bool:
    return any(w in hay for w in words)


def detect_scene(
    windows: list[dict[str, Any]] | None,
    *,
    screen_static: bool = False,
) -> tuple[str, str]:
    """窗口清单 → ``(场景, 判定依据)``。

    ``screen_static`` 由调用方提供（窗口清单在最近若干拍内没变化）。判定不出来
    返回 ``(unknown, reason)``，调用方按「重要工作」处理 —— 不打扰、绝不误伤。
    """
    rows = [w for w in (windows or []) if isinstance(w, dict)]
    visible = [w for w in rows if not w.get("minimized")]
    if not visible:
        return SCENE_UNKNOWN, "no_visible_window"

    front = next((w for w in visible if w.get("foreground")), None)
    focus = [front] if front is not None else visible[:1]

    # 1. 手机 / 模拟器（前台优先）
    for row in focus:
        hay = _hay(row)
        if _has(hay, PHONE_WORDS):
            return SCENE_ON_PHONE, "phone:%s" % str(row.get("app") or "")[:24]

    # 2. 视频类窗口优先判定：**必须是具体的视频页**才算"在看视频"。
    #    2026-11-13 用户口径：只有确认在看视频才进视频模式；首页/列表/频道页不算。
    #    （仍排在「工作类标题词」之前：视频标题里也可能含 python/git 这类词。）
    try:
        from . import page_activity as _pa
    except ImportError:
        _pa = None
    for row in visible:
        hay = _hay(row)
        title = str(row.get("title") or "")
        # 判定"是不是视频窗口"：命中视频站词，或标题本身就是具体视频（BV 号/时长）
        looks_video = _has(hay, VIDEO_WORDS) or (_pa is not None and _pa.is_video_page(title))
        if looks_video:
            # 首页 / 列表页 / 频道页 → 不是在看具体视频，跳过（交给通用页面判定）
            if _pa is not None and _pa.is_listing_page(title):
                continue
            if _has(hay, WORK_TOPIC_WORDS):
                return SCENE_WORK_VIDEO, "work_video:%s" % title[:32]
            if _has(hay, AMUSEMENT_WORDS):
                return SCENE_AMUSEMENT, "amusement:%s" % title[:32]
            # 视频窗口但看不出主题：按娱乐处理（更符合「在看不相关的东西」的直觉）。
            return SCENE_AMUSEMENT, "video_unknown_topic:%s" % title[:32]

    # 3. 前台在干活（编辑器 / 终端 / 文档）→ 重要工作，不打扰
    for row in focus:
        hay = _hay(row)
        if _has(hay, WORK_APP_WORDS) or _has(hay, WORK_TITLE_WORDS):
            return SCENE_IMPORTANT_WORK, "work:%s" % str(row.get("app") or "")[:24]

    # 4. 屏幕长时间没变化 → 人可能不在
    if screen_static:
        return SCENE_IDLE, "static_screen"

    # 5. 看不出来 → 未知（fail-safe 不打扰）
    return SCENE_UNKNOWN, "no_rule_matched"
