# -*- coding: utf-8 -*-
"""表达出口 —— 一律走宿主原生管线，不自己造台词。

三条硬规则（对应「不是主人物说的话」这个投诉）：

1. **不发可见的插件气泡**。可见气泡（``visibility=["chat"]``）会被聊天窗当成
   「her_heart 说的一句话」单独显示，和主人物并列 —— 这就是用户看到的
   「另外一个说出来的话」。所以这里所有发言都用 ``visibility=[]``（私密参考），
   由宿主的**主人物模型**看到意图后，用她自己的语气开口。
2. **不发硬编码台词**。引擎给的 ``message`` 只是内部摘要，不是台词；真正说出口的
   句子由主人物模型生成。宿主自带插件 ``quiet_autonomy_bridge`` 用的就是这个手法：
   私密 + ``ai_behavior="respond"`` + 一段「这是内部参考，用自己的话说」的说明。
3. **没有原生执行器的动作不出声**。``music.play`` 有宿主原生播放消息
   （``message_type="music_play_url"``，见宿主插件 custom_music_list）；其余
   （练歌 / 整理记忆 / 理心情 / 排计划）宿主没有可执行接口，插件沉默，不空谈。

回执只能证明「宿主已接收」，不能证明模型确实开口 —— 这点如实写进 README。
为了账实一致，投递回执里会带 ``note``：**真正推给宿主模型看的参考文本**。
日志里的 ``actions[].message`` 只是引擎草稿，她实际说出口的句子由主人物模型生成，
插件永远拿不到，不能把草稿当成她说的话。
"""

from __future__ import annotations

import inspect

__all__ = ["MAX_VOICE_PER_TICK", "SOURCE", "build_pushes", "deliver", "intent_note"]

SOURCE = "her_heart.choose"
# 每个 tick 最多让主人物开口一次，多余的本 tick 直接丢弃（不排队、不复读）。
MAX_VOICE_PER_TICK = 1

# 允许转成「人格发言」的动作：打招呼 + 感知闸门打开后的三类主动提及。
SPEAK_ACTIONS = frozenset((
    "speak.greet",
    "speak.derive",
    "speak.comment.music",
    "speak.comment.video",
    "speak.ask.context",
    "speak.reminder",
    # 心层行为谱（H07）：她从某段情绪里长出的一句话，不是固定台词。
    "speak.heart",
))
# 有宿主原生执行器的动作：music.play → music_play_url。
EXECUTABLE_ACTIONS = frozenset(("music.play",))

ACTION_DESCRIPTIONS = {
    "speak.greet": "打个招呼",
    "speak.derive": "顺着主人刚才的话接一句",
    "speak.comment.music": "评价一下主人正在听的歌（说感受、吐槽、讲讲节奏或歌词带来的感觉都可以）",
    "speak.comment.video": "评价一下主人正在看的视频（结合内容、观众反应、热评和梗聊聊，可以说感受、吐槽、讲讲缘由）",
    "speak.ask.context": "顺着主人正在做的事问一句",
    "speak.reminder": "提醒主人之前交代的事到点了",
    "speak.heart": "说一句心里的话",
    "mood.heart": "把心里那点动静收一收",
    "music.play": "放一首歌",
    "music.practice": "练一会儿歌",
    "memory.organize": "整理一下记忆",
    "mood.reflect": "静一静、理一理心情",
    "goal.plan": "排一下接下来的计划",
}

# 评价类动作：素材里有节奏 / 情绪 / 歌词 / 简介 / 弹幕 / 热评 / 梗，可以多说两句，
# 但绝不能把没给的细节编出来。只对这两类追加提示，其余动作的参考文本逐字不变。
EVALUATION_ACTIONS = frozenset(("speak.comment.music", "speak.comment.video"))


def _describe(action: str) -> str:
    return ACTION_DESCRIPTIONS.get(action) or str(action)


def _mood_note(mood) -> str:
    """心境 → 内部参考的一行；空 / 无可用字段返回 ""（调用方据此保持旧输出逐字不变）。"""
    if not isinstance(mood, dict) or not mood:
        return ""
    parts = []
    attitude = str(mood.get("attitude_to_owner") or "").strip()
    tone = str(mood.get("tone_hint") or "").strip()
    phrase = str(mood.get("mixed_phrase") or "").strip()
    if attitude:
        parts.append("对你的态度：%s" % attitude[:80])
    if phrase and phrase not in tone:
        # tone_hint 已经带着短语时不重复，免得同一句在一行里出现两遍。
        parts.append("同时有的复合情绪：%s" % phrase[:80])
    if tone:
        parts.append("语气参考：%s" % tone[:120])
    if not parts:
        return ""
    return "【心境参考】" + "；".join(parts) + "。只用它调整语气，别逐字念，也别解释。\n"


def _shape_note(heart) -> str:
    """话语形态（H09）→ 内部参考的最后一行；无 ``heart.shape`` 时返回 ""。

    只给「长短 / 停顿 / 语气形状」，不是台词；有它时旧输出只多这一行，
    没有时（包括 quiet / 旧动作）与旧版逐字一致。
    """
    if not isinstance(heart, dict):
        return ""
    shape = heart.get("shape")
    if not isinstance(shape, dict):
        return ""
    instruction = str(shape.get("instruction") or "").strip()
    if not instruction:
        return ""
    return "【此刻的样子】%s\n" % instruction


# H13：陪伴工具的中文短名（与 engine.heart.companion.TOOL_LABELS 同口径；
# 这里自带一份，避免 outlet 被当成独立模块导入时（测试 / demo）依赖心层包）。
_COMPANION_TOOL_LABELS = {
    "storm_surge": "放一场暴雨，把火气冲出来",
    "ebb_tide": "退潮，先安静一会儿",
    "shallow_reef": "浅礁，只说一小句",
    "seek_harbor": "避风港，想被安慰",
    "ripple": "涟漪，慢慢缓过来",
    "rising_tide": "涨潮，心里回暖",
    "warm_current": "暖流，靠着你暖一下",
    "spring_tide": "春潮，想跟你分享开心",
}


def _companion_note(heart) -> str:
    """陪伴建议（H13）→ 内部参考的一行；无 ``heart.companion_hint`` 时返回 ""。

    只是工具建议（用不用由主人物模型决定），绝不直接改情绪，也不是台词。
    """
    if not isinstance(heart, dict):
        return ""
    hint = str(heart.get("companion_hint") or "").strip()
    if not hint:
        return ""
    label = _COMPANION_TOOL_LABELS.get(hint, hint)
    return ("【可选的心情工具】%s（%s）。只是建议：用不用由你决定，"
            "不要替她直接改情绪。\n" % (hint, label))


def _cause_note(cause) -> str:
    """因果来由 → 内部参考的一行；空值返回 ""（旧输出逐字不变）。"""
    text = str(cause or "").strip()
    if not text:
        return ""
    return "【来由】想起：%s\n" % text[:120]


def _interaction_head(facts) -> str:
    """内部参考的第一段：把「主人有没有在说话」条件化成事实，而不是写死。

    2026-11-12 修事实错位：旧版固定写「主人并没有开口」，但主人可能刚说完话、
    她自己也刚回过，于是她在同一对话里说出「你人呢，怎么不吭声了」。
    ``facts``（``last_human_text`` / ``gap_seconds`` / ``last_msg_type``）为空时
    退回旧表述，保证旧输出逐字不变。
    """
    f = facts if isinstance(facts, dict) else {}
    last_human = str(f.get("last_human_text") or "").strip()
    last_type = str(f.get("last_msg_type") or "").strip()
    try:
        gap = float(f.get("gap_seconds") or 0.0)
    except (TypeError, ValueError):
        gap = 0.0
    # 主人刚说过话，或她刚回过：这是同一段对话的延续，绝不能说「你没开口」。
    if last_human or last_type == "ai":
        lines = ["【插件内部参考：不是主人说的话，也不是台词，不要照读；"
                 "这是你在这段对话里想主动说一句】\n"]
        if last_human:
            lines.append("主人最近说过：「%s」。\n" % last_human[:80])
        if last_type == "ai":
            lines.append("你刚刚已经回过一次话，这次是你接着想说的。\n")
        lines.append("不要问「你人呢 / 怎么不吭声」，主人就在这儿。\n")
        return "".join(lines)
    if gap and gap < 3600:
        lines = ["【插件内部参考：不是主人说的话，也不是台词，不要照读；"
                 "这是一条后台状态提示，主人并没在说话】\n"]
        lines.append("主人上一次开口是 %d 分钟前。\n" % int(gap // 60))
        return "".join(lines)
    return (
        "【插件内部参考：不是主人说的话，也不是台词，不要照读；"
        "这是一条后台状态提示，主人并没有开口】\n"
    )


def intent_note(action: str, reason: str, *, asking: bool, redline: bool = False,
                mood=None, cause: str = "", follow_up: bool = False,
                facts=None, heart=None) -> str:
    """给主人物模型看的内部参考（不是台词、不是用户消息）。

    ``mood`` 是本轮心境（可缺省）；非空时在正文与结尾之间追加一行【心境参考】，
    空 / None 时输出与旧版逐字一致。``cause`` 是因果反思的来由文本（可缺省），
    非空时追加一行【来由】，空值时同样保持旧输出逐字一致。
    ``follow_up`` 表示这是「主人答非所问」后唯一一次温和追问：只准轻轻问，
    不准复读、不准催。
    ``heart`` 是动作携带的心层来源（H07）。有 ``heart.behavior.describe`` 时，
    用它替换「她此刻想做的事」那一行 —— 行为描述比动作名更贴身（「想为你做点
    小事」而不是「说一句心里的话」）；没有时输出与旧版逐字一致。
    有 ``heart.shape``（H09）时，在结尾前再追加一行【此刻的样子】，只约束这句话的
    长短 / 停顿 / 语气，不提供台词。
    """
    head = _interaction_head(facts)
    behavior = heart.get("behavior") if isinstance(heart, dict) else None
    behavior_text = ""
    if isinstance(behavior, dict):
        behavior_text = str(behavior.get("describe") or "").strip()
    if asking and follow_up:
        body = (
            "她刚才已经问过一次，主人答得不太相关。这次只轻轻问一句：不着急，"
            "等你想好再告诉我也可以；不要重复上一句问话，也不要催。\n"
            "（最多问这一次；主人没有接话就安静下来。）\n"
        )
    elif asking:
        body = (
            "她此刻拿不定主意，想先问主人一句：%s。\n"
            "如果要问，就用你自己一贯的语气问一句，简短自然；"
            "如果觉得此刻不适合打扰，就当作没看见，什么也别说。\n"
            % _describe(action)
        )
    else:
        body = (
            "她此刻想做的事：%s。\n"
            "如果此刻合适，就用你自己一贯的语气对主人开口，一句话就够；"
            "如果主人正忙或者不想说话，就保持安静。\n"
            % (behavior_text or _describe(action))
        )
        if action in EVALUATION_ACTIONS:
            # 「提一句」升级成「评价」：素材里已经有可评价的料（节奏 / 情绪 / 歌词候选、
            # 简介 / 弹幕高峰 / 热评 / 梗），允许说感受、吐槽、讲缘由；但绝不许编。
            body += (
                "（旁边给的节奏、情绪、歌词候选、简介、弹幕、热评、梗都是参考素材："
                "可以说你自己的感受、吐槽或讲清缘由，必要时先上网查一下再说；"
                "素材里没写到的细节不许编，拿不准就只说确定的那部分。）\n"
            )
    if reason:
        body += "（背景：%s）\n" % str(reason)[:120]
    if str(action or "").startswith("music."):
        # 账实一致：插件没有播放历史，也没记过「上次放的是哪首」；模型手里没有
        # 播放记录时不许替主人回忆（实测反例：21:03–03:52 一次都没放，主人物却说
        # 「上次那首听完了，你还想点哪首」）。真要问，就从「想听什么」从头问。
        body += (
            "（插件没有播放记录：不要声称「刚才那首放完了 / 上次那首听完了」，"
            "也不要替主人回忆「你还想点哪首」；不确定就从头问。）\n"
        )
    if redline:
        body += (
            "注意：这属于花钱 / 删除 / 对外发送一类，只能问，绝不能自己动手；"
            "问的时候要说清想做什么。\n"
        )
    body += _cause_note(cause)
    body += _mood_note(mood)
    body += _shape_note(heart)
    body += _companion_note(heart)
    tail = "不要提到插件、系统、后台提示，也不要解释这段话。"
    return head + body + tail


def build_pushes(actions, target_lanlan: str = "", source: str = SOURCE, mood=None,
                 facts=None, silent=False):
    """动作 → 宿主原生投递计划。没有执行器的动作不产生任何计划。

    ``mood`` 为本轮心境（可缺省），只透传给 ``intent_note`` 作语气参考；
    ``cause``（动作自带的因果来由）同理只透传；缺省时投递计划与旧版完全一致。
    ``facts``（最近交互事实：last_human_text / gap_seconds / last_msg_type）
    用于把参考文本里的「主人并没有开口」条件化，缺省时退回旧表述。
    ``silent``（2026-11-13）＝「不理你」：压掉所有说话类动作，只留已经承诺的提醒
    （``speak.reminder`` 照发，承诺要兑现）。
    """
    plans = []
    voices = 0
    # ask 优先占本 tick 唯一声位：问句是等主人回应的动作，说话类 do 可以等下一拍。
    # 这样引擎记下的 pending 一定对应一条真出了声的询问，退避才不会被「没出声」拖回。
    raw_actions = list(actions or [])
    ordered = [a for a in raw_actions
               if isinstance(a, dict) and str(a.get("type") or "") == "ask"]
    ordered += [a for a in raw_actions
                if not (isinstance(a, dict) and str(a.get("type") or "") == "ask")]
    for action in ordered:
        if not isinstance(action, dict):
            continue
        kind = str(action.get("type") or "")
        name = str(action.get("action") or "")
        cause = str(action.get("cause") or "")
        if not name or kind not in ("do", "ask"):
            continue  # log 不外显

        if kind == "ask":
            if voices >= MAX_VOICE_PER_TICK:
                continue
            voices += 1
            text = intent_note(
                name,
                str(action.get("reason") or ""),
                asking=True,
                redline=bool(action.get("redline")),
                mood=mood,
                cause=cause,
                follow_up=bool(action.get("follow_up")),
                facts=facts,
                heart=action.get("heart"),
            )
            kwargs = {
                "source": source,
                "visibility": [],
                "ai_behavior": "respond",
                "parts": [{"type": "text", "text": text}],
                "priority": 2,
            }
            if _target_ok(target_lanlan):
                kwargs["target_lanlan"] = target_lanlan
            # note：真正推给宿主模型的参考文本。落进回执后，日志能分清
            # 「引擎草稿（actions[].message）」和「真正让模型看到的话（note）」。
            # heart：动作的心层来源（H10 起宿主据此核对多拍是不是同一形态的前一拍）。
            plans.append({"kind": "ask_voice", "action": name, "note": text,
                          "heart": action.get("heart"),
                          "kwargs": kwargs})
            continue

        # do：只有「能执行」或「能开口」的才动
        if name in EXECUTABLE_ACTIONS:
            plans.append(
                {
                    "kind": "music_play",
                    "action": name,
                    "query": str(action.get("query") or ""),
                }
            )
            continue
        if name in SPEAK_ACTIONS:
            # 「不理你」（2026-11-13）：除了已经承诺的提醒，她什么都不说。
            if silent and name != "speak.reminder":
                continue
            if voices >= MAX_VOICE_PER_TICK:
                continue
            voices += 1
            text = intent_note(name, str(action.get("reason") or ""), asking=False,
                               mood=mood, cause=cause, facts=facts,
                               heart=action.get("heart"))
            kwargs = {
                "source": source,
                "visibility": [],
                "ai_behavior": "respond",
                "parts": [{"type": "text", "text": text}],
                "priority": 2,
            }
            if _target_ok(target_lanlan):
                kwargs["target_lanlan"] = target_lanlan
            plans.append({"kind": "do_voice", "action": name, "note": text,
                          "heart": action.get("heart"),
                          "kwargs": kwargs})
            continue
        # 宿主没有原生执行器：沉默，不空谈（练歌 / 整理 / 理心情 / 计划）。
    return plans


def _target_ok(name) -> bool:
    return isinstance(name, str) and 0 < len(name) <= 80 and not any(ord(c) < 32 for c in name)


def _receipt_state(receipt):
    if isinstance(receipt, dict):
        if isinstance(receipt.get("submitted"), bool):
            return receipt["submitted"]
        if isinstance(receipt.get("ok"), bool):
            return receipt["ok"]
        return False
    if isinstance(receipt, bool):
        return receipt
    value = getattr(receipt, "submitted", None)
    return value if isinstance(value, bool) else False


def deliver(push, plans, executor=None):
    """逐个投递并返回回执。``executor(plan)`` 负责原生执行器类动作。"""
    receipts = []
    for plan in list(plans or []):
        kind = str(plan.get("kind") or "")
        entry = {"kind": kind, "action": str(plan.get("action") or ""), "ok": False, "receipt": None}
        note = str(plan.get("note") or "")
        if note:
            # 只记录「推给模型看的参考文本」；她实际说出口的话由主人物模型生成，
            # 插件拿不到，日志不再把草稿当成她说的话（账实一致）。
            entry["note"] = note
        try:
            if kind == "music_play":
                if executor is None:
                    entry["receipt"] = {"submitted": False, "error": "no executor"}
                else:
                    receipt = executor(plan)
                    entry["receipt"] = receipt
                    entry["ok"] = bool(isinstance(receipt, dict) and receipt.get("ok"))
            else:
                result = push(**plan.get("kwargs") or {})
                if inspect.isawaitable(result):  # 理论上 _push 已 await，兜底标记未确认
                    entry["receipt"] = {"submitted": False, "error": "awaitable receipt"}
                else:
                    entry["receipt"] = result
                    entry["ok"] = _receipt_state(result)
        except Exception as exc:  # 任何一路失败都不能打断 tick
            entry["receipt"] = {"error": "%s: %s" % (type(exc).__name__, exc)}
        receipts.append(entry)
    return receipts
