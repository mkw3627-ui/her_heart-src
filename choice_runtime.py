# -*- coding: utf-8 -*-
"""宿主侧 tick 编排的纯辅助函数（无 IO、无宿主依赖、可单测）。

拆出来的理由：``__init__.py`` 依赖 ``plugin.sdk``，单测里导入不了；而下面四件事
全都是纯逻辑，正好可以独立回归：

1. ``TickGate``      —— tick 串行化（并发互斥），保证一轮 tick 完整跑完再跑下一轮；
2. 输入消毒          —— ``her_heart_choose`` 的 perceptions override 可能带脏 memory，
                        必须在进引擎前规范化，绝不把裸异常抛给宿主；
3. ``reconcile_pending_asks`` —— 多条 ask 只有一条能出声时，把没出声的问句从
                        ``pending_asks`` 回滚掉（否则白占退避窗口 30min–6h）；
4. 反馈事件          —— 把「主人对本轮问句的回答」和「原生执行回执」翻译成引擎认识的
                        accept / reject / outcome 事件，接上原本是死代码的反馈闭环。
"""

from __future__ import annotations

import math
import re
import threading

try:  # 插件包内（宿主加载 her_heart / her_heart.choice_runtime）
    from .engine.judge import classify_text, is_negated
except ImportError:  # 单文件导入（联调脚本把插件目录加进 sys.path）
    from engine.judge import classify_text, is_negated

__all__ = [
    "AFFIRM_SOFT_WORDS",
    "AFFIRM_WORDS",
    "CLAIM_WORDS",
    "REJECT_HARD_WORDS",
    "REJECT_SOFT_WORDS",
    "REJECT_WORDS",
    "RUNTIME_REV",
    "SpeechGate",
    "TickGate",
    "away_marker",
    "claim_words",
    "evidence_note",
    "feedback_events",
    "guard_note",
    "is_beat_continuation",
    "return_marker",
    "outcome_events",
    "reconcile_pending_asks",
    "sanitize_memory",
    "sanitize_perception_override",
    "verify_claims",
]

# 运行版本戳：宿主重载后可从 her_heart_status.runtime_rev 确认「跑的是这份代码」。
RUNTIME_REV = "2026-11-15.H18"

OVERRIDE_BOOL_KEYS = ("user_active", "user_busy", "quiet_hours")
MAX_OVERRIDE_EVENTS = 32
MAX_OVERRIDE_FACTS = 8

# ── L1 应答判定词表 ──
# 明确表态：只有短句里说清楚才算；婉转 / 推后单独一档（reject_soft / accept_soft），
# 两档在引擎里同样清挂起 / 同样执行，只是 reason_code 不同、便于事后看清主人态度。
REJECT_HARD_WORDS = (
    "不要", "不用", "不必", "不想", "不行", "不好", "不可以", "别放", "别唱",
    "不想听", "算了", "没空", "拒绝",
)
REJECT_SOFT_WORDS = (
    "先不", "先别", "不唱了", "不听了", "先不放", "改天", "下次", "等会",
    "等等", "再说", "歇会儿", "累了", "不着急", "过会儿", "晚点", "先歇",
)
AFFIRM_SOFT_WORDS = (
    "好吧", "行吧", "也行", "嗯嗯", "那就", "都可以", "随便", "你决定",
    "听你的", "哦好",
)
AFFIRM_WORDS = (
    "可以", "好啊", "好呀", "去吧", "放吧", "唱吧", "听吧", "同意", "没问题",
    "要听", "想看", "好的", "好", "行", "嗯", "要", "对",
)
# 兼容旧导入名（外部仍可能 from choice_runtime import AFFIRM_WORDS / REJECT_WORDS）。
REJECT_WORDS = REJECT_HARD_WORDS + REJECT_SOFT_WORDS
FEEDBACK_MAX_CHARS = 24
# 疑问句式不是回答："好不好 / 要不要 / 吗？" 里的"不好 / 不要"不能当成拒绝；
# 挂起期间的疑问算「在聊这件事」，也不判答非所问（不催、不放弃）。
QUESTION_MARKERS = ("？", "?", "好不好", "行不行", "要不要", "可不可以", "怎么样", "吗")
# 单字表态（好 / 行 / 嗯 / 对 / 要）只在整句表态或后面紧跟语气词时才算数：
# 「好听」「行了吧」这类词里恰好含单字，不算「答应」。
AFFIRM_FOLLOW = "，,。！!~～…、:：;； 呀啊哦吧呢嘛哈啦"

# ── G2 问答配对 / 话题对题 ──
# 答应必须绑定「最近一条还没被回答的问句」，且这句发言要晚于问话（asked_at ≤ 消息时间）；
# 再按话题过一遍：说着路上的事回「好呀」不算答应唱歌，不做纯词面匹配。
LIFE_MARKERS = (
    "路上", "出门", "上班", "下班", "回家", "到家", "小心", "注意安全",
    "车上", "门口", "电梯", "打车", "地铁", "公交", "骑车", "开车", "赶车",
)
# 顺序有意义：同句里既说路上又说歌，按「路上」算（那是在说别的事）。
REPLY_TOPIC_MARKERS = (
    ("life", LIFE_MARKERS),
    ("purchase", ("买", "付", "钱", "下单", "购物", "花", "账")),
    ("delete", ("删", "清除", "移除")),
    ("send", ("发", "消息", "邮件", "转告", "上传")),
    ("music", ("歌", "唱", "听", "曲", "练", "开嗓", "放")),
)
# 动作名（点分）里出现这些段，就归到对应话题。
ACTION_TOPIC_SEGMENTS = (
    ("purchase", ("cost", "pay", "payment", "purchase", "buy", "spend", "refund")),
    ("delete", ("delete", "remove", "erase", "format")),
    ("send", ("send", "post", "publish", "upload", "transfer", "external")),
    # 打招呼 / 说话类：主人在说「路上小心」这类生活话题时，正好对得上。
    ("life", ("speak", "greet", "chat", "call")),
    ("music", ("music",)),
)

# ── G3 未来条件 ──
# 「回来再 / 下班后 / 改天」这类答应是延迟许可：登记下来，不当场执行；
# 主人真的回来了也不由活跃信号单独触发「现在就做」。
CONDITIONAL_MARKERS = (
    "回来", "下班", "回家", "改天", "下次", "等会", "等等", "等一下", "等一会", "一会儿",
    "以后", "到时候", "晚点", "过会", "有空", "睡前", "明天", "过两天", "再说",
)

# ── 道别 / 别的计划（不是「答应现在做」）──
# 「好，我专心干活，忙完第一时间来找你」里的「好」是在答应去忙，不是在答应唱歌；
# 这类句子既不能判成「同意」，也不能当成「主人回来了」的证据。
PLAN_MARKERS = (
    "上班", "下班", "加班", "工作", "干活", "开会", "忙着", "忙完", "先忙", "去忙",
    "出门", "路上", "在车上", "出差", "休息", "早点睡", "睡觉", "我先去",
)
# 「人已经回来了」的正面证据：上一句虽然说了去忙，但这句是明确的回来。
RETURN_MARKERS = ("回来了", "到家了", "下班了", "我来了", "我回来啦")

# 整句表态允许残留的字：代词 / 连接词 / 语气词（「好呀，你唱吧」=> 你 + 唱吧）。
AFFIRM_NEUTRAL_CHARS = "你我咱那就也都先来去"
# 判断「这句是不是纯表态」时可以剥掉的虚字（「不用了」「算了啦」剥完即空）。
STANCE_NOISE_CHARS = AFFIRM_NEUTRAL_CHARS + AFFIRM_FOLLOW + "了吧啦呢嘛啊哦呀哈嗯这那样种么什"


# ── G4 槽位 ──
# 问名字类动作（如「想听哪首」）的答复里，昵称不是歌名：填不进槽，也不记拒绝、不催第二遍。
NICKNAME_WORDS = (
    "宝宝", "宝贝", "亲爱的", "老公", "老婆", "主人", "小可爱", "傻瓜", "坏蛋",
)
SENTENCE_MARKS = "，,。！!～~…"



def _as_float(value, default=None):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return number


# ══════════════════════════════════════════════════════════════════════
# 1. tick 串行化
# ══════════════════════════════════════════════════════════════════════

class TickGate:
    """非重入串行门：同一时刻只允许一轮 tick 在跑。

    周期线程与 ``her_heart_choose`` 会并发调用 tick；没有互斥时两边会各自读到同一份
    base_state，导致重复投递、state 丢写、日志串线（体检 B1）。
    这里用普通 ``threading.Lock``（**不是** RLock）：同一线程重入会直接超时返回，
    不会被误当成"已经持锁"放行。
    """

    def __init__(self, timeout: float = 30.0):
        self._lock = threading.Lock()
        self._timeout = float(timeout)
        self._held = 0          # 抢到锁的次数（tick 真正开始的次数）
        self._busy_hits = 0     # 等锁超时次数（有并发的直接证据）

    @property
    def stats(self) -> dict:
        return {"entered": self._held, "busy_timeouts": self._busy_hits,
                "timeout_seconds": self._timeout}

    def acquire(self, timeout: float | None = None) -> bool:
        wait = self._timeout if timeout is None else float(timeout)
        if self._lock.acquire(timeout=wait):
            self._held += 1
            return True
        self._busy_hits += 1
        return False

    def release(self) -> None:
        self._lock.release()


# ══════════════════════════════════════════════════════════════════════
# 2. 输入消毒（B3：脏 memory 绝不抛裸异常）
# ══════════════════════════════════════════════════════════════════════

def sanitize_memory(value):
    """把调用方塞进来的 ``memory`` 规范化。

    返回 ``None`` 表示这一项**整块忽略**（保留插件自己从记忆库读到的那份）；
    返回 dict 表示用规范化后的值覆盖。
    """
    if not isinstance(value, dict):
        return None
    priors = {}
    raw_priors = value.get("priors")
    if isinstance(raw_priors, dict):
        for key in raw_priors:
            number = _as_float(raw_priors[key], None)
            if number is None:
                continue
            key_text = str(key).strip()
            if key_text:
                priors[key_text] = max(0.0, min(1.0, number))
    facts = []
    raw_facts = value.get("facts")
    if isinstance(raw_facts, list):
        for fact in raw_facts[:MAX_OVERRIDE_FACTS]:
            if not isinstance(fact, dict):
                continue
            text = str(fact.get("text") or "").strip()
            if not text:
                continue
            facts.append({
                "text": text[:160],
                "score": _as_float(fact.get("score"), 0.0) or 0.0,
                "tier": str(fact.get("tier") or ""),
                "entity": str(fact.get("entity") or ""),
            })
    return {"priors": priors, "facts": facts}


def sanitize_perception_override(override):
    """``/choose`` 的 perceptions override → 只保留认得且干净的字段。"""
    if not isinstance(override, dict):
        return {}
    out: dict = {}

    for key in OVERRIDE_BOOL_KEYS:
        if key in override and isinstance(override[key], bool):
            out[key] = override[key]

    if "mood" in override:
        mood = override["mood"]
        if isinstance(mood, dict):
            valence = _as_float(mood.get("valence"), None)
            arousal = _as_float(mood.get("arousal"), None)
            if valence is not None and arousal is not None:
                clean = dict(mood)
                clean["valence"] = max(0.0, min(1.0, valence))
                clean["arousal"] = max(0.0, min(1.0, arousal))
                out["mood"] = clean
        elif mood is None:
            out["mood"] = None

    if "events" in override:
        events = override["events"]
        if isinstance(events, list):
            clean_events = []
            for event in events[:MAX_OVERRIDE_EVENTS]:
                if not isinstance(event, dict):
                    continue
                kind = str(event.get("type") or "").strip()
                if not kind:
                    continue
                clean = {
                    "type": kind[:40],
                    "text": str(event.get("text") or "")[:200],
                    "ts": _as_float(event.get("ts"), 0.0) or 0.0,
                }
                # 消息身份 / 同意出处 / 槽位 / 延迟条件：联调必须能原样注入，
                # 否则「同一条消息只消费一次」「合成事件不解锁明面」都没法验。
                for key, limit in (
                    ("action", 80), ("origin", 24), ("evidence", 120), ("msg_id", 80),
                    ("condition", 24), ("slot", 24), ("value", 60),
                ):
                    if event.get(key) is not None:
                        clean[key] = str(event.get(key) or "")[:limit]
                clean_events.append(clean)
            out["events"] = clean_events

    if "memory" in override:
        memory = sanitize_memory(override["memory"])
        if memory is not None:
            out["memory"] = memory

    if "heart_probe" in override:
        # 心流层冒烟探针（2026-11-14 H02）：只放行 active / purge 两个 bool 和若干
        # 「主人原话」。探针输入**强制** synthetic=True —— 调用方不能把自己伪装成
        # 真实发言；它们也永远不进 events，旧引擎看不到。
        probe = override["heart_probe"]
        if isinstance(probe, dict):
            texts = []
            raw_texts = probe.get("user_texts")
            if isinstance(raw_texts, list):
                for item in raw_texts[:MAX_OVERRIDE_EVENTS]:
                    if isinstance(item, dict):
                        text = str(item.get("text") or "").strip()[:200]
                        ts = _as_float(item.get("ts"), 0.0) or 0.0
                    elif isinstance(item, str):
                        text, ts = item.strip()[:200], 0.0
                    else:
                        continue
                    if not text:
                        continue
                    texts.append({"text": text, "ts": ts, "synthetic": True})
            out["heart_probe"] = {
                "active": bool(probe.get("active")),
                "purge": bool(probe.get("purge")),
                "user_texts": texts,
            }
    return out


# ══════════════════════════════════════════════════════════════════════
# 3. ask 记账回滚（B2）
# ══════════════════════════════════════════════════════════════════════

def reconcile_pending_asks(state, actions, delivered, base_state):
    """标记「引擎记了 pending、但这一 tick 没真正出声」的 ask。

    出口层每 tick 最多让主人物开口一次（``MAX_VOICE_PER_TICK``），引擎侧也已把
    每 tick 的 ask 限制为 1 条并让 ask 优先占声位。这里**不再回滚** pending：
    按主人定的规矩，挂起只在真实回答（accept / reject）或过期时滚动；若因为投递
    失败没出声，也保留退避记录，免得同一动作每 5 分钟在 decision_log 里被记一次
    「催问」（这正是「催问太频」的根因之一）。

    返回 ``(new_state, undelivered_actions)``：
    - ``new_state``：state 的深拷贝（不改动入参）；
    - ``undelivered_actions``：本轮生成了 ask 但没投递的动作名，供成长账本单独标记。
    """
    import copy

    if not isinstance(state, dict):
        return state, []
    actions = [a for a in (actions or []) if isinstance(a, dict)]
    asks = [str(a.get("action") or "") for a in actions if str(a.get("type") or "") == "ask"]
    if not asks:
        return state, []

    voiced = set()
    for receipt in delivered or []:
        if not isinstance(receipt, dict):
            continue
        if str(receipt.get("kind") or "") != "ask_voice":
            continue
        if not receipt.get("ok"):
            continue
        name = str(receipt.get("action") or "")
        if name:
            voiced.add(name)

    new_state = copy.deepcopy(state)
    undelivered = [name for name in asks if name and name not in voiced]
    return new_state, undelivered


# ══════════════════════════════════════════════════════════════════════
# 4. 反馈事件（B4）：把真实回答 / 真实回执接回引擎
# ══════════════════════════════════════════════════════════════════════

def _pending_snapshot(pending_asks):
    """只保留形状合法的挂起项（调用方可能塞脏 state）。"""
    out = {}
    if isinstance(pending_asks, dict):
        for name, item in pending_asks.items():
            if isinstance(item, dict):
                out[str(name)] = item
    return out


def _latest_pending_action(pending_asks):
    best, best_at = "", -1.0
    for name, item in _pending_snapshot(pending_asks).items():
        asked_at = _as_float(item.get("asked_at"), 0.0) or 0.0
        if asked_at >= best_at:
            best, best_at = str(name), asked_at
    return best


def _reply_action(pending, kind, msg_ts):
    """这句发言在回答哪条问句：必须 asked_at ≤ 消息时间，取最近的一条。

    音乐类的话优先落在音乐挂起上（「先不唱了」不该清掉更晚的无关问句），
    但同样要满足「问话发生在发言之前」—— 同一句旧消息重投时不会再去回答新问句。
    说话本身是音乐话题（点歌 / 拒绝唱）时，绝不退回去配对别的挂起：主人说「想听你唱」
    不该被算成在回答「能不能花一笔钱」。
    """
    if kind in ("music_refuse", "music_request", "music_sing_request"):
        pending = {k: v for k, v in pending.items() if str(k).startswith("music.")}
        if not pending:
            return ""
    best, best_at = "", -1.0
    for name, item in pending.items():
        asked_at = _as_float(item.get("asked_at"), 0.0) or 0.0
        if asked_at <= 0:
            continue
        if msg_ts is not None and asked_at > msg_ts:
            continue
        if asked_at >= best_at:
            best, best_at = str(name), asked_at
    return best


def _is_question(text: str) -> bool:
    """疑问句判定。``吗`` 只认句末（「妈妈」「干吗呢我」不该整句作废）。"""
    body = str(text or "")
    if "？" in body or "?" in body:
        return True
    if any(marker in body for marker in ("好不好", "行不行", "要不要", "可不可以", "怎么样")):
        return True
    return body.rstrip("。！!…~～ ").endswith("吗")


def _plan_marker(text: str) -> str:
    """这句话说的是「别的计划 / 要离开 / 要睡」而不是表态。"""
    body = str(text or "")
    for marker in PLAN_MARKERS:
        if marker in body:
            return marker
    return ""


def return_marker(text: str) -> str:
    """这句是不是明确的「我回来了」——显式回来能覆盖上一句的离开状态。"""
    body = str(text or "")
    for marker in RETURN_MARKERS:
        if marker in body:
            return marker
    return ""


def away_marker(text: str) -> str:
    """上一句是不是「我还在忙 / 我去上班了」——用来挡住假的「回来了」。"""
    if return_marker(text):
        return ""
    return _plan_marker(str(text or ""))


def _clauses(body: str) -> list:
    out, cur = [], ""
    for char in str(body or ""):
        if char in SENTENCE_MARKS:
            if cur.strip():
                out.append(cur.strip())
            cur = ""
        else:
            cur += char
    if cur.strip():
        out.append(cur.strip())
    return out


def _affirm_only(clause: str) -> bool:
    """分句去掉表态词 / 语气词 / 代词后是否为空（= 只在表态，没有新内容）。"""
    rest = str(clause or "")
    for word in sorted(set(AFFIRM_WORDS) | set(AFFIRM_SOFT_WORDS), key=len, reverse=True):
        rest = rest.replace(word, "")
    rest = "".join(
        char for char in rest
        if char not in AFFIRM_FOLLOW and char not in AFFIRM_NEUTRAL_CHARS
    )
    return not rest


def _affirmative_whole(body: str) -> bool:
    """整句都是表态：「好呀」/「那就唱吧」/「好呀，你唱吧」算；

    「好，我专心干活，忙完第一时间来找你」不算 —— 后半句是别的计划，不是答应。
    """
    clauses = _clauses(body)
    if not clauses:
        return False
    return all(_affirm_only(clause) for clause in clauses)


def _affirm_hit(body: str, word: str) -> bool:
    """整句表态才算答应：单字（好 / 行 / 嗯 / 对 / 要）后面必须是语气词或句末。

    修掉「好听」「行了吧」这类词里恰好含单字就被判成答应的问题；
    另外被前置否定管住的表态词（「不要」「不用」）不算答应——否定作用域见 judge.is_negated。
    """
    start = body.find(word)
    while start >= 0:
        if not is_negated(body, start):
            if len(word) > 1:
                return True
            after = body[start + 1:start + 2]
            if start + 1 >= len(body) or after in AFFIRM_FOLLOW:
                return True
        start = body.find(word, start + 1)
    return False


def _has_affirm_word(body: str) -> bool:
    """句子里有没有表态词（不要求整句表态）。用于「有答应意向 + 有未来条件」的延迟许可。"""
    body = str(body or "")
    for word in AFFIRM_SOFT_WORDS:
        start = body.find(word)
        while start >= 0:
            if not is_negated(body, start):
                return True
            start = body.find(word, start + 1)
    return any(_affirm_hit(body, word) for word in AFFIRM_WORDS)



def _clause_at(body: str, index: int) -> str:
    """index 所在的分句（按 SENTENCE_MARKS 切）。"""
    start = 0
    for pos in range(index - 1, -1, -1):
        if body[pos] in SENTENCE_MARKS:
            start = pos + 1
            break
    end = len(body)
    for pos in range(index, len(body)):
        if body[pos] in SENTENCE_MARKS:
            end = pos
            break
    return body[start:end]


def _stance_rest(clause: str, cue: str) -> str:
    """把表态词和虚字剥掉，剩下的是这条分句里「别的内容」。"""
    rest = str(clause or "").replace(cue, "", 1)
    return "".join(char for char in rest if char not in STANCE_NOISE_CHARS)


def _reject_in_scope(body: str, cue: str, action: str) -> bool:
    """拒绝词是否真的在回绝这件事（而不是在评价别的）。

    结构判据两条，满足任意一条才算：
    - **纯表态**：分句剥掉虚字后为空（「不好」「算了」「不用了」）；
    - **对题**：分句说的就是这个动作的话题（「不好听」回的是放歌）。

    「你什么都干不好」两条都不满足——那是在评价人，不是回绝这句问话，所以不算拒绝。
    另外被否定的拒绝词（「不是不想听」）也不算，交给双否逻辑翻回肯定。
    """
    start = body.find(cue)
    want = _action_topic(action)
    while start >= 0:
        if not is_negated(body, start):
            clause = _clause_at(body, start)
            if not _stance_rest(clause, cue):
                return True
            if want and _reply_topic(clause) == want:
                return True
        start = body.find(cue, start + 1)
    return False


def _verdict(text: str, action: str = ""):
    """L1 应答判定：返回 ``(verdict, matched)``；没有表态返回 ``("", "")``。

    判定顺序（先拒后允、先婉转后明确）：
    reject → reject_soft → accept_soft → accept → off_topic。
    疑问句既不算回答，也不算答非所问（是在聊这件事，不该被催）。
    """
    body = str(text or "").strip()
    if not body:
        return "", ""
    if _is_question(body):
        return "", ""
    for words, verdict in (
        (REJECT_HARD_WORDS, "reject"),
        (REJECT_SOFT_WORDS, "reject_soft"),
    ):
        for word in words:
            if _reject_in_scope(body, word, action):
                return verdict, word
    # 「明确答应」只认整句表态：短句、没有别的计划、每个分句都只是在表态。
    # 柔声答应（好吧 / 那就 / 听你的）同样要过这道关，否则「好吧，我专心干活」又会被
    # 当成「好吧，唱」。
    if len(body) <= FEEDBACK_MAX_CHARS and not _plan_marker(body) and _affirmative_whole(body):
        for word in AFFIRM_SOFT_WORDS:
            if word in body:
                return "accept_soft", word
        for word in AFFIRM_WORDS:
            if _affirm_hit(body, word):
                return "accept", word
    return "", ""


def _reply_topic(text: str) -> str:
    """这句话在说哪类事；识别不出返回空串。顺序决定优先级（路上优先于歌）。"""
    body = str(text or "")
    for topic, words in REPLY_TOPIC_MARKERS:
        if any(word in body for word in words):
            return topic
    return ""


def _action_topic(action: str) -> str:
    parts = [p for p in re.split(r"[._\-]", str(action or "").lower()) if p]
    for topic, words in ACTION_TOPIC_SEGMENTS:
        if any(part in words for part in parts):
            return topic
    return ""


def _topic_ok(action: str, text: str) -> bool:
    """答话话题要和动作对得上；说不出话题的短句靠配对与上下文，不硬拦。"""
    want = _action_topic(action)
    got = _reply_topic(text)
    return not want or not got or want == got


def _conditional_marker(*texts):
    """G3：回答或原问句里带未来条件 → 返回命中的条件词。"""
    for body in texts:
        for marker in CONDITIONAL_MARKERS:
            if marker in str(body or ""):
                return marker
    return ""


def _name_like(text: str) -> bool:
    """G4：像不像一个「名字」（歌名等），而不是昵称 / 整句话 / 别的话题。"""
    body = str(text or "").strip()
    if not body or len(body) > FEEDBACK_MAX_CHARS:
        return False
    if _is_question(body):
        return False
    if any(mark in body for mark in SENTENCE_MARKS):
        return False
    if any(word in body for word in NICKNAME_WORDS):
        return False
    if any(word in body for word in LIFE_MARKERS):
        return False
    return True


def _feedback_items(new_texts, now: float):
    """把「新的人类消息」统一成 {text, msg_id, ts}；字符串输入按当前时间处理。"""
    items = []
    for item in new_texts or []:
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            items.append({
                "text": text,
                "msg_id": str(item.get("msg_id") or ""),
                "ts": _as_float(item.get("ts"), now),
            })
        else:
            text = str(item or "").strip()
            if text:
                items.append({"text": text, "msg_id": "", "ts": float(now)})
    return items


def _one_feedback(item, pending, now: float):
    """单条人类消息 → 一条 L1 事件（或 None）。"""
    text = item["text"]
    msg_ts = item["ts"]
    judged = classify_text(text)
    kind = str(judged.get("event_type") or "")
    action = _reply_action(pending, kind, msg_ts)
    if not action:
        return None
    pending_item = pending.get(action) or {}
    verdict, matched = _verdict(text, action)
    if (not verdict and kind == "music_refuse" and str(action).startswith("music.")
            and not _is_question(text)):
        # 语义层已判定是拒绝（「请勿放歌」「现在不唱」「我没答应」），但字面不在拒绝
        # 词表里。挂起的正是音乐问句，就直接记成婉拒 —— 不能滑到 off_topic 让挂起继续吊着。
        verdict, matched = "reject_soft", "语义拒绝"
    if not verdict and kind in ("music_request", "music_sing_request") \
            and str(action).startswith("music.") and not judged.get("negated"):
        # 挂起的是音乐问句，主人再点一次同样的歌 = 明确的「想听」→ 温和答应。
        # 被否定的请求词（「请勿放歌」）已经被 judge 归成 music_refuse，这里再挡一次。
        verdict, matched = "accept_soft", "再点一次"
    if not verdict and not _plan_marker(text) and _conditional_marker(text) \
            and _has_affirm_word(text):
        # 「好呀，回来再听」：有答应词、又带未来条件 → 延迟许可（进 accept_deferred，
        # 不当场执行）。整句不全在表态，所以 _verdict 不会给 accept，这里补上语义。
        verdict, matched = "accept_soft", "条件答应"

    base = {
        "action": action,
        "ts": float(msg_ts),
        # 引擎契约：事件里的 text 是主人原话（不是动作名），evidence 是判定的依据摘录。
        "text": text[:120],
        "origin": "user_text",
        "evidence": text[:80],
        "msg_id": item.get("msg_id") or "",
        "judge": {"verdict": verdict, "matched": matched, "quote": text[:40]},
    }

    if verdict in ("accept", "accept_soft"):
        if _plan_marker(text):
            # 「好，我专心干活…」：表态词后面跟的是别的计划，不是对这句问话的答应。
            base["type"] = "off_topic"
            base["reason_code"] = "L1.off_topic|plan_not_consent"
            base["judge"]["verdict"] = "off_topic"
            return base
        condition = _conditional_marker(text, pending_item.get("ask_text"))
        if condition:
            base["type"] = "accept_deferred"
            base["condition"] = condition
            base["reason_code"] = "L1.accept_deferred|" + condition
            base["judge"]["verdict"] = "accept_deferred"
            return base
        if not _topic_ok(action, text):
            # G2：句子里有「好呀」但说的是别的事（路上 / 买东西…）→ 答非所问。
            base["type"] = "off_topic"
            base["reason_code"] = "L1.off_topic|topic_mismatch"
            base["judge"]["verdict"] = "off_topic"
            return base
        base["type"] = verdict
        base["reason_code"] = "L1." + verdict
        return base

    if verdict in ("reject", "reject_soft"):
        if kind == "music_refuse" and not str(action).startswith("music."):
            # 「先不唱了」不是对买东西那句问话的回答：判答非所问，别把无关挂起清掉。
            base["type"] = "off_topic"
            base["reason_code"] = "L1.off_topic|topic_mismatch"
            base["judge"]["verdict"] = "off_topic"
            return base
        base["type"] = verdict
        base["reason_code"] = "L1." + verdict
        return base

    # 没有表态：疑问句是在聊这件事，不判；否则按槽位 / 答非所问处理。
    if _is_question(text):
        return None
    slot = str(pending_item.get("requested_slot") or "")
    if slot:
        if _name_like(text):
            base["type"] = "slot_fill"
            base["slot"] = slot
            base["value"] = text[:40]
            base["reason_code"] = "L1.slot_fill|" + slot
            base["judge"]["verdict"] = "slot_fill"
            return base
        # G4：昵称 / 非名字 → 填不进槽，不记拒绝、不催第二遍。
        base["type"] = "slot_miss"
        base["reason_code"] = "L1.slot_miss|" + slot
        base["judge"]["verdict"] = "slot_miss"
        return base
    base["type"] = "off_topic"
    # 答非所问也要写清「为什么」：在说别的计划（上班/干活）≠ 没表态；话题不对 ≠ 没听到。
    if _plan_marker(text):
        base["reason_code"] = "L1.off_topic|plan_not_consent"
    elif not _topic_ok(action, text):
        base["reason_code"] = "L1.off_topic|topic_mismatch"
    else:
        base["reason_code"] = "L1.off_topic"
    return base


def feedback_events(new_texts, pending_asks, now: float):
    """主人对本轮问句的回答 → L1 事件（accept / accept_soft / accept_deferred /
    reject / reject_soft / slot_fill / slot_miss / off_topic）。

    - 只在「确实有挂起的问句」时判定；每条消息只回答**在它之前**问出的最近一条问句；
    - 答案要过话题关（G2）：说着路上的事回「好呀」不算答应唱歌；
    - 带未来条件的答应登记成延迟许可（G3），不当场执行；
    - 问名字类挂起（requested_slot）的答复按槽位判定（G4）：
      答名字 → 填槽；答昵称 / 别的 → slot_miss，不记拒绝也不催第二遍。
    """
    pending = _pending_snapshot(pending_asks)
    if not pending:
        return []
    events = []
    for item in _feedback_items(new_texts, now):
        event = _one_feedback(item, pending, now)
        if event:
            events.append(event)
    return events


def outcome_events(delivered, now: float):
    """宿主原生执行回执 → ``outcome`` 事件（只有真执行器才算，回执即证据）。

    只认 ``music_play``：回执只证明"宿主已接收播放消息"，不证明她开口说了话；
    所以问句类回执**不**生成 outcome，避免伪造成功。
    """
    events = []
    for receipt in delivered or []:
        if not isinstance(receipt, dict):
            continue
        if str(receipt.get("kind") or "") != "music_play":
            continue
        name = str(receipt.get("action") or "")
        if not name:
            continue
        verdict = "ok" if receipt.get("ok") else "fail"
        # 只有这里产出的回执是宿主真实执行结果；打上来源标记，账本据此区分
        # 真实回执与测试 / 注入的合成回执（合成的不许驱动真实动作）。
        events.append({"type": "outcome", "text": "%s:%s" % (name, verdict),
                       "ts": float(now), "origin": "host_receipt"})
    return events


# ══════════════════════════════════════════════════════════════════════
# 先证据后开口：完成类断言必须能对上真实证据
# ══════════════════════════════════════════════════════════════════════
#
# 反例（用户投诉「嘴巴比脑子快」）：后台只是把活提交了、甚至因为录音太短
# 根本没做成，主人物却已经说「唱完了 / 成品出来了」。插件看不到主人物最终
# 说出口的话，但能管住**自己递过去的参考文本**：凡是参考里出现完成类断言，
# 必须先向真执行器（music_synth）核对成品/作业状态；核对不到或对不上，
# 就把参考改写成「还在弄」的说法，并明确禁止报完成。这样即使主人物想照着
# 参考说，也拿不到「已经完成」这个错误前提。
CLAIM_WORDS = (
    "唱完了", "唱好了", "唱过了", "唱出来了", "做完了", "做好了", "做出来了",
    "弄好了", "搞定了", "放完了", "放过了", "播完了", "听完了", "听过了",
    "成品出来了", "成品好了", "可以听了", "能听了", "已经完成", "完成了",
    "完工了", "搞完了", "结束了",
)

_CLAIM_RE = re.compile("|".join(re.escape(word) for word in CLAIM_WORDS))


def claim_words(text) -> list[str]:
    """文本里出现的完成类断言词（按出现顺序去重）。"""
    body = str(text or "")
    if not body:
        return []
    seen: list[str] = []
    for match in _CLAIM_RE.finditer(body):
        word = match.group(0)
        if word not in seen:
            seen.append(word)
    return seen


def verify_claims(text, evidence) -> dict:
    """核对文本里的完成类断言是否有真实证据。

    ``evidence`` 是执行器给的证据块（music_synth:ms_claim_check）：
    ``{"checked": True, "can_claim_done": False, "state": "submitted", ...}``。
    返回 ``{claims, verdict, reason_code, evidence_state, can_claim_done}``：

    - ``no_claim``    —— 没有完成类断言，不需要核对；
    - ``supported``   —— 断言成立（成品真的在、作业真的成了）；
    - ``unsupported`` —— 有证据且证据说「还没完成」，断言不成立；
    - ``unverified``  —— 拿不到证据（跨插件不可用 / 超时），一律按不成立处理。
    """
    claims = claim_words(text)
    block = evidence if isinstance(evidence, dict) else {}
    checked = block.get("checked") is True
    can_claim = block.get("can_claim_done") is True
    state = str(block.get("state") or "")
    if not claims:
        return {"claims": [], "verdict": "no_claim", "reason_code": "L6.no_claim",
                "evidence_state": state, "can_claim_done": can_claim}
    if checked and can_claim:
        return {"claims": claims, "verdict": "supported",
                "reason_code": "L6.claim_supported",
                "evidence_state": state, "can_claim_done": True}
    if checked:
        return {"claims": claims, "verdict": "unsupported",
                "reason_code": "L6.claim_without_evidence",
                "evidence_state": state, "can_claim_done": False}
    return {"claims": claims, "verdict": "unverified",
            "reason_code": "L6.claim_unverified",
            "evidence_state": state, "can_claim_done": False}


def _evidence_text(evidence) -> str:
    """证据块 → 一句人能看懂的现状（不含结论）。"""
    block = evidence if isinstance(evidence, dict) else {}
    state = str(block.get("state") or "")
    detail = str(block.get("detail") or block.get("reason") or "").strip()
    label = {
        "done": "已经做出成品",
        "submitted": "刚提交，后台还没做完",
        "queued": "还在排队，没开始做",
        "processing": "正在做，还没做完",
        "blocked": "做不了/被拦下了，没有成品",
        "failed": "这次没做成，没有成品",
        "idle": "后台没有可对照的记录",
        "unknown": "后台状态不明",
    }.get(state, "后台状态不明")
    return label + (("：" + detail[:80]) if detail else "")


def guard_note(note: str, evidence, *, action: str = "") -> tuple[str, dict]:
    """出声前的最后一道核对：含完成断言的参考文本，按证据改写。

    返回 ``(可投递的参考文本, 核对结果)``。核对结果会进 decision_log，
    方便事后看清「这一句为什么被改写 / 为什么没让它说完成」。
    """
    check = verify_claims(note, evidence)
    check["action"] = str(action or "")
    if check["verdict"] in ("no_claim", "supported"):
        return str(note or ""), check
    head = (
        "【插件内部参考：不是主人说的话，也不是台词，不要照读；"
        "这是一条后台状态提示，主人并没有开口】\n"
    )
    if check["verdict"] == "unsupported":
        body = (
            "她本来想提一句「%s」，但出声前核对发现：%s。\n"
            "只能如实说还在弄 / 还没好；绝对不要声称已经唱完、做好、放完、可以听了。"
            "拿不准就什么也别说。\n" % (action or "刚才那件事", _evidence_text(evidence))
        )
    else:
        body = (
            "她本来想提一句「%s」，但出声前核对不到后台的真实状态（%s）。\n"
            "没有证据就当没完成：不要声称已经唱完、做好、放完、可以听了；"
            "拿不准就什么也别说。\n" % (action or "刚才那件事", _evidence_text(evidence))
        )
    return head + body + "不要提到插件、系统、后台提示，也不要解释这段话。", check


def evidence_note(evidence) -> str:
    """证据块 → 附在音乐类参考末尾的一行「先查证」提示；拿不到证据也如实写。"""
    block = evidence if isinstance(evidence, dict) else {}
    if block.get("checked") is not True:
        return ("（出声前核对不到后台状态：不要声称已经唱完 / 做好 / 可以听了；"
                "不确定就从头问，或者先不说。）\n")
    if block.get("can_claim_done") is True:
        return "（出声前核对：%s，可以如实说做好了。）\n" % _evidence_text(block)
    return ("（出声前核对：%s。只能说还在弄 / 还没好，不能报完成。）\n"
            % _evidence_text(block))


# ══════════════════════════════════════════════════════════════════════
# 出声互斥：用状态结构压掉「刚说完又开口」，不是冷却计时
# ══════════════════════════════════════════════════════════════════════

def is_beat_continuation(beat, previous):
    """H10 结构条件：这一拍是不是「上一拍同一形态的下一拍」。

    只看两个标签：同 ``shape_id``、同 ``episode_id``、``index`` 正好加一，且两边
    都不是合成来源。返回布尔；脏值一律 False。
    """
    if not isinstance(beat, dict) or not isinstance(previous, dict):
        return False
    if beat.get("synthetic") or previous.get("synthetic"):
        return False
    try:
        index = int(beat.get("index") or 0)
        previous_index = int(previous.get("index") or 0)
    except (TypeError, ValueError):
        return False
    return (str(beat.get("shape_id") or "") == str(previous.get("shape_id") or "")
            and str(beat.get("episode_id") or "")
            == str(previous.get("episode_id") or "")
            and index == previous_index + 1)


class SpeechGate:
    """一轮对话里只让她在最合适的时候开口。

    状态只有两个开关，全部由**可观察事件**驱动，没有一个秒数：

    - ``awaiting_user``：上一次推送之后，聊天里真的出现了一条新的「她」的发言，
      主人还没接话 —— 她刚说完，不许接着自说自话。**只有这一条是硬闸**；
    - ``just_after_user`` / ``conversation_active``：这一拍有新的主人发言，或者
      宿主报「对话还热着」—— 只降权、不再一票否决（主人 2026-11-11 定：
      原来的闸门太死，对话热着的时候她连一句都插不进去）。

    被压掉的开口不丢：记进 ``deferred``，等下一次允许开口时并进同一句里，
    不另起一条。这就是「合并」而不是「丢弃」。

    H10 多拍的**结构例外**不在这里判放行：门口只多记一项 ``last_beat``
    （上一次真正推出去的是哪一拍的标签）。宿主 ``_deliver`` 用
    ``is_beat_continuation`` 核对「同一形态的下一拍 + 聊天里真的多了她的发言 +
    主人没插话」才放行；主人一插话，剩余拍由心层作废，根本到不了这里。
    """

    MAX_DEFERRED = 3

    def __init__(self, state=None):
        raw = state if isinstance(state, dict) else {}
        self.awaiting_user = bool(raw.get("awaiting_user"))
        self.push_fingerprint = str(raw.get("push_fingerprint") or "")
        self.last_beat = (dict(raw.get("last_beat"))
                          if isinstance(raw.get("last_beat"), dict) else {})
        self.deferred = [item for item in (raw.get("deferred") or [])
                         if isinstance(item, dict)][-self.MAX_DEFERRED:]
        self.reason = ""

    def observe(self, *, new_human: bool, user_active: bool,
                chat_changed: bool = False, last_msg_type: str = "") -> dict:
        """每拍先更新状态，再决定这一拍能不能开口。"""
        if new_human:
            # 主人刚说话：上一轮「等她接话」的状态结束；这一拍只回答主人，不插话。
            self.awaiting_user = False
            self.push_fingerprint = ""
            self.reason = "just_after_user"
        elif self.push_fingerprint and chat_changed and str(last_msg_type) == "ai":
            # 上一次推送之后聊天里真的多了她的一条发言 → 她刚说完，等主人接话。
            self.awaiting_user = True
            self.push_fingerprint = ""
            self.reason = "awaiting_reply"
        elif self.awaiting_user:
            self.reason = "awaiting_reply"
        elif user_active:
            # D1：对话正热只算「软降权」，不再一票否决；allow 只由
            # 「她刚说完、主人还没接话」这一条硬状态决定。
            self.reason = "conversation_active"
        else:
            self.reason = "clear"
        allow = self.reason != "awaiting_reply"
        return {"allow": allow, "reason": self.reason,
                "awaiting_user": self.awaiting_user}

    def note_pushed(self, fingerprint: str, note: str = "", action: str = "",
                    beat=None) -> None:
        """记下「这一拍真的推了一条可能让她开口的参考」，下一拍核对聊天有没有新发言。

        ``beat`` 是这条参考带的拍标签（H10）；没带就是 ``{}`` —— 下一拍不会
        被当成「同一形态的前一拍」。
        """
        self.push_fingerprint = str(fingerprint or "")
        self.last_note = str(note or "")[:400]
        self.last_action = str(action or "")
        self.last_beat = dict(beat) if isinstance(beat, dict) else {}

    def defer(self, action: str, note: str, reason: str) -> None:
        """压掉一次开口：只留「想说什么」的最小信息，等下次合并。"""
        self.deferred.append({"action": str(action or ""),
                              "note": str(note or "")[:400],
                              "reason": str(reason or "")})
        self.deferred = self.deferred[-self.MAX_DEFERRED:]

    def take_deferred(self) -> list[dict]:
        rows = list(self.deferred)
        self.deferred = []
        return rows

    def snapshot(self) -> dict:
        return {"awaiting_user": self.awaiting_user,
                "push_fingerprint": self.push_fingerprint,
                "last_beat": dict(self.last_beat),
                "deferred": list(self.deferred),
                "reason": self.reason}
