# -*- coding: utf-8 -*-
"""主动接话「第二句自然衍生」的纯逻辑层（无 I/O / 无宿主依赖）。

方案见 ``.tmp_final_acceptance/DERIVATION_PLAN.md``。这里只做三件事：

  ① 粗筛 ``coarse_gate``：问句 / 过短 / 道别 / 主人状态 / 挂起问句 → 不接，
     连模型都不调（分类状态机，不是冷却计时）。
  ② 提示词 ``build_prompt`` + 解析 ``parse_decision``：判断与生成合一，
     模型只给「接什么方向」，不给完整台词（最终话由主模型用她自己的语气说）。
  ③ ``derive_candidate``：把上面串起来，注入一个同步的 ``model_fn``，
     方便用 stub 单测；模型异常 / 空回复 / 非 JSON → 返回 None（宁可闭嘴，
     绝不退回「打个招呼」这种生硬模板）。

真正的 agent 路由调用在 ``__init__.py`` 的 ``_derive_completion``（需要宿主）。
"""

from __future__ import annotations

import json
import re

try:  # 包内导入（插件运行时 / 单测都支持两种方式）
    from .choice import FAREWELL_MARKERS, OWNER_STATE_MARKERS
except ImportError:  # 兜底：以顶层模块导入时
    from choice import FAREWELL_MARKERS, OWNER_STATE_MARKERS

__all__ = [
    "DERIVE_ACTION",
    "DERIVE_SOURCE",
    "DERIVE_STRENGTH",
    "FACT_LOOKUP_WORDS",
    "build_prompt",
    "coarse_gate",
    "derive_candidate",
    "latest_user_text",
    "needs_fact_lookup",
    "parse_decision",
]

DERIVE_ACTION = "speak.derive"
DERIVE_SOURCE = "derive:model"
DERIVE_STRENGTH = 0.60
# 中文「过短」阈值：去掉标点后不足 4 个字，基本没有可接的话茬（嗯 / 哦 / 好）。
MIN_CHARS = 4
# 纯语气词短句：即使 4 个字也算「没有话茬」。
SHORT_REPLIES = frozenset((
    "嗯", "嗯嗯", "哦", "哦哦", "好", "好的", "好呀", "好滴", "行", "可以",
    "知道了", "知道啦", "收到", "没事", "算了", "没事了", "ok", "okay",
))
# 情感互动 / 亲密 / 撒娇：主模型本来就接得住，derive 不抢话。
AFFECTION_MARKERS = (
    "宝宝", "老婆", "老公", "宝贝", "亲亲", "亲", "mua", "么么",
    "爱你", "喜欢你", "想你", "想你了", "抱", "蹭", "撒娇",
)
PRAISE_MARKERS = (
    "宝宝好", "你真好", "真乖", "乖", "厉害", "好棒", "真棒", "爱你",
    "好喜欢", "真喜欢你",
)
# 问句标记：句末语气词 + 问号。只在句末认「吗 / 呢」，避免把「呢」当语气词误判。
_QUESTION_RE = re.compile(r"[?？]|(吗|呢)[。.!！~～…、\s]*$")
_PUNCT_RE = re.compile(r"[\s，,。.！!？?～~…、；;：:\"'“”‘’()（）\[\]【】]")
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
MAX_HINT_CHARS = 60
# 关系姿态五连续值（第二期）：自责 / 想和解 / 回避 / 质问 / 黏人，各自 0~1 可叠加。
POSTURE_KEYS = ("self_blame", "want_reconcile", "avoid", "confront", "cling")
# 证据对照类别（第四期）：对得上 / 对不上 / 无实质。第三期只把建议值合进
# relational_posture.suspicion，类别没保留；这里只补一个「携带字段」，
# 不改提示词语义 —— 模型没显式给类别时，按第三期提示词已约定的方向语义
# （对不上→偏高、对得上→偏低）从建议值还原；suspicion 缺省 = 无实质 → 不写。
EVIDENCE_MATCH_SPLIT = 0.5
_EVIDENCE_MATCH_ALIASES = {
    "match": "match", "对得上": "match", "一致": "match", "没说谎": "match",
    "mismatch": "mismatch", "对不上": "mismatch", "矛盾": "mismatch", "说谎": "mismatch",
    "none": "none", "无实质": "none", "无实质证据": "none", "保持": "none",
}


def _evidence_match(raw) -> str | None:
    text = str(raw or "").strip().lower()
    return _EVIDENCE_MATCH_ALIASES.get(text)


# 主人这句话像是在要「她自己去查事实」的语义关键词（粗筛，不调模型）。
# 命中后宿主层会先查权限内只读工具，把结果拼进提示词再交给模型综合。
FACT_LOOKUP_WORDS = (
    "谁处理的", "哪几条", "处理了什么", "发生了什么", "帮我看看", "看看我",
    "我最近", "我在干嘛", "我干了什么", "查一下", "查查", "看看进程",
    "看看窗口", "浏览了什么", "最近干嘛", "干了啥", "在忙什么",
)


def needs_fact_lookup(text) -> bool:
    """这句话是否需要先查权限内工具（纯关键词判断，不调模型、不产生副作用）。"""
    body = str(text or "").strip()
    return any(word in body for word in FACT_LOOKUP_WORDS)


def _clean(text) -> str:
    return str(text or "").strip()


def latest_user_text(events) -> tuple[str, str]:
    """这一拍最新的主人真实发言 → ``(text, event_type)``；没有就 ``("", "")``。

    只认 ``origin == "user_text"``：``/choose`` 注入的合成事件在宿主侧一律被改成
    ``origin="override"``，这里天然不会把它们当成主人说话（G5 反绕过）。
    """
    best = None
    for event in events or []:
        if not isinstance(event, dict):
            continue
        if str(event.get("origin") or "") != "user_text":
            continue
        text = _clean(event.get("text"))
        if not text:
            continue
        stamp = float(event.get("ts") or 0.0)
        if best is None or stamp >= best[0]:
            best = (stamp, text, str(event.get("type") or "").strip().lower())
    if best is None:
        return "", ""
    return best[1], best[2]


def coarse_gate(text, event_type="", *, pending_asks=False) -> tuple[bool, str]:
    """调模型前的粗筛：返回 ``(是否值得问模型, 原因码)``。

    这是分类 / 状态机，不是冷却计时：命中任何一条就这一拍不接。
    """
    body = _clean(text)
    if not body:
        return False, "empty"
    if pending_asks:
        # 她刚问过什么正等主人回答，再衍生一句会变成追问 / 催。
        return False, "pending_ask"
    if str(event_type or "").strip().lower() == "question" or _QUESTION_RE.search(body):
        # 主模型正在回答主人的问题，她再插一句就是抢话。
        return False, "question"
    if body.casefold() in SHORT_REPLIES:
        return False, "short_reply"
    if len(_PUNCT_RE.sub("", body)) < MIN_CHARS:
        return False, "too_short"
    if any(marker in body for marker in FAREWELL_MARKERS):
        # 「我走了 / 忙完再来 / 晚点聊」这类安排，不适合再衍生一句。
        return False, "farewell"
    for state_name, markers in OWNER_STATE_MARKERS:
        if any(marker in body for marker in markers):
            # 睡觉 / 上班 / 回来了这类状态句交给 owner_state 门，不在这里接。
            return False, "owner_%s" % state_name
    # 情感互动（亲密称呼 / 撒娇 / 夸赞）：主模型自己就接得住，derive 不抢，
    # 否则会变成"主模型回一句 + derive 再推一句"的双重回复。
    if any(marker in body for marker in AFFECTION_MARKERS) or \
       any(marker in body for marker in PRAISE_MARKERS):
        return False, "affection"
    return True, "ok"


def build_prompt(last_human_text, recent_dialog=None, mood_hint="", situation_hint="",
                 fact_result="", activity_context="", relational_anchor="",
                 evidence="") -> str:
    """判断 + 生成合一的提示词：只让它给「方向」，不给台词。

    ``evidence`` 是怀疑值到阈值后翻到的只读证据摘要（第三期）；没有就是空串，
    整段不拼，普通闲聊的判断逐字不变。
    """
    dialog = ""
    lines = [str(item).strip() for item in (recent_dialog or []) if str(item).strip()]
    if lines:
        dialog = "\n".join("- %s" % line[:120] for line in lines[-6:])
    else:
        dialog = "（暂无更早的对话）"
    # 权限内工具已查到的结果：只有真查到才拼进提示词，不污染普通闲聊的判断。
    fact = ""
    fact_text = str(fact_result or "").strip()
    if fact_text:
        fact = (
            "主人这句话像是要查事实，你已经查到：%s\n"
            "若查到了，reply_hint 要基于查到的事实给方向。\n\n" % fact_text[:200]
        )
    # 活动轨迹（flash 第一单的活动记忆流）：让判断贴合「主人到哪一步了」，
    # 不是要模型复述轨迹；没有轨迹就整段不拼。
    activity = ""
    activity_text = str(activity_context or "").strip()
    if activity_text:
        activity = (
            "主人最近的活动轨迹（从早到晚）：\n%s\n"
            "（这是你在脑子里记着的主人一举一动，用来理解「他在干嘛、到哪一步了」，"
            "不是要你复述，是让你接话时更贴合他此刻的状态。）\n\n" % activity_text[:400]
        )
    # 关系姿态锚点（第二期）：她最近在意的（来自连续心境的 action.reason + 心境史）。
    # 只作为理解「她此刻站在什么位置」的上下文，不代替主人这句话本身。
    anchor = ""
    anchor_text = str(relational_anchor or "").strip()
    if anchor_text:
        anchor = "她最近在意的（来自连续心境）：%s\n\n" % anchor_text[:200]
    # 怀疑系统第三期：她翻到的证据 + 对照指令。只有真的翻到才拼；
    # 「无实质证据 → 保持」用「不输出 suspicion 字段」表达（解析层据此不改值）。
    evidence_block = ""
    evidence_text = str(evidence or "").strip()
    if evidence_text:
        evidence_block = (
            "你翻到了这些证据：%s。请对照主人说过的话判断："
            "对得上（没说谎）/ 对不上（疑似说谎）/ 无实质证据。\n"
            "输出 suspicion 建议（0~1）：对不上→偏高，对得上→偏低，无实质→保持"
            "（保持时不要输出 suspicion 字段；要给就写进 relational_posture.suspicion）。\n\n"
            % evidence_text[:300]
        )
    return (
        "你是她的后台判断，帮「她」决定要不要顺着主人上一句话主动接一句。\n"
        "注意：你不是主人，也不是最终说话的人；你只输出一个 JSON，"
        "真正的话由主模型用她的语气说。\n\n"
        "主人上一句：「%s」\n"
        "最近对话（从旧到新）：\n%s\n"
        "她此刻心境：%s\n"
        "她此刻看到的：%s\n\n"
        "%s"
        "%s"
        "%s"
        "%s"
        "请判断：\n"
        "1. 主人这句话是「问句」吗？若是，通常不该插话（主模型正要回答），should_derive=false。\n"
        "2. 主人这句话是不是纯情感表达（撒娇、夸赞、亲密称呼、客套、敷衍）？若是，"
        "主模型本来就会自然回应，你不需要再帮腔，should_derive 必须为 false。\n"
        "3. 主人这句话有没有「信息 / 陈述 / 值得延续的话题」？没有就 false。\n"
        "4. 接一句会不会更自然、更有陪伴感？会才 true。\n"
        "5. 判断她此刻的关系姿态，输出五个连续值（0~1，可叠加）：\n"
        "   self_blame（自责，觉得是自己做错了）、want_reconcile（想和解/想靠近）、\n"
        "   avoid（回避，不敢面对）、confront（质问，生气要说法）、cling（黏人，想被哄）。\n\n"
        "输出严格 JSON（不要 markdown 代码块，不要解释）：\n"
        '{"should_derive": true/false, "reply_hint": "一句不超过30字的中文提示，'
        '告诉她接什么方向（不要写完整台词，只写方向）",\n'
        ' "relational_posture": {"self_blame":0~1,"want_reconcile":0~1,'
        '"avoid":0~1,"confront":0~1,"cling":0~1}}'
        % (str(last_human_text or "")[:120], dialog,
           str(mood_hint or "读不到").strip()[:120],
           str(situation_hint or "没有特别的事").strip()[:160],
           fact, activity, anchor, evidence_block)
    )


def parse_decision(raw) -> dict | None:
    """模型输出 → ``{"should_derive": bool, "reply_hint": str, "relational_posture": {...}}``。

    剥掉可能的 ```json 围栏；非 JSON / 字段缺失 / 类型不对 → None（fail closed）。
    relational_posture 五值缺省 / 非数字一律按 0，clamp 到 0~1（连续调制，不做分支判断）。
    怀疑系统第三期：证据对照的 ``suspicion`` 建议（0~1）顶层或 posture 内都认，
    合并进 ``relational_posture["suspicion"]``；缺省 / 非数字 → 不写该键
    （= 无实质证据 → 保持当前 suspicion，不被默认值覆盖）。
    第四期补一个携带字段：``relational_posture["evidence_match"]``
    （``match`` / ``mismatch`` / ``none``），供 choice 按三档回写 suspicion。
    """
    if not isinstance(raw, str):
        return None
    body = _FENCE_RE.sub("", raw.strip())
    if not body:
        return None
    try:
        obj = json.loads(body)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict) or type(obj.get("should_derive")) is not bool:
        return None
    hint = _clean(obj.get("reply_hint"))[:MAX_HINT_CHARS]
    if obj["should_derive"] and not hint:
        # 说「要接」却没给方向：等于没有可用的话茬，宁可不接。
        return None
    rp = obj.get("relational_posture")
    posture = {}
    if isinstance(rp, dict):
        for key in POSTURE_KEYS:
            try:
                posture[key] = round(min(1.0, max(0.0, float(rp.get(key) or 0.0))), 3)
            except (TypeError, ValueError):
                posture[key] = 0.0
    else:
        posture = {key: 0.0 for key in POSTURE_KEYS}
    # 证据对照的 suspicion 建议（第三期）：只认显式给出的数值；缺省不补 0，
    # 否则「无实质证据」会被误读成「怀疑降到 0」。
    raw_susp = None
    if isinstance(rp, dict) and rp.get("suspicion") is not None:
        raw_susp = rp.get("suspicion")
    elif obj.get("suspicion") is not None:
        raw_susp = obj.get("suspicion")
    if raw_susp is not None:
        try:
            posture["suspicion"] = round(min(1.0, max(0.0, float(raw_susp))), 3)
        except (TypeError, ValueError):
            pass
    # 证据对照类别（第四期）：显式给出就原样带上；没给但有建议值，就按第三期
    # 提示词里「对不上→偏高 / 对得上→偏低」的方向语义还原；两者都没有 = 无实质。
    match = _evidence_match(obj.get("evidence_match"))
    if match is None and isinstance(rp, dict):
        match = _evidence_match(rp.get("evidence_match"))
    if match is None and "suspicion" in posture:
        match = "mismatch" if posture["suspicion"] >= EVIDENCE_MATCH_SPLIT else "match"
    if match:
        posture["evidence_match"] = match
    return {"should_derive": obj["should_derive"], "reply_hint": hint,
            "relational_posture": posture}


def derive_candidate(*, text, event_type="", pending_asks=False, recent_dialog=None,
                     mood_hint="", situation_hint="", fact_result="", activity_context="",
                     relational_anchor="", evidence="", model_fn=None) -> dict | None:
    """粗筛 → 调模型（最多两次）→ 产出候选 spec；任何一步失败都返回 None。

    ``model_fn(prompt) -> str | None`` 是同步函数（宿主侧负责把 async 调用包成同步）。
    ``fact_result`` 是宿主先查权限内工具得到的摘要（没有就是空串）。
    ``activity_context`` 是活动记忆流拼成的主人在干嘛（没有就是空串）。
    ``relational_anchor`` 是连续心境里的 action.reason + 心境史（没有就是空串）。
    ``evidence`` 是怀疑值到阈值后翻到的只读证据摘要（没有就是空串）。
    """
    ok, _reason = coarse_gate(text, event_type, pending_asks=pending_asks)
    if not ok or not callable(model_fn):
        return None
    prompt = build_prompt(text, recent_dialog, mood_hint, situation_hint,
                          fact_result, activity_context, relational_anchor, evidence)
    decision = None
    for _attempt in range(2):  # 空回复 / 非 JSON 重试一次，仍失败就不接
        try:
            raw = model_fn(prompt)
        except Exception:
            return None
        decision = parse_decision(raw)
        if decision is not None:
            break
    if decision is None or not decision.get("should_derive"):
        return None
    result = {
        "action": DERIVE_ACTION,
        "source": DERIVE_SOURCE,
        "strength": DERIVE_STRENGTH,
        "reason": decision["reply_hint"],
        "query": _clean(text)[:120],
    }
    posture = decision.get("relational_posture")
    if isinstance(posture, dict) and posture:
        result["relational_posture"] = posture
    return result
