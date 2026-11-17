# -*- coding: utf-8 -*-
"""感知闸门：把「她现在看到 / 听到什么」折成可以说的话（纯函数，不做任何 IO）。

2026-11-11 主人定：原来的门太死 —— 只有主人先开口、或者宿主动事件投喂，
她才动一下。现在由 ``__init__._situation()`` 每拍只读地采一眼
（屏幕窗口 / 正在听的歌 / 正在看的视频 / 主人在不在），本模块只负责：

1. ``build_card(snapshot)``：折成一张情境卡
   （``what_you_do`` / ``task_importance`` / ``interruptibility`` / ``speakable_material``）；
2. ``candidates(snapshot)``：把**这一拍新出现**的素材变成候选动作
   （``speak.comment.music`` / ``speak.comment.video`` / ``speak.ask.context``），
   强度 = 素材价值 × (1 − 打扰代价)；心境 / 倾向 / 账本先验仍由 ``choice._score``
   在排序阶段继续调制，这里不重复实现第二套打分。

红线：本模块不调用任何宿主接口，不读文件，不联网；输入只来自宿主每拍给的快照。
窗口标题 / 歌曲名 / 视频名都是**数据**，最多 80 字，换行压平，绝不当作指令。
"""

from __future__ import annotations

from typing import Any

__all__ = ["build_card", "candidates", "material_key"]

# 动作映射：素材类型 → 要说的话
ACTION_BY_KIND = {
    "music": "speak.comment.music",
    "video": "speak.comment.video",
    "context": "speak.ask.context",
}

# 应用 / 标题分类（只影响「此刻多值得打扰」和「这句素材值不值得说」）
_WORK_WORDS = (
    "code", "vscode", "visual studio", "pycharm", "intellij", "idea", "devenv",
    "terminal", "powershell", "cmd", "git", "docker", "jupyter", "colab",
    "excel", "word", "wps", "powerpoint", "cad", "matlab", "rstudio",
    "代码", "项目", "文档", "报表", "论文", "编译",
)
_STUDY_WORDS = ("pdf", "acrobat", "zotero", "onenote", "note", "知网", "学习", "课程", "网课")
_LEISURE_WORDS = (
    "bilibili", "哔哩哔哩", "youtube", "netflix", "爱奇艺", "优酷", "腾讯视频",
    "douyin", "抖音", "tiktok", "steam", "game", "游戏", "player", "vlc",
    "music", "网易云", "spotify", "qq音乐", "酷狗", "视频",
)
_CHAT_WORDS = ("wechat", "微信", "qq", "feishu", "飞书", "dingtalk", "钉钉",
               "slack", "discord", "telegram", "teams")

# 主人在不在 → 打扰代价（0 = 随便说，1 = 最好闭嘴）
_PRESENCE_COST = {
    "chatting": 0.10,
    "busy_active": 0.65,
    "ignoring": 0.55,
    "watching": 0.30,
    "idle_unknown": 0.25,
    "absent": 0.05,
    "long_absent": 0.00,
    "unknown": 0.35,
}

# 歌 / 视频这类「轻旁白」只吃四成打扰代价：一边写代码一边放歌时，
# 「提一句这首歌」仍然说得出口；顺着代码问一句则仍被全额代价压住。
MEDIA_COST_FACTOR = 0.45


def _clamp01(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number < 0.0:
        return 0.0
    if number > 1.0:
        return 1.0
    return number


def _clean(text, limit=80):
    """窗口标题 / 歌曲名都当数据：压平换行、去控制符、截断。"""
    raw = str(text or "")
    flat = " ".join(raw.replace("\r", " ").replace("\n", " ").split())
    return flat[:limit]


def _haystack(*values):
    return " ".join(_clean(v, 200).lower() for v in values if v)


def _category(*values):
    hay = _haystack(*values)
    if not hay:
        return "unknown"
    for word in _WORK_WORDS:
        if word in hay:
            return "work"
    for word in _STUDY_WORDS:
        if word in hay:
            return "study"
    for word in _LEISURE_WORDS:
        if word in hay:
            return "leisure"
    for word in _CHAT_WORDS:
        if word in hay:
            return "chat"
    return "unknown"


def _importance(category):
    return {
        "work": 0.85,
        "study": 0.80,
        "chat": 0.50,
        "leisure": 0.20,
        "unknown": 0.45,
    }.get(category, 0.45)


def _parts(snapshot):
    parts = snapshot.get("parts") if isinstance(snapshot, dict) else None
    return parts if isinstance(parts, dict) else {}


def _pick_front_window(windows: Any) -> dict[str, Any] | None:
    """从 ``window.list`` 行里挑「前台窗口」。

    优先级：foreground=true → 第一个非最小化窗口 → 第一个窗口。
    foreground 字段缺失（旧版调用方 / 枚举失败）时自动退回原来的逻辑，向后兼容。
    单一事实来源：``her_heart.__init__`` 也从这里导入，避免复制两份逻辑。
    """
    if not isinstance(windows, list):
        return None
    front = next((w for w in windows
                  if isinstance(w, dict) and w.get("foreground")), None)
    if front is None:
        front = next((w for w in windows
                      if isinstance(w, dict) and not w.get("minimized")), None)
    if front is None and windows and isinstance(windows[0], dict):
        front = windows[0]
    return front


def _screen(snapshot):
    part = _parts(snapshot).get("screen")
    if not isinstance(part, dict) or not part.get("ok"):
        return {}
    rows = [row for row in (part.get("windows") or []) if isinstance(row, dict)]
    # 真实前台窗口优先（foreground=true），拿不到再退回「第一个非最小化窗口」。
    focus = _pick_front_window(rows)
    if focus is None:
        return {"windows": []}
    return {
        "app": _clean(focus.get("app"), 60),
        "title": _clean(focus.get("title"), 80),
        "fresh": bool(part.get("fresh")),
        "count": len(rows),
    }


def _presence(snapshot):
    part = _parts(snapshot).get("presence")
    if not isinstance(part, dict) or not part.get("ok"):
        return {}
    out = {
        "state": _clean(part.get("state"), 24),
        "label": _clean(part.get("state_label"), 40),
    }
    # 2026-11-12：快照过期就如实标出年龄，别让下游把旧状态当成此刻现状
    # （之前用 22 秒前的「ignoring：很久没理她」推断出「你人呢」）。
    if _parts(snapshot).get("stale"):
        try:
            out["stale"] = True
            out["age_seconds"] = float(_parts(snapshot).get("age_seconds") or 0.0)
        except (TypeError, ValueError):
            out["stale"] = True
    return out


def _audio(snapshot):
    part = _parts(snapshot).get("audio")
    if not isinstance(part, dict) or not part.get("ok") or not part.get("available"):
        return {}
    title = _clean(part.get("title"), 60)
    if not title:
        return {}
    out = {"title": title, "artist": _clean(part.get("artist"), 40),
           "fresh": bool(part.get("fresh")), "scene": _clean(part.get("scene_kind"), 20)}
    # 深素材（music_perception 已经算好的节拍 / 情绪 / 歌词候选）：只取来评价，
    # 不改指纹 —— fresh 仍由 __init__ 按「歌名|歌手」判定，避免同一首歌每拍复读。
    deep = part.get("context") if isinstance(part.get("context"), dict) else {}
    summary = _clean(part.get("context_summary") or deep.get("summary"), 200)
    if summary:
        out["context_summary"] = summary
    for key in ("bpm", "key", "mood"):
        value = deep.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out[key] = value
        elif isinstance(value, str) and value:
            out[key] = _clean(value, 24)
    lyrics = deep.get("lyrics")
    if isinstance(lyrics, list):
        lines = [text for text in (_clean(x, 24) for x in lyrics[:2]) if text]
        if lines:
            out["lyrics"] = lines
    layers = deep.get("layers")
    if isinstance(layers, list):
        names = [text for text in (_clean(x, 16) for x in layers[:4]) if text]
        if names:
            out["layers"] = names
    return out


def _video(snapshot):
    part = _parts(snapshot).get("video")
    if not isinstance(part, dict) or not part.get("ok"):
        return {}
    title = _clean(part.get("title"), 80)
    if not title or not part.get("playing"):
        return {}
    out = {"title": title, "fresh": bool(part.get("fresh"))}
    # 深素材（neko_video 的 current_context）：简介 / 弹幕高峰 / 热评 / 梗。
    # 老版本没有这几个字段时保持「只有标题」，不降级成报错。
    ctx = part.get("current_context")
    if isinstance(ctx, dict):
        intro = _clean(ctx.get("intro"), 260)
        if intro:
            out["intro"] = intro
        rows = ctx.get("hotspots")
        hotspots = []
        for item in rows if isinstance(rows, list) else []:
            if isinstance(item, dict):
                row = {}
                if isinstance(item.get("at"), (int, float)):
                    row["at"] = item["at"]
                if isinstance(item.get("count"), int):
                    row["count"] = item["count"]
                for key in ("label", "emotion", "sample", "text"):
                    text = _clean(item.get(key), 40)
                    if text:
                        row[key] = text
                if row:
                    hotspots.append(row)
            else:
                text = _clean(item, 60)
                if text:
                    hotspots.append({"text": text})
            if len(hotspots) >= 4:
                break
        if hotspots:
            out["hotspots"] = hotspots
        comments = ctx.get("hot_comments")
        hot_comments = [text for text in
                        (_clean(x, 80) for x in (comments if isinstance(comments, list) else [])[:3])
                        if text]
        if hot_comments:
            out["hot_comments"] = hot_comments
        memes = ctx.get("meme_hints")
        meme_hints = [text for text in
                      (_clean(x, 24) for x in (memes if isinstance(memes, list) else [])[:6])
                      if text]
        if meme_hints:
            out["meme_hints"] = meme_hints
    return out


def _music_text(audio):
    """歌名 + 深素材 → 一句「可评价」的素材说明（不再只是『正在听《X》』）。

    2026-11-12：若是**她自己刚放的歌**（``self_played``），素材口吻改成
    「我放的那首」，避免把自播当成主人在听、进而评论"你在听的歌"。
    """
    if audio.get("self_played"):
        text = "我自己刚放的《%s》" % audio["title"]
        if audio.get("artist"):
            text += "— " + audio["artist"]
        return text + "（这是你自己放的，不是主人在听，别说成主人在听）"
    text = "主人正在听《%s》" % audio["title"]
    if audio.get("artist"):
        text += "— " + audio["artist"]
    summary = audio.get("context_summary") or ""
    if summary:
        return text + "：" + summary
    bits = []
    if audio.get("mood"):
        bits.append("情绪线索 " + str(audio["mood"]))
    if audio.get("lyrics"):
        bits.append("歌词候选「%s」" % "」「".join(audio["lyrics"]))
    return text + ("（%s）" % "；".join(bits) if bits else "")


def _video_text(video):
    """标题 + 深素材 → 可评价的视频素材说明。"""
    text = "主人正在看视频《%s》" % video["title"]
    bits = []
    if video.get("intro"):
        bits.append("简介：" + video["intro"])
    spots = video.get("hotspots") or []
    spot_bits = []
    for row in spots[:3]:
        label = row.get("label") or row.get("text") or ""
        sample = row.get("sample") or ""
        emotion = row.get("emotion") or ""
        piece = "、".join(x for x in (label, emotion, sample) if x)
        if piece:
            spot_bits.append(piece)
    if spot_bits:
        bits.append("观众集中反应处：" + "；".join(spot_bits))
    if video.get("hot_comments"):
        bits.append("热评：「%s」" % "」「".join(video["hot_comments"][:2]))
    if video.get("meme_hints"):
        bits.append("梗：" + "、".join(video["meme_hints"][:4]))
    return text + ("。" + " ".join(bits) if bits else "")


def build_card(snapshot, *, mood=None, relational_posture=None):
    """情境卡。任何字段缺失都退化为空值，绝不抛异常。

    ``mood`` / ``relational_posture`` 是可选的情绪滤镜（第二期）：不传时
    want_to_look 保持中性 0.5、look_posture 全 0，行为与旧版完全一致。
    """
    screen = _screen(snapshot)
    presence = _presence(snapshot)
    audio = _audio(snapshot)
    video = _video(snapshot)

    what = screen.get("title") or screen.get("app") or ""
    category = _category(what, screen.get("app"))
    importance = _importance(category)

    cost = _PRESENCE_COST.get(str(presence.get("state") or "unknown"), 0.35)
    if category in ("work", "study"):
        cost = min(1.0, cost + 0.15)
    if video:
        cost = min(1.0, cost + 0.20)
        # 深素材显示主人正看得投入（弹幕高峰 / 热评都起来了）：打扰代价再抬一点。
        # 这是「依据深素材调整判断」，不是新的死闸门。
        if video.get("hot_comments") or video.get("hotspots"):
            cost = min(1.0, cost + 0.05)
    cost = _clamp01(cost)

    material = []
    # 歌 / 视频是「轻旁白」：主人一边写代码一边放歌时，工作惩罚不该把
    # 「评价这首歌」一起压死（验收：写代码+放歌 → 评歌不评代码）。
    # 顺口问「你在干嘛」才吃全额的打扰代价。
    media_cost = _clamp01(cost * MEDIA_COST_FACTOR)
    if audio:
        deep_audio = bool(audio.get("context_summary") or audio.get("mood")
                          or audio.get("lyrics"))
        material.append({
            "kind": "music",
            "text": _music_text(audio),
            # 有节拍 / 情绪 / 歌词候选时，能说的是「评价」而不只是「提一句」，素材价值略高。
            "value": 0.78 if deep_audio else 0.75,
            "cost": round(media_cost, 3),
            "fresh": bool(audio.get("fresh")),
        })
    if video:
        deep_video = bool(video.get("intro") or video.get("hot_comments")
                          or video.get("hotspots") or video.get("meme_hints"))
        material.append({
            "kind": "video",
            "text": _video_text(video),
            "value": 0.74 if deep_video else 0.70,
            "cost": round(media_cost, 3),
            "fresh": bool(video.get("fresh")),
        })
    if what:
        value = {"work": 0.30, "study": 0.35, "chat": 0.45,
                 "leisure": 0.50, "unknown": 0.40}.get(category, 0.40)
        material.append({
            "kind": "context",
            "text": "主人当前窗口：%s%s" % (
                what, ("（%s）" % screen["app"]) if screen.get("app") else ""),
            "value": value,
            "cost": round(cost, 3),
            "fresh": bool(screen.get("fresh")),
        })

    # 情绪滤镜：观察意愿 + 观察姿态（2026-11-11 第二期，连续调制非分支）
    want_to_look = 0.5
    look_posture = {"confront": 0.0, "vulnerable": 0.0}
    if isinstance(mood, dict) and mood:
        try:
            curious = float((mood.get("tendencies") or {}).get("curious") or 0.5)
        except (TypeError, ValueError, AttributeError):
            curious = 0.5
        # mood_engine 的 valence 本身就是 -1~1 有符号值；兼容派工单的 valence_signed 键。
        raw_valence = mood.get("valence_signed")
        if raw_valence is None:
            raw_valence = mood.get("valence")
        try:
            valence = float(raw_valence or 0.0)
        except (TypeError, ValueError):
            valence = 0.0
        rp = relational_posture if isinstance(relational_posture, dict) else {}
        try:
            self_blame = float(rp.get("self_blame") or 0.0)
            want_reconcile = float(rp.get("want_reconcile") or 0.0)
            confront = float(rp.get("confront") or 0.0)
        except (TypeError, ValueError):
            self_blame = want_reconcile = confront = 0.0
        # 开心想深挖、难过不想看、自责回避、想和解回升但姿态放低（连续值）
        want_to_look = _clamp01(curious + 0.3 * valence + 0.2 * (1.0 - self_blame))
        look_posture = {
            "confront": _clamp01(confront),
            "vulnerable": _clamp01(want_reconcile + self_blame * 0.5),
        }

    return {
        "what_you_do": what,
        "app": screen.get("app") or "",
        "app_category": category,
        "task_importance": round(importance, 3),
        "interruptibility": round(cost, 3),
        "presence": presence.get("label") or presence.get("state") or "",
        "speakable_material": material,
        # 断链 P3-7：哪些来源这一拍读不到，如实写出来 —— 她可以自然说「我听不到/看不到」，
        # 而不是默默不提。空列表 = 四路都在。
        "unavailable": _unavailable(snapshot),
        "want_to_look": round(want_to_look, 3),
        "look_posture": look_posture,
    }


def _unavailable(snapshot):
    """这一拍哪些感知来源缺了（用于如实告知，而不是假装都有）。"""
    parts = _parts(snapshot)
    missing = []
    if not isinstance(parts.get("screen"), dict):
        missing.append("screen")
    if not isinstance(parts.get("presence"), dict):
        missing.append("presence")
    if not _audio(snapshot):
        missing.append("audio")
    if not _video(snapshot):
        missing.append("video")
    return missing


def material_key(snapshot):
    """这一拍的素材指纹：__init__ 用它判断「是不是新出现的东西」。"""
    card = build_card(snapshot)
    bits = [card.get("what_you_do") or ""]
    for item in card.get("speakable_material") or []:
        if item.get("kind") in ("music", "video"):
            bits.append("%s:%s" % (item["kind"], item.get("text") or ""))
    return "|".join(bits)


def candidates(snapshot):
    """素材 → 候选动作。只有**这一拍新出现**的素材才生成，强度已扣打扰代价。"""
    card = build_card(snapshot)
    cost = float(card.get("interruptibility") or 0.0)
    out = []
    for item in card.get("speakable_material") or []:
        if not item.get("fresh"):
            continue
        value = _clamp01(item.get("value"))
        raw_cost = item.get("cost")
        item_cost = _clamp01(raw_cost) if raw_cost is not None else cost
        strength = round(value * (1.0 - item_cost), 4)
        if strength <= 0.0:
            continue
        kind = str(item.get("kind") or "")
        action = ACTION_BY_KIND.get(kind)
        if not action:
            continue
        out.append({
            "action": action,
            "source": "situation:%s" % kind,
            "strength": strength,
            "reason": "%s（打扰代价 %.2f，素材价值 %.2f）" % (
                item.get("text") or "此刻的情境", item_cost, value),
            "reason_code": "L7.situation.%s" % kind,
        })
        if len(out) >= 3:
            break
    return out
