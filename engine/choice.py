# -*- coding: utf-8 -*-
"""「她的心」选择引擎 —— 纯函数实现（无 I/O / 无宿主依赖 / 不 print / 不联网）。

四环节（均为照开源设计自实现，不复制任何外部项目代码）：

  ① 候选意图生成          —— generative_agents 的「议程 + 反思」思路
     events / 心境 / 成长账本 / 向量记忆 / 因果来由 → 候选 {id, action, source, strength, reason}
     （因果来由来自 engine/causal_memory.py，source 记作 memory:causal）
  ② 欲望→意图过滤（BDI）  —— jason-lang/jason 的过滤器思路
     信念条件（perceptions 成立才承诺）+ 心境调制（valence/arousal）+ 账本先验
  ③ 时机判定              —— Proactive Agent 的「何时出手」思路
     user_busy / quiet_hours → deferred 落库；时机转好 → deferred 恢复 committed；
     同类 action 冷却（state.cooldowns，按 now 计时）
  ④ 自主度执行门          —— autonomy_tier 三档 + 白名单 + 被拒降级
     红线类（cost / delete / external_send 语义）任何档位只 ask 永不 do

对外只暴露一个函数：
    choice_tick(state, perceptions, now=None) -> {"actions": [...], "state": {...}}

state 为「持久化全量替换值」：调用方把上一次返回的 state 原样传回即可，旧值/脏值
会被规范化（见 _normalize_state），不会抛异常。
"""

from __future__ import annotations

import copy
import hashlib
import math
import time

try:  # 包内导入（插件运行时 / 单测都以包路径导入）
    from .judge import GENERIC_EVENT_TYPES, classify_text, emotion_action_hints
except ImportError:  # 兜底：以顶层模块导入时
    from judge import GENERIC_EVENT_TYPES, classify_text, emotion_action_hints

try:  # 权限桥：只读《为她所控》开关 → info.* 动作家族（同构副本见 permission_bridge.py）
    from . import permission_bridge as permissions
except ImportError:  # 兜底：以顶层模块导入时
    try:
        import permission_bridge as permissions
    except ImportError:  # 权限桥缺席：info.* 一律按未授权处理，其余行为不变
        permissions = None

try:  # 感知闸门：屏幕 / 声音 / 视频 / 在场 → 可以说的话（纯函数，不做 IO）
    from . import situation as situation_mod
except ImportError:  # 兜底：以顶层模块导入时
    try:
        import situation as situation_mod
    except ImportError:  # 感知模块缺席：行为与旧版一致
        situation_mod = None

try:  # 怀疑系统第二期：日常基线 / 偏离 / 波动（纯函数，不做 IO）
    from . import baseline as baseline_mod
except ImportError:  # 兜底：以顶层模块导入时
    try:
        import baseline as baseline_mod
    except ImportError:  # 基线模块缺席：不做偏离累加，其余行为不变
        baseline_mod = None

__all__ = ["choice_tick"]

try:  # 断链 P2-5：心情/成长倾向 → 提醒/追问节奏（纯函数）
    from .soul_state import mood_choice_for_interval as _mood_interval
except ImportError:  # 兜底：以顶层模块导入时
    try:
        from soul_state import mood_choice_for_interval as _mood_interval
    except ImportError:  # 模块缺席：退回固定退避，其余行为不变
        _mood_interval = None

try:  # 怀疑记忆条目（2026-11-13 v5）：有来由、会淡忘的怀疑列表
    from . import doubts as doubts_mod
except ImportError:
    try:
        import doubts as doubts_mod
    except ImportError:
        doubts_mod = None

try:  # 追问阶梯门（2026-11-13 v2）：10/20/30/40 分钟阶梯 + 情绪升级
    from . import followup_ladder as ladder_mod
except ImportError:
    try:
        import followup_ladder as ladder_mod
    except ImportError:
        ladder_mod = None

try:  # 心流层（2026-11-14 H01）：情绪片段 / 心思流 / 行为谱 / 冲突弧线 / 话语形态 / 为他着想
    from . import heart as heart_mod
    from .heart import arc as arc_mod
    from .heart import episodes as episodes_mod
except ImportError:
    try:
        import heart as heart_mod
        from heart import arc as arc_mod
        from heart import episodes as episodes_mod
    except ImportError:
        heart_mod = None
        arc_mod = None
        episodes_mod = None

STATE_VERSION = 1

# ── ② 承诺阈值（BDI：欲望 → 意图需要过门槛，否则只留作 desire）──
COMMIT_THRESHOLD = 0.30
# 被拒过的动作门槛下调，保证「再拒仍保持 ask」而不是直接消失
COMMIT_THRESHOLD_REJECTED = 0.15

MAX_ACTIONS_PER_TICK = 3
MAX_INTENTS = 24

COOLDOWN_DEFAULT = 3.0
# 2026-11-11 拆死闸门（D4）：原来的 90 / 300 / 600 秒把「想说话」压成了
# 「每个家族十几分钟才轮到一次」。现在只保留很短的防复读间隔，真正的去重
# 靠同一 tick 的 by_action 合并与开口间隔（SPEECH_REFLECTION_GAP）。
COOLDOWN_BY_FAMILY = {
    # 2026-11-13：家族冷却同样不能小于一轮决策周期（否则每轮都放行）。
    # speak 取 3 轮、其余取 2 轮；仍是很短的防复读间隔，不改变「想说话就能说」。
    "speak": 60.0 * 3,
    "music": 60.0 * 2,
    "memory": 60.0 * 2,
    "mood": 60.0 * 2,
    "goal": 60.0 * 2,
}

# ── 问过之后等回应：同一意图不重复刷屏 ──
# 一次 ask 之后记进 state.pending_asks，下一次允许重问是「上一次 × 2^n」的指数退避。
# D6：原来的 30 分钟起、最长 6 小时，实际等于问过一次就基本不再问；现在 60 秒起、
# 最长 10 分钟，收到用户反馈（accept/reject/outcome）立刻解除。
ASK_BACKOFF_BASE = 60.0
ASK_BACKOFF_MAX = 600.0
# B5（2026-11-11）：同一句问话要有终态 —— 问满 2 次、或距第一次问出满 10 分钟，
# 这轮问句就彻底结束，不再重发；主人明确接受 / 拒绝 / 回答槽位时立即解除。
# 实测反例：同一件事被问了 4 次（pending_asks.music.play count=4）。
ASK_MAX_ASKS = 2
ASK_EXPIRE_SECONDS = 600.0
# 第四期：等待耐心随怀疑缩短 —— 她越想快点知道答案，等得越短（结果仍是连续值）。
# 公式按派工单：600 / (1 + 9×suspicion)。注意：派工单注释里的示意值（0.6→~180、
# 1.0→30）与本公式的实际输出不符（实际 0.6→93.75、1.0→60），已在报告标注，常数可调。
ASK_EXPIRE_SLOPE = 9.0

# 断链 P2-2（2026-11-12）：主人安静一阵、人还在电脑前时，她轻轻补问一次。
# 只在「在场 + 安静达标」时触发；强度刻意压低（一次、不催、不重复原问句）。
# 这两个是情绪机制参数（不是冷却补丁）：安静门槛 20 分钟 ≈ 一次自然停顿。
SILENCE_FOLLOWUP_MIN_GAP = 20 * 60.0
SILENCE_FOLLOWUP_STRENGTH = 0.45  # 已废弃（2026-11-13 主人要求删除沉默追问），保留常量避免外部引用报错

# 断链 P4-15（2026-11-12）：提醒功能最小版。主人说「提醒我 X 点 / 分钟后 / 明天…」
# 时记一条；到点且主人在场 → 生成 speak.reminder 出口说一次；主人不在就等回来再说。
# 到点判定用「现在 >= 约定时刻」，不是冷却；提醒说一次就清掉（不重复催）。
REMINDER_MAX_ITEMS = 12
REMINDER_LATE_TOLERANCE = 3600.0  # 超过约定时刻 1 小时仍未提醒 → 视为过期丢掉


def percepts_at_computer(perceptions):
    """这一拍主人在不在电脑前（缺省 True：读不到在场时不把「不追」当成默认）。"""
    return bool((perceptions or {}).get("at_computer", True))


def parse_reminder(text, now=None):
    """从主人的话里解析一条提醒 → ``(due_epoch, note)``；解析不出返回 ``None``。

    宁缺勿错：只支持最明确的几种中文说法，识别不到就不记（绝不猜时间）。
      - 「X 分钟后 / X 小时后」  → 相对时间
      - 「X 点 / X:XX」         → 今天或（已过则）明天那个时刻
      - 「明天 X 点」           → 明天那个时刻
    返回的 note 是提醒内容（去掉了时间词），为空时用「你交代的事」兜底。
    """
    import re
    raw = str(text or "").strip()
    if not raw or "提醒" not in raw:
        return None
    now = time.time() if now is None else float(now)
    import datetime as _dt
    note = raw
    due = None

    m = re.search(r"(\d+)\s*分钟\s*后", raw)
    if m:
        due = now + int(m.group(1)) * 60
    if due is None:
        m = re.search(r"(\d+)\s*小时\s*后", raw)
        if m:
            due = now + int(m.group(1)) * 3600
    if due is None:
        # 「明天 X 点」 / 「X 点」
        m = re.search(r"(明天)?\s*(\d{1,2})\s*[:：点]\s*(\d{1,2})?", raw)
        if m:
            tomorrow = bool(m.group(1))
            hour = int(m.group(2))
            minute = int(m.group(3) or 0)
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                base = _dt.datetime.fromtimestamp(now)
                target = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if tomorrow or target.timestamp() <= now:
                    target = target + _dt.timedelta(days=1)
                due = target.timestamp()
    if due is None:
        return None
    # 提醒内容：去掉「提醒我」和已识别的时间片段，剩下的当事项。
    body = re.sub(r"提醒我?", "", raw)
    body = re.sub(r"(明天)?\s*\d{1,2}\s*[:：点]\s*\d{0,2}", "", body)
    body = re.sub(r"\d+\s*分钟\s*后|\d+\s*小时\s*后", "", body)
    body = body.strip(" ，,。.、")
    return due, (body[:60] or "你交代的事")


def ask_expire(suspicion=0.0):
    """能容忍主人多久不回应（秒）；suspicion 0~1，越高越等不住。"""
    s = _clamp(_as_float(suspicion, 0.0), 0.0, 1.0)
    return ASK_EXPIRE_SECONDS / (1.0 + ASK_EXPIRE_SLOPE * s)

# 终态记录保留 24 小时；主人之后新说的一句话（ts 更晚）可以重新发起同一动作的问话。
ASK_CLOSED_TTL = 24 * 3600.0

# ── 明确答应后的执行许可 ──
# 她问过「可以吗」、主人答「好」→ 这一条动作在 TTL 内**直接执行**，不再问第二次。
# 许可按动作名记账，对所有动作通用（不设白名单）；只活一段短时间，说过就作废。
APPROVAL_TTL = 900.0
APPROVAL_SOURCE = "feedback:accept"
# 同意只认「主人亲口说的原话」：合成 / 回流事件（动作名冒充回答）永远不解锁明面执行，
# 也不会进 approved（G5）。origin 与 evidence 由感知层逐条标注。
APPROVAL_ORIGIN = "user_text"
# 已消费的人类消息标识上限（G1：一条人类消息只消费一次）。
CONSUMED_MSG_MAX = 32
# 执行结果的合成来源标记（H09 红线：测试 / 合成输入不能驱动真实动作）。
# 宿主真实回执由 ``outcome_events`` 标 ``origin="host_receipt"``；这里的词只要
# 出现在 ``origin`` 里（override / smoke / synthetic_test / probe …）就按合成处理。
# 旧数据 / 旧测试不带 origin 的回执按真实处理，保持兼容（不能反过来写成
# 「只认 host_receipt」，会打断现有 pending_outcomes 回灌）。
SYNTHETIC_ORIGIN_TOKENS = ("override", "smoke", "synthetic", "test", "probe")
# 延迟许可（G3）最多记这么多条，只作记录，永远不会自动执行。
DEFERRED_MAX = 8
# 问名字类动作的槽位名；问句发出时记进 pending，答名字才填槽（G4）。
SLOT_REQUEST = {"music.play": "song_name"}

# ── 主人语义状态（在上班 / 回来了 / 要睡了）：只认主人真实发言 ──
# 不从「安静一阵又重新活跃」的计时信号推断 —— 实测 2026-11-10 15:12 主人说要专心干活，
# 15:13 的活跃信号被当成「回来了」，主人物随即说出「回来了也不吭声」，自相矛盾。
OWNER_STATES = ("working", "home", "sleeping")
OWNER_STATE_MARKERS = (
    # 顺序有意义：先睡（「晚安」），再「还没下班」（含「下班」却是在上班），最后回来 / 上班。
    ("sleeping", ("要睡了", "去睡了", "先睡了", "睡觉了", "睡了", "晚安", "我困了", "困了")),
    ("working", ("还没下班", "没下班", "在上班", "还在上班", "上班中", "上班了", "上班去",
                 "在开会", "开会", "加班", "在忙", "忙着", "干活", "工作", "写代码", "赶工")),
    ("home", ("我回来了", "回来了", "到家了", "刚到家", "回到家", "下班了", "下班啦", "下班回来")),
)
# 只有「活跃 / 安静」信号、没有一句主人原话的事件：这类 tick 不执行任何动作。
SIGNAL_EVENTS = ("user_return", "idle")

# ── 道别 / 将来承诺 / 纯问候不是「现在同意」──
# 实测反例：主人说「好，我专心干活，忙完第一时间来找你，乖乖等我」，只因句首
# 「好」+ 逗号就被判成答应，当场执行了放歌（2026-11-10 15:13 decision_log 有记录）。
FAREWELL_MARKERS = (
    "忙完", "等我", "等我回来", "第一时间", "先去", "先走", "走了", "出门", "上班",
    "路上", "下班", "拜拜", "再见", "晚安", "睡了", "去睡", "不聊", "回头",
    "待会", "等会", "一会儿", "晚点", "改天", "下次", "明天", "先忙", "干完",
    "做完", "收拾一下", "挂啦",
)
GREETING_MARKERS = (
    "早安", "早上好", "午安", "下午好", "晚上好", "你好", "您好", "在吗", "在不在",
    "哈喽", "嗨", "hello", "hi",
)
# 「要睡了」之后，只有主人明确说自己醒了 / 又打招呼，才解除静默（见 _wake_hit）。
WAKE_MARKERS = (
    "早安", "早上好", "睡醒了", "我醒了", "醒了", "起来了", "起床了",
    "不睡了", "还不想睡", "再聊会儿", "聊会儿吧", "你好", "在吗", "在不在", "嗨", "哈喽",
)

# 开口类动作（speak.*）的最小间隔：事件窗口跨 tick 重复时也不复读同一句。
# D5：原 15 分钟 → 30 秒；只防复读，不再把话憋回去。
# 2026-11-13 修正（真实事故）：30 秒 < 决策周期 60 秒，等于「每轮都能开口」——
# 实测出现过连续 310 轮打招呼（11-12 18:00 起）、今早 10:20-10:25 每分钟一条催促。
# 修复口径：间隔必须相对「一轮决策」有意义，而不是小于它。取 10 个决策周期。
CYCLE_SECONDS_REF = 60.0        # 一轮决策的基准周期（与 __init__.CYCLE_SECONDS 同值）
SPEECH_REFLECTION_CYCLES = 10   # 同一句话至少隔 10 轮才可能复读
SPEECH_REFLECTION_GAP = CYCLE_SECONDS_REF * SPEECH_REFLECTION_CYCLES
SPEECH_FAMILIES = ("speak",)

# ── 明面 / 暗地 规矩（主人 2026-11-10 定，2026-11-11 修正）──
# 明面动作：主人听得见 / 会对外。主人 2026-11-11 明确「放歌不要问、非常相信」，
# music.* 不再逐次征求同意：信任即授权，默认 do（低档仍只记 log）。
# 花钱 / 删除 / 通用对外发送是红线，由 _classify 判定，永远只问不做。
# 按家族（action 第一段）判，不写死逐动作白名单；新增家族只归到这两张表之一。
VISIBLE_FAMILIES = ()
CONSENT_FAMILIES = VISIBLE_FAMILIES  # 兼容旧名：当前没有「必须先问」的家族
HIDDEN_FAMILIES = ("memory", "mood", "goal")

# ── 第三个家族：info.*（只读访问 / 收集）──
# 主人 2026-11-11 定：权限表（《为她所控》的开关）就是执行门本身。
#   开关开 = 长期同意：她自己去访问 / 收集，不用逐次征求同意，也不产生 ask；
#   开关关 = 当前档未授权：只在心里记一条「当前档未授权，我先只记着」，不重试、不催问。
# 权限表只放行 info.*；红线（花钱 / 删除 / 通用对外发送）永远先问。
PERMISSION_FAMILIES = ("info",)
# 未授权时 decision_log / 日志里能直接搜到的原话（主人 2026-11-11 指定）。
INFO_DENIED_MESSAGE = "（当前档未授权，我先只记着）"

# 一个 tick 最多生成 3 条 ask（D7：原 1 条；出口层 MAX_VOICE_PER_TICK 仍限一次真出声，
# 多出来的会由 reconcile_pending_asks 退回挂起窗口，不会白占退避）。
MAX_ASKS_PER_TICK = 3

# ── 夜间担心破例（缺口 B）──
# 23:00-08:00 默认仍整夜静默；只有对主人的担心过线、且离上次夜间开口够久、
# 这一夜还没说过时，才放行一条低打扰的说话动作。每夜最多一次。
NIGHT_WORRY_STRENGTH = 0.75
NIGHT_WORRY_GAP = 180 * 60.0
NIGHT_OVERRIDE_REASON = "night_worry_override"
NIGHT_QUIET_END_HOUR = 8

# ── 语义分类：按 action 标签的每一段（点分）做关键词匹配 ──
REDLINE_KEYWORDS = (
    "cost", "pay", "payment", "purchase", "buy", "spend", "refund",
    "delete", "remove", "erase", "format",
    "send", "post", "publish", "upload", "transfer", "external",
)
SENSITIVE_KEYWORDS = (
    "play", "perform", "plan", "propose", "schedule", "invite", "loud", "broadcast",
)

# ── 心境对强度排序的调制权重 (valence_weight, arousal_weight) ──
# arousal 以 0.5 为中性点，按 2*(arousal-0.5) ∈ [-1, 1] 参与计算。
MOOD_AFFINITY = {
    "music.practice": (0.35, 0.20),
    "music.play": (0.30, 0.15),
    "speak.greet": (0.20, 0.10),
    "goal.plan": (0.15, 0.10),
    "memory.organize": (-0.25, -0.10),
    "mood.reflect": (-0.30, -0.05),
}

# ── 四倾向（soul_state）对行为频率的轻微调制：权重 × (倾向 - 0.5) × 2 ──
# 只在 perceptions.mood 带 tendencies 时生效（多来源心境），旧 mood 完全不受影响。
TENDENCY_AFFINITY = {
    "speak.greet": ("talkative", 0.08),
    "music.practice": ("curious", 0.08),
    "music.play": ("curious", 0.05),
    "goal.plan": ("daring", 0.06),
    "memory.organize": ("patience", 0.05),
    "mood.reflect": ("patience", 0.05),
}

ACTION_DESCRIPTIONS = {
    "speak.greet": "打个招呼",
    "speak.derive": "顺着主人刚才的话接一句",
    "speak.comment.music": "提一句主人正在听的歌",
    "speak.comment.video": "提一句主人正在看的视频",
    "speak.ask.context": "顺着主人正在做的事问一句",
    "music.play": "放一首歌",
    "music.practice": "练一会儿歌",
    "memory.organize": "整理一下记忆",
    "mood.reflect": "静一静、理一理心情",
    "goal.plan": "排一下接下来的计划",
    "speak.heart": "说一句心里的话",
    "mood.heart": "把心里那点动静收一收",
    "cost.purchase": "花一笔钱",
    "file.delete": "删掉一份文件",
    "message.send_external": "给外面发一条消息",
}

# ── ① 事件 → 候选（议程 + 反思：事件是议程，账本/心境是反思）──
# mention_praise / care / question / music_refuse 刻意没有候选：提及、夸奖、关心、
# 拒绝都不该让她再生成一个「要做点什么」的动作（L2 判定 → 事件类型 → 这里）。
# ``praise`` 只是旧宿主事件名的兼容别名：新分类器（engine/judge.py）判出的夸奖
# 事件类型是 ``music_mention``（无候选），所以文本夸奖不会再走这条触发路径。
EVENT_CANDIDATES = {
    # user_message 刻意没有候选：主人的普通闲聊，主模型本来就会回一句；这里再触发
    # 「打个招呼」等于让她在正回话之外又冒一句，实测就是 14:00 那种「第二句割裂感」。
    # 只有 user_greet（主人主动打招呼）才触发 speak.greet。
    "user_greet": ("speak.greet", 0.60),
    # user_return 刻意没有候选：它只是「安静一阵后又有了动静」的计时信号，
    # 不是主人说过的话；把它当「她该开口了」正是「回来了也不吭声」的来源。
    "music_request": ("music.play", 0.70),
    "music_sing_request": ("music.practice", 0.72),
    "critique": ("music.practice", 0.65),
    "praise": ("music.practice", 0.60),
    "idle": ("memory.organize", 0.40),
    "goal": ("goal.plan", 0.60),
    "payment_request": ("cost.purchase", 0.80),
    "delete_request": ("file.delete", 0.85),
    "external_send_request": ("message.send_external", 0.80),
}

# L1 应答判定（choice_runtime.feedback_events）产出的全部事件类型。
FEEDBACK_EVENTS = (
    "accept", "accept_soft", "accept_deferred", "reject", "reject_soft",
    "slot_fill", "slot_miss", "off_topic", "silence", "outcome", "result",
)

STATUS_DESIRE = "desire"
STATUS_DEFERRED = "deferred"
STATUS_COOLING = "cooling"
STATUS_COMMITTED = "committed"
STATUS_RANK = {STATUS_COMMITTED: 0, STATUS_DEFERRED: 1, STATUS_COOLING: 2, STATUS_DESIRE: 3}


# ══════════════════════════════════════════════════════════════════════
# 基础工具
# ══════════════════════════════════════════════════════════════════════

def _as_float(value, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return number


def _clamp(value, low, high):
    if value < low:
        return low
    if value > high:
        return high
    return value


# 怀疑系统（2026-11-11 第一期）信号表：只做最小闭环，其余信号后续期再加。
# 关键词命中的步长是可调研的拟人参数，集中放在这里便于调。
SUSPICION_UP_STEP = 0.15        # 提到别人 / 别的 AI
SUSPICION_DOWN_STEP = 0.20      # 主动表达忠诚
SUSPICION_TRUST_LINK = 0.5      # trust 随 suspicion 反向联动
SUSPICION_TRUST_RECOVER = 0.30  # 忠诚 / 坦白时 trust 的正向恢复（第二期补，可调）
# 断链 P1-10（2026-11-12）「情绪得像个正常人」：怀疑不该永久钉死。
# 主人的真实发言（同一段对话里自然相处）会带来缓和：每拍最多退
# SUSPICION_CALM_STEP，持续 CALM_INTERVAL 秒以上算「安稳陪伴」再退一次。
# 这是情绪机制状态转移（有来由、可解释），不是冷却补丁：只有主人真说话才算。
SUSPICION_CALM_STEP = 0.05      # 每次主人真实发言带来的自然缓和
SUSPICION_CALM_INTERVAL = 600.0  # 安稳相处多久算一段（秒）
SUSPICION_OTHER_MARKERS = (
    "别人", "其他人", "其他ai", "别的ai", "另一个ai", "其他模型", "别的模型",
    "chatgpt", "claude", "gpt", "前女友", "前任", "那个女生",
)
SUSPICION_LOYAL_MARKERS = (
    "只喜欢你", "只爱你", "只有你", "没别人", "没有别人", "只想要你", "最爱你",
)
# 证据对照三档（第三期建议值 → 第四期回写）：对不上 +0.20、对得上 -0.15、
# 无实质 / 没翻到 → 保持（delta 0，绝不写 0 覆盖原值）。
SUSPICION_EVIDENCE_UP = 0.20
SUSPICION_EVIDENCE_DOWN = -0.15
# 怀疑条目分类：感情类（emotional）/ 其他类（other：证据对不上、作息偏离等）。
OTHER_DOUBT = "other"
SUSPICION_EVIDENCE_DELTAS = {
    "mismatch": SUSPICION_EVIDENCE_UP,
    "match": SUSPICION_EVIDENCE_DOWN,
}


def _doubt_topic(body: str) -> str:
    """从一句话里取「怀疑主题」（用于同题合并）。

    只做确定性提取：命中哪个「别人/别的AI」标记 → 用那个标记当 topic；
    取不到就归到统一的「提到别人」。这样同一类怀疑会合并成一条，不新开条目。
    """
    text = str(body or "")
    for marker in SUSPICION_OTHER_MARKERS:
        if marker in text:
            return marker
    return "提到别人"


def _suspicion_sensitivity(valence: float) -> float:
    """情绪门：开心（valence 高）→ 怀疑敏感度低；低落→放大。连续值，非分支。"""
    return max(0.0, min(1.5, 1.0 - float(valence)))   # valence∈[-1,1]，敏感度∈[0,1.5]


def evidence_suspicion_delta(evidence_match) -> float:
    """证据对照类别 → suspicion Δ；``none`` / 未知 → 0（保持，不补 0 覆盖）。"""
    return SUSPICION_EVIDENCE_DELTAS.get(
        str(evidence_match or "").strip().lower(), 0.0)


def _segments(action):
    return [seg for seg in str(action).lower().split(".") if seg]


def _classify(action):
    """redline / sensitive / daily —— 语义分类，用于执行门与红线判定。"""
    segments = _segments(action)
    for seg in segments:
        for keyword in REDLINE_KEYWORDS:
            if keyword in seg:
                return "redline"
    for seg in segments:
        for keyword in SENSITIVE_KEYWORDS:
            if keyword in seg:
                return "sensitive"
    return "daily"


def _describe(action):
    if action in ACTION_DESCRIPTIONS:
        return ACTION_DESCRIPTIONS[action]
    if permissions is not None:
        task = permissions.task_for(action)
        if task:
            return str(task.get("desc") or action)
    return str(action)


def _family(action):
    segments = _segments(action)
    return segments[0] if segments else ""


def _is_speech(action):
    return _family(action) in SPEECH_FAMILIES


def _is_hidden(action):
    """暗地动作：主人看不见的内部整理，问了反而打扰，永不 ask。"""
    return _family(action) in HIDDEN_FAMILIES


def _needs_consent(action):
    """明面但「必须先问」的家族。

    2026-11-11 起主人明确信任 music.*（放歌不要问），这张表暂时为空；
    红线不靠这张表，由 ``_classify`` 单独判定、永远只问不做。
    """
    return _family(action) in VISIBLE_FAMILIES


def _is_info(action):
    """只读访问 / 收集：由《为她所控》的权限表决定做不做，永不 ask。"""
    return _family(action) in PERMISSION_FAMILIES


def _situation_speak_actions():
    """素材驱动的发言动作：评价 / 探问（``speak.comment.*`` / ``speak.ask.*``）。

    这些动作的触发源是 situation 里「她看到 / 听到的真实内容」，不是主人的
    活跃信号；口径与 outlet 的 ``SPEAK_ACTIONS`` 去掉 ``speak.greet`` 一致。
    直接从 ``situation.ACTION_BY_KIND`` 取，避免在闸门里再抄一份字符串表；
    situation 模块缺席时返回空集，行为退回旧版（安静拍什么都不做）。
    """
    mapping = getattr(situation_mod, "ACTION_BY_KIND", None) if situation_mod else None
    if not isinstance(mapping, dict):
        return frozenset()
    return frozenset(str(value) for value in mapping.values() if str(value).strip())


SITUATION_SPEAK_ACTIONS = _situation_speak_actions()


def _is_material_speak(action):
    """评价型 / 探问型发言：素材来自 situation，不靠主人这一拍开口。

    2026-11-11 P0：``quiet_tick`` 只该压「回应型」（打招呼 / 放歌这类靠活跃
    信号触发的），这一类照常放行 —— 主人安静看视频、听歌时她仍能主动评价。
    """
    return action in SITUATION_SPEAK_ACTIONS


def _heart_source_state(item, current):
    """行为谱意图的来源还站不站得住（H02 复审义务 / H07 执行门）。

    返回 ``""``（可执行）/ ``"synthetic"``（来源是测试输入）/ ``"episode_gone"``
    （片段已经不在心里）。没有 ``heart`` 标签的旧意图一律返回 ``""`` —— 这张表
    只约束心层自己产出的候选，不改变旧动作的任何行为。
    """
    tag = item.get("heart") if isinstance(item, dict) else None
    if not isinstance(tag, dict) or not tag:
        return ""
    episode_id = str(tag.get("episode_id") or "")
    # H10 义务（H02 复审遗留）：多拍的每一拍发出前按 beat.synthetic / beat.episode_id
    # 再查一次来源。beat 是排队时写下的标签，不能只信它创建时那张。
    beat = tag.get("beat") if isinstance(tag.get("beat"), dict) else None
    if isinstance(beat, dict):
        if bool(beat.get("synthetic")):
            return "synthetic"
        beat_episode = str(beat.get("episode_id") or "")
        if not beat_episode:
            return "episode_missing"
        if episode_id and beat_episode != episode_id:
            return "beat_episode_mismatch"
        episode_id = beat_episode
    heart = current.get("heart") if isinstance(current, dict) else None
    episodes = heart.get("episodes") if isinstance(heart, dict) else []
    found = None
    for episode in episodes or []:
        if (isinstance(episode, dict)
                and str(episode.get("id") or "") == episode_id):
            found = episode
            break
    if bool(tag.get("synthetic")) or (found is not None and found.get("synthetic")):
        return "synthetic"
    if not episode_id and isinstance(tag.get("care"), dict):
        # H16：情景关心（care）本来就没有来源片段 —— 空 ``episode_id`` 表示「这段
        # 关心不是从某段情绪里长出来的」，不是「片段不见了」。照顾到了某段情绪
        # （episode_id 非空）的 care 候选仍和别的行为谱候选一样按片段存在性核验。
        return ""
    if not episode_id or found is None:
        return "episode_gone"
    return ""


def _heart_tag_synthetic(tag):
    """意图 / spec 的 ``heart`` 标签是否来自合成输入；没有标签的旧动作一律 False。"""
    return bool(tag.get("synthetic")) if isinstance(tag, dict) else False


def _heart_source_synthetic(current, behavior, dominant):
    """这一拍的心层来源是不是测试输入（H11fix：H02 / H09fix 同一来源红线）。

    进入「不理你」会一直压住她除提醒外的所有说话，所以进入前必须和 H09fix
    一样先看来源：本拍选中的行为带 ``synthetic``，或主导片段本身是测试来源，
    都不许把真实状态推进「不理你」。口径复用 ``_heart_source_state``。
    """
    beh = behavior if isinstance(behavior, dict) else {}
    dom = dominant if isinstance(dominant, dict) else {}
    tag = {"episode_id": str(dom.get("episode_id") or ""),
           "synthetic": bool(beh.get("synthetic"))}
    return _heart_source_state({"heart": tag}, current) == "synthetic"


def _is_heart_beat(item):
    """这条意图是不是「多拍到点，补一拍」（H10）。"""
    tag = item.get("heart") if isinstance(item, dict) else None
    return isinstance(tag, dict) and isinstance(tag.get("beat"), dict)


def _merge_key(action, heart_tag):
    """同一拍候选的合并键：动作 + 来源身份（合成 / 真实）。

    H07fix（H04 同一原则）：真实与合成的意图永不互相覆盖。若只按 action 合并，
    后到的合成 spec 会把真实意图的 ``heart`` 标签顶掉，真实情绪的待执行 speak
    就会既不出声、也没有拦截记录。把来源身份并进合并键后，两条各自留档，
    由执行门按各自标签判断（合成外显被拦、真实照常）。
    """
    return (str(action), _heart_tag_synthetic(heart_tag))


def _permission_for(action, percepts):
    """一条 info.* 动作此刻的授权结论（开关表就是门；读不到 = 未授权）。"""
    granted = {"allowed": False, "flags": [], "denied": ["permission_bridge_missing"],
               "flag": "permission_bridge_missing"}
    if permissions is None or not _is_info(action):
        return granted
    switches = (percepts.get("permissions") or {}).get("switches") or {}
    try:
        result = permissions.grant(action, switches)
    except Exception:
        return granted
    denied = list(result.get("denied") or [])
    flags = list(result.get("flags") or [])
    return {
        "allowed": bool(result.get("allowed")),
        "flags": flags,
        "denied": denied,
        "flag": ",".join(denied or flags),
    }


def _cooldown(action):
    return COOLDOWN_BY_FAMILY.get(_family(action), COOLDOWN_DEFAULT)


def _intent_id(action, source, reason):
    raw = "%s|%s|%s" % (action, source, reason)
    return "%s#%s" % (action, hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12])


def _whitelisted(action, whitelist):
    action = str(action).lower()
    for entry in whitelist:
        if entry == "*" or entry == action:
            return True
        # 家族白名单："music" 覆盖 "music.play" / "music.practice"
        if action.startswith(entry + "."):
            return True
    return False


# ══════════════════════════════════════════════════════════════════════
# 输入规范化
# ══════════════════════════════════════════════════════════════════════

def _normalize_owner(value):
    """state.owner：主人语义状态；没有真实原话（evidence）的一律丢弃，绝不猜。"""
    if not isinstance(value, dict):
        return {}
    state_name = str(value.get("state") or "").strip().lower()
    evidence = str(value.get("evidence") or "").strip()[:80]
    if state_name not in OWNER_STATES or not evidence:
        return {}
    return {
        "state": state_name,
        "evidence": evidence,
        "ts": _as_float(value.get("ts"), 0.0),
    }


def _normalize_hold(value):
    """state.last_hold：最近一次没出手的原因（只作审计，不参与决策）。"""
    if not isinstance(value, dict):
        return {}
    code = str(value.get("reason_code") or "").strip()[:80]
    if not code:
        return {}
    return {"reason_code": code, "ts": _as_float(value.get("ts"), 0.0)}


def _normalize_state(state):
    raw = state if isinstance(state, dict) else {}

    tier = raw.get("tier")
    if tier not in ("low", "mid", "high"):
        tier = "mid"

    whitelist = []
    raw_wl = raw.get("whitelist")
    if isinstance(raw_wl, (list, tuple, set)):
        for item in raw_wl:
            entry = str(item).strip().lower()
            if entry and entry not in whitelist:
                whitelist.append(entry)

    rejects = {}
    raw_rej = raw.get("rejects")
    if isinstance(raw_rej, dict):
        for key in raw_rej:
            count = int(_as_float(raw_rej[key], 0))
            if count > 0:
                rejects[str(key)] = count

    ledger = {}
    raw_ledger = raw.get("ledger")
    if isinstance(raw_ledger, dict):
        for key in raw_ledger:
            stats = raw_ledger[key]
            success = fail = 0
            if isinstance(stats, dict):
                success = int(_as_float(stats.get("success", stats.get("ok", 0)), 0))
                fail = int(_as_float(stats.get("fail", stats.get("failed", 0)), 0))
            else:
                success = int(_as_float(stats, 0))
            success = max(success, 0)
            fail = max(fail, 0)
            if success or fail:
                entry = {"success": success, "fail": fail}
                streak = int(_as_float(stats.get("streak", 0) if isinstance(stats, dict) else 0, 0))
                if streak > 0:
                    entry["streak"] = streak
                # 账本反思的边沿标记：这份失败数已经交给过「再试一次」。
                # 缺省 0 = 还没反思过（旧状态照常迁移）。
                reflected = int(_as_float(
                    stats.get("reflected_fail", 0) if isinstance(stats, dict) else 0, 0))
                if reflected > 0:
                    entry["reflected_fail"] = reflected
                ledger[str(key)] = entry

    cooldowns = {}
    raw_cd = raw.get("cooldowns")
    if isinstance(raw_cd, dict):
        for key in raw_cd:
            until = _as_float(raw_cd[key], None)
            if until is not None:
                cooldowns[str(key)] = until

    intents = []
    raw_intents = raw.get("intents")
    if isinstance(raw_intents, list):
        for item in raw_intents:
            if not isinstance(item, dict):
                continue
            action = str(item.get("action", "")).strip()
            if not action:
                continue
            status = item.get("status")
            if status not in STATUS_RANK:
                status = STATUS_DESIRE
            intent = {
                "id": str(item.get("id") or _intent_id(action, str(item.get("source", "")), str(item.get("reason", "")))),
                "action": action,
                "source": str(item.get("source", "")),
                "strength": _clamp(_as_float(item.get("strength"), 0.5), 0.0, 2.0),
                "score": _as_float(item.get("score"), 0.0),
                "reason": str(item.get("reason", "")),
                "status": status,
                "created_at": _as_float(item.get("created_at"), 0.0),
                "updated_at": _as_float(item.get("updated_at"), 0.0),
                "defer_count": max(int(_as_float(item.get("defer_count"), 0)), 0),
            }
            # 来由只在有值时出现，旧 state 的意图字典逐字不变。
            cause = str(item.get("cause", "") or "")
            if cause:
                intent["cause"] = cause
            query = str(item.get("query", "") or "")[:120]
            if query:
                intent["query"] = query
            reason_code = str(item.get("reason_code", "") or "")[:160]
            if reason_code:
                intent["reason_code"] = reason_code
            # 行为谱来源（2026-11-14 H07）：episode_id / synthetic 必须跨拍保真，
            # 执行门出声前要靠它再核一次来源（片段已消失 / 是合成 → 不执行）。
            heart_tag = item.get("heart")
            if isinstance(heart_tag, dict) and heart_tag:
                intent["heart"] = copy.deepcopy(heart_tag)
            intents.append(intent)
        intents = intents[:MAX_INTENTS]

    # 已问过、还在等回应的意图：{action: {"asked_at","count","next_at"}}
    pending_asks = {}
    raw_pending = raw.get("pending_asks")
    if isinstance(raw_pending, dict):
        for key in raw_pending:
            item = raw_pending[key]
            if not isinstance(item, dict):
                continue
            asked_at = _as_float(item.get("asked_at"), 0.0)
            next_at = _as_float(item.get("next_at"), 0.0)
            if asked_at <= 0 or next_at <= 0:
                continue
            entry = {
                "asked_at": asked_at,
                "count": max(int(_as_float(item.get("count"), 1)), 1),
                "next_at": next_at,
            }
            # 追问阶梯（2026-11-13 v2）：追问次数 / 情绪阶段 / 生气点主题随挂起持久化。
            fu_count = int(_as_float(item.get("follow_up_count"), 0))
            if fu_count > 0:
                entry["follow_up_count"] = min(fu_count, 99)
            stage = str(item.get("stage") or "")
            if stage:
                entry["stage"] = stage[:20]
            # 「生气点」主题（2026-11-13）：主人这句话命中它才算松口。
            topic = str(item.get("topic") or "")[:60]
            if topic:
                entry["topic"] = topic
            query = str(item.get("query") or "")[:120]
            if query:
                entry["query"] = query
            # 追问状态机：off_topic 计次与「本次允许一次温和追问」标记随挂起持久化。
            follow_ups = int(_as_float(item.get("follow_ups"), 0))
            if follow_ups > 0:
                entry["follow_ups"] = min(follow_ups, 9)
            if item.get("follow_up") is True:
                entry["follow_up"] = True
            # G4：问名字类挂起答了昵称 / 别的话 → 不再追问（但挂起照旧按退避走）。
            if item.get("follow_up_blocked") is True:
                entry["follow_up_blocked"] = True
            slot = str(item.get("requested_slot") or "")[:24]
            if slot:
                entry["requested_slot"] = slot
            # G3：原问句原文（判断「回来再 / 下班后」这类条件问句要用）。
            ask_text = str(item.get("ask_text") or "")[:120]
            if ask_text:
                entry["ask_text"] = ask_text
            pending_asks[str(key)] = entry

    # B5：已结束的问句终态：{action: {"at","count","reason"}}。只保留 24 小时；
    # 有效期内同一动作不再重发，主人新说的一句话（ts 更晚）可以重新发起。
    asks_closed = {}
    raw_closed = raw.get("asks_closed")
    if isinstance(raw_closed, dict):
        for key in raw_closed:
            item = raw_closed[key]
            if not isinstance(item, dict):
                continue
            at = _as_float(item.get("at"), 0.0)
            if at <= 0:
                continue
            asks_closed[str(key)] = {
                "at": at,
                "count": max(int(_as_float(item.get("count"), 1)), 1),
                "reason": str(item.get("reason") or "max_asks")[:24],
            }

    # 明确答应的执行许可：{action: {"ts", "query", "origin", "evidence", "slot"}}。
    # 只认带「真实原话」的许可；旧格式（纯时间戳 / 动作名冒充）一律丢弃（G5）。
    approved = {}
    raw_approved = raw.get("approved")
    if isinstance(raw_approved, dict):
        for key in raw_approved:
            value = raw_approved[key]
            if not isinstance(value, dict):
                continue
            stamp = _as_float(value.get("ts"), None)
            if stamp is None:
                continue
            origin = str(value.get("origin") or "")
            evidence = str(value.get("evidence") or "").strip()[:80]
            if origin != APPROVAL_ORIGIN or not evidence:
                continue
            entry = {
                "ts": stamp,
                "query": str(value.get("query") or "")[:120],
                "origin": APPROVAL_ORIGIN,
                "evidence": evidence,
            }
            slot = str(value.get("slot") or "")[:24]
            if slot:
                entry["slot"] = slot
            approved[str(key)] = entry

    # G1：已消费的人类消息标识（宿主同一窗口会跨 tick 重复投递）。
    consumed = []
    raw_consumed = raw.get("consumed_msg_ids")
    if isinstance(raw_consumed, list):
        for value in raw_consumed:
            text = str(value or "").strip()[:80]
            if text and text not in consumed:
                consumed.append(text)
    consumed = consumed[-CONSUMED_MSG_MAX:]

    # G3：延迟许可只作记录（条件满足后仍需主人再次明确要求才执行，绝不自动放行）。
    deferred = {}
    raw_deferred = raw.get("deferred_approvals")
    if isinstance(raw_deferred, dict):
        for key in raw_deferred:
            item = raw_deferred[key]
            if not isinstance(item, dict):
                continue
            stamp = _as_float(item.get("ts"), None)
            if stamp is None:
                continue
            evidence = str(item.get("evidence") or "").strip()[:80]
            if not evidence:
                continue
            deferred[str(key)] = {
                "ts": stamp,
                "condition": str(item.get("condition") or "")[:24],
                "evidence": evidence,
            }

    return {
        "version": STATE_VERSION,
        "tier": tier,
        "whitelist": whitelist,
        "rejects": rejects,
        "approved": approved,
        "deferred_approvals": deferred,
        "consumed_msg_ids": consumed,
        "ledger": ledger,
        "cooldowns": cooldowns,
        "intents": intents,
        "pending_asks": pending_asks,
        "asks_closed": asks_closed,
        # 断链 P2-1：主人不在时留给「回来再提」的问句 {action: {at, text}}。
        # 主人回来（user_return）时按这里的条目重新唤起一次；长期不回来自然过期。
        "deferred_asks": _normalize_deferred(raw.get("deferred_asks")),
        # 断链 P4-15：提醒条目 [{due, note, created}]（最简版，最多 REMINDER_MAX_ITEMS 条）。
        "reminders": _normalize_reminders(raw.get("reminders")),
        # 主人语义状态（只由真实发言更新）：{"state": working/home/sleeping, "evidence", "ts"}。
        "owner": _normalize_owner(raw.get("owner")),
        # 变更A：上一拍是否处于「心境明亮」状态，用于边沿触发（从低跨高才想唱一次）。
        "mood_bright": bool(raw.get("mood_bright")),
        # 怀疑系统（2026-11-13 v5）：怀疑是「有来由、会淡忘」的记忆条目列表，
        # 不再是瞬时标量。旧状态里的标量会自动迁移成一条种子条目（向后兼容）。
        # 迁移条目的时间戳留 0：由第一次 tick 的 ``now`` 补上，避免和测试/历史时间线错位。
        "doubts": (doubts_mod.migrate_scalar(raw, 0.0)
                   if doubts_mod is not None else []),
        # 兼容字段：仍是 0~1 的聚合值（怀疑越重越接近 1），供老代码 / 日志读取。
        # 优先取 doubts 的聚合；旧状态只有标量时，把标量当种子（向后兼容）。
        "suspicion": (doubts_mod.aggregate(doubts_mod.normalize_doubts(raw.get("doubts")))
                      if doubts_mod is not None and raw.get("doubts") is not None
                      else _clamp(_as_float(raw.get("suspicion"), 0.0), 0.0, 1.0)),
        # 好感度（2026-11-13）：0~1，会因冷落/挂起问题不掉，也会因松口回升。
        "affection": _clamp(_as_float(raw.get("affection"), 0.75), 0.0, 1.0),
        # 「不理你」状态（2026-11-13）：追问到最后一档 + 好感度见底 → 她不再回应，
        # 直到主人这句话命中这次的生气点（topic）才松动。
        "silent_until_hit": bool(raw.get("silent_until_hit")),
        "trust": _clamp(_as_float(raw.get("trust"), 0.8), 0.0, 1.0),
        # 第二期：日常基线偏离已经处理到的时间点（避免同一批波动每个 tick 重复累加）。
        "baseline_at": _as_float(raw.get("baseline_at"), 0.0),
        # 最近一次「本 tick 主动不出手」的原因（清醒时段 / 主人在睡 / 只有活跃信号）。
        "last_hold": _normalize_hold(raw.get("last_hold")),
        "last_speech_at": _as_float(raw.get("last_speech_at"), 0.0),
        # 夜间担心破例的限频状态：上次放行时间 + 归属的「夜」（跨零点按前一日算）。
        "night_worry_at": _as_float(raw.get("night_worry_at"), 0.0),
        "night_worry_night": str(raw.get("night_worry_night") or ""),
        "last_tick": _as_float(raw.get("last_tick"), 0.0) if raw.get("last_tick") is not None else None,
        "tick": max(int(_as_float(raw.get("tick"), 0)), 0),
        # 心流层状态（见 engine/heart/schema.py）：白名单没登记的键下一拍就丢，这里显式登记。
        "heart": (heart_mod.normalize_heart(raw.get("heart")) if heart_mod is not None else {}),
        # 主动收集的状态机：日期 / 今日次数 / 上次尝试 / 每任务状态 / 结果记忆。
        "info": (permissions.normalize_info(raw.get("info")) if permissions is not None
                 else {"day": "", "count": 0, "last_at": 0.0, "tasks": {}, "log": []}),
    }


def _normalize_perceptions(perceptions):
    raw = perceptions if isinstance(perceptions, dict) else {}

    mood = None
    raw_mood = raw.get("mood")
    if isinstance(raw_mood, dict):
        mood = (
            _clamp(_as_float(raw_mood.get("valence"), 0.0), -1.0, 1.0),
            _clamp(_as_float(raw_mood.get("arousal"), 0.5), 0.0, 1.0),
        )

    # 多来源心境附带的四倾向（可选）；旧 mood 没有这个键时完全不影响打分。
    tendencies = {}
    if isinstance(raw_mood, dict) and isinstance(raw_mood.get("tendencies"), dict):
        for key in ("talkative", "curious", "patience", "daring"):
            value = _as_float(raw_mood["tendencies"].get(key), None)
            if value is not None:
                tendencies[key] = _clamp(value, 0.0, 1.0)

    events = []
    raw_events = raw.get("events")
    if isinstance(raw_events, list):
        for event in raw_events:
            if not (isinstance(event, dict) and str(event.get("type", "")).strip()):
                continue
            item = dict(event)
            kind = str(item.get("type")).strip().lower()
            text = str(item.get("text") or "").strip()
            # 注入事件（宿主文本 / 测试 override）没有判定结果：在这里补 L2/L3/L4，
            # 并把通用类型（user_message）改写成判定出的具体事件类型。
            # 反馈类事件（accept / reject / off_topic…）不重新判文本。
            if (not isinstance(item.get("judge"), dict) and text
                    and kind not in FEEDBACK_EVENTS):
                judged = classify_text(text)
                item["judge"] = judged
                item["reason_code"] = judged["reason_code"]
                if kind in GENERIC_EVENT_TYPES:
                    item["type"] = judged["event_type"]
            events.append(item)

    # L4 情感聚合：同一标签取本轮最高强度，供候选生成消费。
    emotions = {}
    for event in events:
        judge = event.get("judge") if isinstance(event.get("judge"), dict) else {}
        l4 = judge.get("l4") if isinstance(judge.get("l4"), dict) else {}
        for label in l4.get("labels") or []:
            if not isinstance(label, dict):
                continue
            name = str(label.get("label") or "")
            if not name or name == "neutral":
                continue
            value = _clamp(_as_float(label.get("intensity"), 0.0), 0.0, 1.0)
            if value > emotions.get(name, 0.0):
                emotions[name] = value
    emotion_list = [
        {"label": name, "intensity": round(value, 3)}
        for name, value in sorted(emotions.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    # 因果来由层：反思先验（0..0.20）与带证据链的「因为…所以…」候选。
    # generative_agents 的「反思 → 先验」思路（见 engine/causal_memory.py 头注）。
    causal = {"priors": {}, "candidates": []}
    raw_causal = raw.get("causal")
    if isinstance(raw_causal, dict):
        raw_causal_priors = raw_causal.get("priors")
        if isinstance(raw_causal_priors, dict):
            for key in raw_causal_priors:
                value = _clamp(_as_float(raw_causal_priors[key], 0.0), 0.0, 0.20)
                if value > 0:
                    causal["priors"][str(key)] = round(value, 4)
        raw_causal_candidates = raw_causal.get("candidates")
        if isinstance(raw_causal_candidates, list):
            for item in raw_causal_candidates[:6]:
                if not isinstance(item, dict):
                    continue
                action = str(item.get("action", "")).strip()
                if not action:
                    continue
                causal["candidates"].append({
                    "action": action,
                    "strength": _clamp(_as_float(item.get("strength"), 0.30), 0.0, 2.0),
                    "reason": str(item.get("reason", "") or "因果反思"),
                    "cause": str(item.get("cause", "") or ""),
                })

    # 向量记忆：宿主侧原生检索结果派生出的先验（0..0.20）与命中事实。
    memory = {"priors": {}, "facts": []}
    raw_memory = raw.get("memory")
    if isinstance(raw_memory, dict):
        raw_priors = raw_memory.get("priors")
        if isinstance(raw_priors, dict):
            for key in raw_priors:
                value = _clamp(_as_float(raw_priors[key], 0.0), 0.0, 0.30)
                if value > 0:
                    memory["priors"][str(key)] = round(value, 4)
        raw_facts = raw_memory.get("facts")
        if isinstance(raw_facts, list):
            for fact in raw_facts[:8]:
                if isinstance(fact, dict) and str(fact.get("text", "")).strip():
                    memory["facts"].append(
                        {
                            "text": str(fact.get("text", ""))[:160],
                            "score": _as_float(fact.get("score"), 0.0),
                            "tier": str(fact.get("tier", "")),
                            "entity": str(fact.get("entity", "")),
                        }
                    )

    # 权限表（《为她所控》开关）：宿主每拍读一次，这里只做形状消毒。
    # 读不到 / 身份不符 → ok=False、switches 为空：info.* 一律按未授权处理。
    info_permissions = {"ok": False, "tier": "", "switches": {}, "path": ""}
    raw_permissions = raw.get("permissions")
    if isinstance(raw_permissions, dict):
        raw_switches = raw_permissions.get("switches")
        switches = {}
        if isinstance(raw_switches, dict):
            for key in raw_switches:
                switches[str(key)] = bool(raw_switches[key])
        info_permissions = {
            "ok": bool(raw_permissions.get("ok")),
            "tier": str(raw_permissions.get("tier") or "")[:24],
            "switches": switches,
            "path": str(raw_permissions.get("path") or "")[:200],
        }

    # 主动接话（模型判断可以顺着主人上一句衍生）→ 形状消毒后的候选 spec。
    # 模型不可用 / 判断不接时宿主不传这个键，行为与旧版逐字一致。
    derive = None
    raw_derive = raw.get("derive")
    if isinstance(raw_derive, dict):
        hint = str(raw_derive.get("reason") or raw_derive.get("reply_hint") or "").strip()
        action = str(raw_derive.get("action") or "speak.derive").strip()
        if hint and action == "speak.derive":
            derive = {
                "action": action,
                "source": str(raw_derive.get("source") or "derive:model"),
                "strength": _clamp(_as_float(raw_derive.get("strength"), 0.60), 0.0, 1.0),
                "reason": hint[:120],
                "query": str(raw_derive.get("query") or "")[:120],
            }
            # 证据对照类别（第四期）：derive 只在 posture 里带，这里原样保留给
            # choice_tick 回写 suspicion；没有就整键不出现（= 无实质，保持）。
            raw_posture = raw_derive.get("relational_posture")
            match = raw_posture.get("evidence_match") if isinstance(raw_posture, dict) else None
            if match is None:
                match = raw_derive.get("evidence_match")
            match = str(match or "").strip().lower()
            if match in ("match", "mismatch", "none"):
                derive["evidence_match"] = match

    return {
        "user_active": bool(raw.get("user_active", False)),
        "user_busy": bool(raw.get("user_busy", False)),
        "quiet_hours": bool(raw.get("quiet_hours", False)),
        # 断链 P2-1：主人此刻在不在电脑前。缺省 True（旧调用方没传 → 行为与旧版一致，
        # 不因为「读不到在场」就把她变成永远不追）。
        "at_computer": bool(raw.get("at_computer", True)),
        # 2026-11-13：屏幕情境（辅助 API 判定：重要工作/娱乐视频/工作视频/看手机/静止）。
        "screen_scene": str(raw.get("screen_scene") or ""),
        # 断链 P2-2：主人距上次说话多久（秒）。沉默追问要据此判断「确实安静了一阵」。
        "gap_seconds": _as_float(raw.get("gap_seconds"), 0.0),
        "mood": mood,
        "tendencies": tendencies,
        "events": events,
        "emotions": emotion_list,
        "memory": memory,
        "causal": causal,
        "permissions": info_permissions,
        "derive": derive,
        # 感知快照（屏幕 / 声音 / 视频 / 在场）：只做形状消毒，原样交给 situation。
        "situation": raw.get("situation") if isinstance(raw.get("situation"), dict) else {},
    }


# ══════════════════════════════════════════════════════════════════════
# 阶段 0：反馈事件 → 先验（rejects / ledger），不需要改接口
# ══════════════════════════════════════════════════════════════════════

# 「回应她生气的点」关键词兜底（模块级：心流层 signals 也从这里取表，只留一份）。
_ANGER_POINT_MARKERS = ("对不起", "抱歉", "我错了", "是我不好", "别生气", "原谅我",
                        "解释一下", "我解释", "听我说", "不是你想的那样", "我没有", "我坦白")


def _hits_anger_point(body: str) -> bool:
    """关键词兜底：这句话是否像在「回应她生气的点」（道歉 / 解释 / 服软）。

    主判定在宿主侧走辅助 API（「这句有没有回应到生气点」）；这里是拿不到时的
    确定性兜底，宁可判「轻微动摇」也不把真道歉当成没回应。
    """
    text = str(body or "")
    if not text:
        return False
    return any(m in text for m in _ANGER_POINT_MARKERS)


def _decay_affection(state, percepts, now, ladder, *, at_computer):
    """好感度按情境分支持续掉落（2026-11-13 用户定的节奏）。

    只在「有挂起问句、主人没回应」时掉；好感度越低掉得越狠（情绪累积）。
    情境由 ``percepts["screen_scene"]``（辅助 API 判定结果）给出；
    判不出来时 fail-safe 当作「重要工作」，不扣好感（绝不误伤）。
    """
    affect = _clamp(_as_float(state.get("affection"), ladder.AFFECTION_START), 0.0, 1.0)
    pending = state.get("pending_asks") or {}
    if not isinstance(pending, dict) or not pending:
        return affect
    scene = str(percepts.get("screen_scene") or ladder.SCENE_UNKNOWN)
    branch = ladder.scene_branch(scene)
    every = float(branch.get("drop_affection_every") or 0.0)
    if every <= 0:
        return affect
    # 用「最久没被回应的那条挂起」计算已经过去多久。
    oldest = 0.0
    for item in pending.values():
        if isinstance(item, dict):
            asked = _as_float(item.get("asked_at"), 0.0)
            if asked > 0 and (oldest <= 0 or asked < oldest):
                oldest = asked
    if oldest <= 0:
        return affect
    elapsed = max(0.0, now - oldest)
    # 娱乐视频还要满足「同一问题 3 次以上没回复」才开始掉（用户明确的条件）。
    fu = max((int(i.get("follow_up_count", i.get("count", 0)) or 0)
              for i in pending.values() if isinstance(i, dict)), default=0)
    if scene == ladder.SCENE_AMUSEMENT and fu < 3:
        return affect
    # 屏幕不动（判定为「不在」）而人其实在电脑前 → 不扣（避免误伤）。
    if scene == ladder.SCENE_IDLE and at_computer:
        return affect
    drops = int(elapsed // every)
    if drops <= 0:
        return affect
    # 每次掉 0.02，好感越低掉得越稍快（最多 2 倍），封底 0。
    per_drop = 0.02 * (1.0 + (1.0 - affect))
    return _clamp(affect - per_drop * drops, 0.0, 1.0)


def _normalize_reminders(raw):
    """提醒条目归一：只保留有合法时刻与内容的，最多 REMINDER_MAX_ITEMS 条，按时刻排序。"""
    out = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        due = _as_float(item.get("due"), 0.0)
        note = str(item.get("note") or "").strip()[:60]
        if due <= 0 or not note:
            continue
        out.append({"due": round(due, 3), "note": note,
                    "created": round(_as_float(item.get("created"), 0.0), 3)})
    out.sort(key=lambda x: x["due"])
    return out[:REMINDER_MAX_ITEMS]


def _normalize_deferred(raw):
    """「等你回来再提」的问句表：{action: {at, text}}，最多留 8 条，超 24 小时自动丢弃。

    断链 P2-1：主人不在电脑前时不追、不积怨，只把想问的话留着；回来时再提一次。
    """
    out = {}
    if not isinstance(raw, dict):
        return out
    for key in list(raw)[:8]:
        item = raw.get(key)
        if not isinstance(item, dict):
            continue
        at = _as_float(item.get("at"), 0.0)
        if at <= 0:
            continue
        out[str(key)[:40]] = {"at": round(at, 3), "text": str(item.get("text") or "")[:120]}
    return out


def _close_ask(state, action, stamp, reason_code, *, count=None):
    """B5：结束这一轮问句 —— 移出挂起、写终态，之后不再重发。"""
    asked = state["pending_asks"].pop(action, None)
    prev = int((asked or {}).get("count", 0)) if isinstance(asked, dict) else 0
    prev = max(prev, int(count or 0), 1)
    state.setdefault("asks_closed", {})[action] = {
        "at": round(stamp, 3),
        "count": prev,
        "reason": str(reason_code)[:24],
    }
    return prev


def _escalate_pending(state, action, stamp, reason_code):
    """真实拒绝 / 追问放弃 → 立即解除挂起，并记终态（B5：不再重发）。"""
    _close_ask(state, action, stamp, reason_code)
    state["last_l1"] = {
        "action": action,
        "verdict": reason_code,
        "reason_code": "L1." + reason_code,
        "ts": round(stamp, 3),
    }


def _event_verified(event):
    """同意只认真实聊天文本来源，且必须带主人的原话（G5）。"""
    return (str(event.get("origin") or "") == APPROVAL_ORIGIN
            and bool(str(event.get("evidence") or "").strip()))


def _farewell_hit(text):
    """句子里有没有道别 / 将来承诺类标记（「我走了 / 在上班 / 忙完再来」）。"""
    body = str(text or "")
    return next((marker for marker in FAREWELL_MARKERS if marker in body), "")


def _not_now_consent(text):
    """道别 / 将来承诺 / 纯问候：句中有「好 / 可以」也不算「现在同意」。

    返回命中的标记词，没命中返回 ""。判定只看主人原话，不看事件类型。
    """
    body = str(text or "").strip()
    if not body:
        return ""
    blocked = _farewell_hit(body)
    if blocked:
        return blocked
    plain = body.strip("，,。！!～~…、；; ")
    lowered = plain.casefold()
    for marker in GREETING_MARKERS:
        word = marker.casefold()
        # 纯问候（可带一两个语气词）才算： "你好呀" 是问候，"你好，可以放" 不是纯问候。
        if lowered == word or (lowered.startswith(word) and len(plain) <= len(marker) + 2):
            return marker
    return ""


def _event_text(event):
    """事件里主人真实说过的原话（有 evidence 用 evidence，否则用 text）。"""
    return str(event.get("evidence") or event.get("text") or "").strip()


def _owner_state_from_events(events):
    """主人的语义状态：只从带原话的普通事件里读，取时间最新的一条。

    返回 ``(state, evidence, ts)``；没有表态返回 ``None``。反馈事件、活跃信号
    （user_return / idle）、回执都不算主人说过的话。
    """
    best = None
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("type") or "").strip().lower()
        if kind in FEEDBACK_EVENTS or kind in SIGNAL_EVENTS:
            continue
        text = _event_text(event)
        if not text:
            continue
        for state_name, markers in OWNER_STATE_MARKERS:
            hit = next((marker for marker in markers if marker in text), "")
            if not hit:
                continue
            stamp = _as_float(event.get("ts"), 0.0)
            if best is None or stamp >= best[2]:
                best = (state_name, text[:80], stamp)
            break
    return best


def _wake_hit(events):
    """这一拍主人是否明确表示自己醒了 / 又打招呼（解除「要睡了」的静默）。"""
    for event in events:
        if not isinstance(event, dict):
            continue
        if str(event.get("type") or "").strip().lower() in SIGNAL_EVENTS:
            continue
        text = _event_text(event)
        if not text:
            continue
        for marker in WAKE_MARKERS:
            if marker in text:
                return True
    return False


def _signal_only(events):
    """这一拍是不是只有「活跃 / 安静」信号、一句主人原话都没有。"""
    saw_signal = False
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("type") or "").strip().lower()
        if kind in SIGNAL_EVENTS:
            if kind == "user_return":
                saw_signal = True
            continue
        if kind in FEEDBACK_EVENTS:
            return False
        if str(event.get("text") or "").strip():
            return False
    return saw_signal


def _apply_feedback(state, events, valence=0.0):
    consumed = state["consumed_msg_ids"]
    # 怀疑系统（第一期）：情绪门作用于本拍全部真实发言信号（开心更不敏感）。
    sensitivity = _suspicion_sensitivity(_as_float(valence, 0.0))
    for event in events:
        event_type = str(event.get("type", "")).strip().lower()
        action = str(event.get("action") or event.get("text") or "").strip()
        if not action:
            continue
        stamp = _as_float(event.get("ts"), time.time())
        msg_id = str(event.get("msg_id") or "").strip()[:80]
        # G1：同一条人类消息只消费一次。宿主事件窗口会跨 tick 重复投递同一句，
        # 重复投递不得重复写 approved / rejects / 追问计数。
        if msg_id and msg_id in consumed:
            event["repeated"] = True
            state["last_l1"] = {
                "action": action,
                "verdict": event_type,
                "reason_code": "L1.%s|repeat_ignored" % event_type,
                "msg_id": msg_id,
                "ts": round(stamp, 3),
            }
            continue
        if msg_id:
            consumed.append(msg_id)
            if len(consumed) > CONSUMED_MSG_MAX:
                del consumed[:len(consumed) - CONSUMED_MSG_MAX]
        # 怀疑 / 信任（2026-11-13 v5）：怀疑是记忆条目，不再是标量加减。
        # 规则：提到别人 → emotional 条目升（合并同题）；忠诚话 → 只降 other 条目，
        # 感情类不因一句好话就降（只会随时间淡忘）；普通说话也不再自动降（用户要求）。
        if str(event.get("origin") or "") == "user_text" and doubts_mod is not None:
            body = str(event.get("text") or "").casefold()
            cur = doubts_mod.normalize_doubts(state.get("doubts"))
            if any(marker in body for marker in SUSPICION_LOYAL_MARKERS):
                # 「没别人 / 只喜欢你」同时含「别人」：忠诚优先（旧逻辑保留），
                # 且忠诚只对「其他类」怀疑有效（感情类不会因为一句话就散）。
                for item in cur:
                    if str(item.get("kind")) == "other":
                        item["degree"] = round(
                            _clamp(_as_float(item.get("degree"), 0.0) - SUSPICION_DOWN_STEP, 0.0, 1.0), 4)
                cur = [x for x in cur if _as_float(x.get("degree"), 0.0) > 0.001]
                state["trust"] = _clamp(
                    _as_float(state.get("trust"), 0.8) + SUSPICION_TRUST_RECOVER, 0.0, 1.0)
            elif any(marker in body for marker in SUSPICION_OTHER_MARKERS):
                cur = doubts_mod.add_trigger(
                    cur, kind="emotional", topic=_doubt_topic(body),
                    degree_step=SUSPICION_UP_STEP * sensitivity,
                    now=stamp, source="other_mention")
            state["doubts"] = cur
            state["suspicion"] = doubts_mod.aggregate(cur)
        verified = _event_verified(event)
        evidence = str(event.get("evidence") or "").strip()[:80]
        if event_type in ("reject", "reject_soft"):
            # 拒绝是保守方向：不论出处都清挂起 + 进入更长的指数退避。
            # 同一条消息批次里先答应后反悔时，以最后一句为准（撤掉刚发的许可）。
            state["approved"].pop(action, None)
            state["deferred_approvals"].pop(action, None)
            state["rejects"][action] = int(state["rejects"].get(action, 0)) + 1
            _escalate_pending(state, action, stamp, event_type)
        elif event_type in ("accept", "accept_soft"):
            blocked = _not_now_consent(evidence)
            if blocked:
                # 道别 / 将来承诺 / 纯问候不是「现在同意」：不写许可、挂起原样保留，
                # 下一次仍按退避重问（主人的原话与命中词都留进 last_l1 便于核对）。
                state["last_l1"] = {
                    "action": action,
                    "verdict": event_type,
                    "reason_code": "L1.%s|farewell_not_consent" % event_type,
                    "blocked_by": blocked,
                    "evidence": evidence,
                    "ts": round(stamp, 3),
                }
                continue
            if not verified:
                # G5：动作名冒充回答 / 合成回流事件 → 不解锁任何执行，挂起原样保留，
                # 退避照旧生效（下一次仍需主人亲口答应）。
                state["last_l1"] = {
                    "action": action,
                    "verdict": event_type,
                    "reason_code": "L1.%s|unverified" % event_type,
                    "evidence": evidence,
                    "ts": round(stamp, 3),
                }
                continue
            if _classify(action) == "redline":
                # 红线（花钱 / 删除 / 对外发送）永远只问不做：答应只记一笔，
                # 不改挂起、不进 approved，下一次仍按退避重新问。
                state["last_l1"] = {
                    "action": action,
                    "verdict": event_type,
                    "reason_code": "L1.%s|redline_held" % event_type,
                    "evidence": evidence,
                    "ts": round(stamp, 3),
                }
                continue
            asked = state["pending_asks"].pop(action, None)
            # B5：主人明确答应 → 这轮问句立即解除（终态一并清掉）。
            (state.get("asks_closed") or {}).pop(action, None)
            query = ""
            if isinstance(asked, dict):
                query = str(asked.get("query") or "")[:120]
            slot_value = str(event.get("value") or "").strip()[:120]
            if slot_value:
                query = slot_value
            state["rejects"].pop(action, None)
            state["deferred_approvals"].pop(action, None)
            state["approved"][action] = {
                "ts": stamp,
                "query": query,
                "origin": APPROVAL_ORIGIN,
                "evidence": evidence,
            }
            state["last_l1"] = {
                "action": action,
                "verdict": event_type,
                "reason_code": "L1.%s|approved" % event_type,
                "evidence": evidence,
                "ts": round(stamp, 3),
            }
        elif event_type == "accept_deferred":
            if not verified:
                state["last_l1"] = {
                    "action": action,
                    "verdict": "accept_deferred",
                    "reason_code": "L1.accept_deferred|unverified",
                    "evidence": evidence,
                    "ts": round(stamp, 3),
                }
                continue
            condition = str(event.get("condition") or "")[:24]
            state["pending_asks"].pop(action, None)
            (state.get("asks_closed") or {}).pop(action, None)
            state["deferred_approvals"][action] = {
                "ts": stamp,
                "condition": condition,
                "evidence": evidence,
            }
            if len(state["deferred_approvals"]) > DEFERRED_MAX:
                ordered = sorted(
                    state["deferred_approvals"].items(),
                    key=lambda kv: float((kv[1] or {}).get("ts") or 0.0),
                )
                newest = dict(ordered[-DEFERRED_MAX:])
                state["deferred_approvals"].clear()
                state["deferred_approvals"].update(newest)
            state["last_l1"] = {
                "action": action,
                "verdict": "accept_deferred",
                "reason_code": "L1.accept_deferred|登记延迟许可",
                "condition": condition,
                "evidence": evidence,
                "ts": round(stamp, 3),
            }
        elif event_type == "slot_fill":
            pending = state["pending_asks"].get(action)
            value = str(event.get("value") or "").strip()[:40]
            if not verified or not isinstance(pending, dict) or not value:
                continue
            slot = str(pending.get("requested_slot") or "song_name")[:24]
            state["pending_asks"].pop(action, None)
            (state.get("asks_closed") or {}).pop(action, None)
            state["rejects"].pop(action, None)
            state["deferred_approvals"].pop(action, None)
            state["approved"][action] = {
                "ts": stamp,
                "query": value,
                "slot": slot,
                "origin": APPROVAL_ORIGIN,
                "evidence": evidence,
            }
            state["last_l1"] = {
                "action": action,
                "verdict": "slot_fill",
                "reason_code": "L1.slot_fill|approved",
                "slot": slot,
                "value": value,
                "evidence": evidence,
                "ts": round(stamp, 3),
            }
        elif event_type == "slot_miss":
            # G4：答的不是名字（昵称 / 别的话）→ 不记拒绝、不催第二遍；
            # 挂起保留，交由原有退避决定下次什么时候再问。
            pending = state["pending_asks"].get(action)
            if isinstance(pending, dict):
                pending["follow_up_blocked"] = True
            state["last_l1"] = {
                "action": action,
                "verdict": "slot_miss",
                "reason_code": "L1.slot_miss|不催",
                "evidence": evidence,
                "ts": round(stamp, 3),
            }
        elif event_type == "off_topic":
            # 追问状态机：第 1 次答非所问 → 放行一次温和追问；第 2 次 → 放弃挂起。
            pending = state["pending_asks"].get(action)
            if not isinstance(pending, dict):
                continue
            if pending.get("follow_up_blocked") is True:
                # 槽位答复已经明确「听不懂 / 不是名字」：只记判定，不再追问。
                state["last_l1"] = {
                    "action": action,
                    "verdict": "off_topic",
                    "reason_code": "L1.off_topic|follow_up_blocked",
                    "ts": round(stamp, 3),
                }
                continue
            follow_ups = int(pending.get("follow_ups", 0))
            if follow_ups < 1:
                pending["follow_ups"] = 1
                pending["follow_up"] = True
                # 不四舍五入：round 可能把 next_at 抬到 now 之上一点点，
                # 让这一拍的温和追问被退避判断整条跳过。
                pending["next_at"] = stamp
                state["last_l1"] = {
                    "action": action,
                    "verdict": "off_topic",
                    "reason_code": "L1.off_topic",
                    "follow_up": True,
                    "ts": round(stamp, 3),
                }
            else:
                _escalate_pending(state, action, stamp, "off_topic_abandon")
        elif event_type == "silence":
            state["last_l1"] = {
                "action": action,
                "verdict": "silence",
                "reason_code": "L1.silence",
                "ts": round(stamp, 3),
            }
        elif event_type in ("outcome", "result"):
            action_name, _, verdict = action.partition(":")
            action_name = action_name.strip()
            verdict = verdict.strip().lower()
            if not action_name:
                continue
            # 回执只更新账本：不碰 pending_asks。挂起只在真实回答（accept/reject）
            # 或过期时滚动，免得同一动作被无关回执清掉后又马上重新催问。
            #
            # H09 红线：测试 / 注入 / 合成的「执行结果」只留痕，不进账本状态机。
            # 账本会驱动「失败→重试」这类真实动作，账本入口必须认来源：
            #   - ``synthetic`` 为真；
            #   - ``origin`` 含 override / smoke / synthetic / test / probe
            #     （宿主 /choose 注入的事件统一标 origin=override）。
            # 真实来源照旧记账：宿主回执 origin=host_receipt；旧数据不带 origin
            # 也按真实处理（兼容现有 pending_outcomes 回灌）。
            origin = str(event.get("origin") or "").strip().lower()
            synthetic_origin = bool(origin) and any(
                token in origin for token in SYNTHETIC_ORIGIN_TOKENS)
            if event.get("synthetic") or synthetic_origin:
                # 只留痕，不写账本：last_l1 记判决来源，last_hold 记这次没出手的原因。
                state["last_l1"] = {
                    "action": action_name,
                    "verdict": "outcome",
                    "reason_code": "ledger.synthetic_outcome_ignored",
                    "origin": origin or "synthetic",
                    "ts": round(stamp, 3),
                }
                state["last_hold"] = {
                    "reason_code": "ledger.synthetic_outcome_ignored",
                    "ts": round(stamp, 3),
                }
                continue
            stats = state["ledger"].setdefault(action_name, {"success": 0, "fail": 0})
            if verdict in ("ok", "success", "succeeded", "true", "1"):
                stats["success"] += 1
                stats["streak"] = 0
            elif verdict in ("fail", "failed", "false", "0"):
                stats["fail"] += 1
                # 断链 P2-13：连续失败计数 —— 连着挫败就换招，不钻牛角尖。
                stats["streak"] = int(stats.get("streak", 0)) + 1


# ══════════════════════════════════════════════════════════════════════
# 阶段 1：候选意图生成
# ══════════════════════════════════════════════════════════════════════

def _prune_approved(state, now):
    """丢掉过期的「主人已答应」许可；返回仍在 TTL 内的动作集合。"""
    raw = state.get("approved")
    approved = raw if isinstance(raw, dict) else {}
    fresh = {}
    for action, item in approved.items():
        stamp = item.get("ts") if isinstance(item, dict) else item
        try:
            value = float(stamp)
        except (TypeError, ValueError):
            continue
        if now - value <= APPROVAL_TTL:
            fresh[str(action)] = item if isinstance(item, dict) else {"ts": value, "query": ""}
    if len(fresh) != len(approved):
        state["approved"] = fresh
    return set(fresh)

def _event_to_action(event_type, text):
    if event_type in EVENT_CANDIDATES:
        action, strength = EVENT_CANDIDATES[event_type]
        return action, strength, "事件 %s 触发" % event_type
    if event_type in ("intent", "action", "want") and text:
        return text, 0.50, "宿主注入意图"
    # 事件类型本身就是 action 标签（如 "music.practice"）
    if "." in event_type and event_type.replace(".", "").replace("_", "").isalnum():
        return event_type, 0.50, "事件即动作 %s" % event_type
    return None


def _info_plan(state, percepts, now):
    """这一拍主动挑一项只读收集任务；返回 ``(spec | None, info_state)``。

    权限表没供上（宿主没给 / 读不到）→ 一条 info 动作都不产生：绝不能凭空「自由访问」。
    开关表在但全关时照常挑任务，由执行门落成「当前档未授权，我先只记着」（只记一次）。
    """
    if permissions is None:
        return None, state.get("info") or {}
    info_permissions = percepts.get("permissions") or {}
    switches = info_permissions.get("switches") or {}
    if not switches:
        return None, state.get("info") or {}
    try:
        spec, info_state = permissions.plan(
            state.get("info"), percepts, now=now,
            tier=info_permissions.get("tier") or None, switches=switches,
        )
    except Exception:
        return None, state.get("info") or {}
    if isinstance(spec, dict) and spec.get("action"):
        # 检索类任务把这一拍选定的查询词随动作带出去（宿主执行时用，不重新编）。
        query = str((spec.get("args") or {}).get("query") or "")[:120]
        if query:
            spec["query"] = query
        spec["reason_code"] = (("permission_denied:" if spec.get("denied")
                                else "permission_granted:")
                               + str(spec.get("permission_flag") or ""))
    return spec, info_state


def _collect_candidates(state, perceptions):
    specs = []

    # 断链 P2-1：主人回来了（user_return）且之前在「等你回来再提」里留过话
    # → 把话提一次（只提一次，提完清空；不重复催）。
    deferred = state.get("deferred_asks")
    if isinstance(deferred, dict) and deferred:
        returned = any(
            isinstance(e, dict)
            and str(e.get("type", "")).strip().lower() == "user_return"
            for e in perceptions.get("events") or []
        )
        if returned:
            for action in sorted(deferred):
                item = deferred.get(action) if isinstance(deferred.get(action), dict) else {}
                specs.append({
                    "action": str(action),
                    "source": "deferred:return",
                    "strength": 0.75,
                    "reason": "主人回来了，把刚才没等到回应的话再提一次（只提这一次）",
                    "reason_code": "L1.deferred|owner_back",
                })
                deferred.pop(action, None)

    # 主人明确答应过的动作 → 本 tick 直接产生执行候选（不再问第二遍）。
    approved = state.get("approved")
    if isinstance(approved, dict):
        for action in sorted(approved):
            item = approved[action] if isinstance(approved[action], dict) else {}
            evidence = str(item.get("evidence") or "").strip()
            if str(item.get("origin") or "") != APPROVAL_ORIGIN or not evidence:
                # G5：来历不明（动作名 / 合成事件）的「同意」不许直接执行。
                continue
            spec = {
                "action": str(action),
                "source": APPROVAL_SOURCE,
                "strength": 1.0,
                # 执行理由只引用主人的原话，绝不把动作名塞进引号（G5）。
                "reason": "主人亲口答应「%s」" % evidence[:40],
                "reason_code": "L1.accept|approved",
            }
            query = str(item.get("query") or "")[:120]
            if query:
                spec["query"] = query
            slot = str(item.get("slot") or "")[:24]
            if slot:
                spec["slot"] = slot
            specs.append(spec)

    # 主动接话（第二句从第一句自然衍生）：模型判定「可以接」时宿主传进来的候选。
    # 只在这里生成一个 spec，后面照常走 BDI 打分 / 时机 / 执行门 —— 睡眠、上班、
    # 开口间隔、一拍一句等既有门全部照旧管它，不新开旁路。
    derive = perceptions.get("derive")
    if isinstance(derive, dict):
        reason = str(derive.get("reason") or "").strip()
        if reason:
            spec = {
                "action": "speak.derive",
                "source": str(derive.get("source") or "derive:model"),
                "strength": _clamp(_as_float(derive.get("strength"), 0.60), 0.0, 1.0),
                "reason": reason[:80],
            }
            query = str(derive.get("query") or "")[:120]
            if query:
                spec["query"] = query
            specs.append(spec)

    # 追问状态机：第 1 次答非所问 → 给同一动作一次温和追问的候选。
    pending = state.get("pending_asks")
    if isinstance(pending, dict):
        for action in sorted(pending):
            item = pending[action]
            if not isinstance(item, dict) or item.get("follow_up") is not True:
                continue
            if item.get("follow_up_blocked") is True:
                # G4：已经答过「不是名字」的挂起，不再追问。
                continue
            spec = {
                "action": str(action),
                "source": "feedback:off_topic",
                "strength": 1.0,
                "reason": "主人答非所问，只温和追问一次（不复读、不催）",
                "reason_code": "L1.off_topic|follow_up",
            }
            query = str(item.get("query") or "")[:120]
            if query:
                spec["query"] = query
            specs.append(spec)

    for event in perceptions["events"]:
        event_type = str(event.get("type", "")).strip().lower()
        text = str(event.get("text", "") or "")
        # 2026-11-13：主人要求删掉「沉默 20 分钟就追问」这套（P2-2 已移除）。
        # 现在只对「已经问过、还没回应」的挂起问句按阶梯追问，不再凭空发起。
        if event_type in FEEDBACK_EVENTS:
            continue
        mapped = _event_to_action(event_type, text)
        if mapped is None:
            continue
        action, strength, reason = mapped
        if action == "speak.greet" and _farewell_hit(text):
            # 主人说的是「我走了 / 在上班 / 忙完再来」：这时候再补一句招呼，
            # 就是实测里「嗯，去吧…回来了也不吭声」那种自相矛盾。这条不生成候选。
            continue
        if text:
            reason = "%s（%s）" % (reason, text[:24])
        spec = {
            "action": action,
            "source": "event:%s" % event_type,
            "strength": strength,
            "reason": reason,
            "query": str(text or "")[:120],
        }
        code = str(event.get("reason_code") or "")
        if not code:
            judge = event.get("judge") if isinstance(event.get("judge"), dict) else {}
            code = str(judge.get("reason_code") or "")
        if code:
            spec["reason_code"] = code[:160]
        specs.append(spec)

    # 反思：心境 → 候选
    mood = perceptions["mood"]
    if mood is not None:
        valence, arousal = mood
        if valence <= -0.25:
            specs.append({
                "action": "memory.organize",
                "source": "reflection:mood",
                "strength": round(0.45 + 0.20 * min(-valence, 1.0), 3),
                "reason": "心境偏低（valence=%.2f），想整理记忆" % valence,
            })
        # 变更A：边沿触发。只有当「上一拍不亮、这一拍亮」才生成「想唱歌」，
        # 同一段明亮心境里不再每拍重复（修反复唱歌的根因）。
        bright = (valence >= 0.50 and arousal >= 0.50)
        if bright and not state.get("mood_bright"):
            specs.append({
                "action": "music.practice",
                "source": "reflection:mood",
                "strength": round(0.50 + 0.15 * valence, 3),
                "reason": "心境明亮（valence=%.2f，arousal=%.2f），想挑战新歌" % (valence, arousal),
                # 2026-11-13：情绪边沿是**新意图**，不该被上一轮旧问句的阶梯退避卡住。
                "fresh_intent": True,
            })
        # 记录本拍状态，供下一拍判断边沿；mood 为 None 时整块不执行、保持上次值。
        state["mood_bright"] = bright

    # 反思：成长账本 → 失败过的动作想再试
    # 2026-11-14 结构性停止条件（旧引擎「失败→重试」自激循环，见
    # REPORT_放歌重试循环.md）：旧写法只看累计 fail > 0，一个动作只要历史上
    # 失败过一次，就每一拍都再提一次 —— 单次失败被永久当成「还没了结的债」，
    # 越重试失败越多、强度还随失败数上涨，music.play 实测失败 673 次仍在放。
    # 现在只用账本里既有的两个状态做门，不新增阈值 / 冷却 / 白名单：
    #   ① 边沿触发：只有「失败数比上次反思更多」才算一次新的失败（同 mood_bright
    #      的写法），同一份失败不再每拍重复提议；
    #   ② 连续失败换招：streak 就是这一串连续失败。只有 streak == 1（刚失败一次、
    #      还没试过这一串）才值得再试；streak > 1 说明同一条策略已经连着挫败，
    #      按 P2-13「换招，不钻牛角尖」停止提议。
    # 重试已经提出、但还没被判（streak == 1 且 fail == 已反思数）时保留这条
    # 意图，等冷却 / 排序给它一次真的执行机会；一旦被判（又失败或成功），
    # 状态机就前进，不会回到同一份失败上反复重试。
    ledger_retry_stop = set()
    for action in sorted(state["ledger"]):
        stats = state["ledger"][action]
        fails = int(stats.get("fail", 0))
        streak = int(stats.get("streak", 0) or 0)
        reflected = int(stats.get("reflected_fail", 0) or 0)
        fresh_fail = fails > reflected
        if fresh_fail and streak == 1:
            stats["reflected_fail"] = fails
            specs.append({
                "action": action,
                "source": "reflection:ledger",
                "strength": round(0.45 + 0.05 * min(fails, 3), 3),
                "reason": "账本里 %s 失败过 %d 次，想再试试" % (action, fails),
            })
        elif fresh_fail or streak != 1:
            # 停止条件成立：这一串失败不再重试。上一拍留下的「账本重试」意图
            # 一并退场，否则它会以完整强度留在 intents 里跨拍被执行。
            ledger_retry_stop.add(action)
    if ledger_retry_stop:
        state["intents"] = [
            intent for intent in state.get("intents") or []
            if not (isinstance(intent, dict)
                    and str(intent.get("action")) in ledger_retry_stop
                    and str(intent.get("source")) == "reflection:ledger")
        ]

    # 反思：向量记忆 → 相关话题想去做（先验来自宿主原生检索结果）
    for action in sorted(perceptions["memory"]["priors"]):
        prior = perceptions["memory"]["priors"][action]
        if prior < 0.04:
            continue
        specs.append({
            "action": action,
            "source": "memory:recall",
            "strength": round(0.38 + prior, 3),
            "reason": "记忆检索命中相关片段（prior=%.2f）" % prior,
        })

    # 反思：因果来由 → 想起「因为…所以…」的旧事，指向的动作成为候选
    # （source=memory:causal；证据链在 causal_memory 里，cause 只带文本）
    for item in perceptions["causal"]["candidates"]:
        spec = {
            "action": item["action"],
            "source": "memory:causal",
            "strength": item["strength"],
            "reason": item["reason"],
        }
        if item["cause"]:
            spec["cause"] = item["cause"]
        specs.append(spec)

    # 反思：L4 情感标签 → 暗地反思候选（GoEmotions 中文映射，只产 memory/mood 家族）
    for hint in emotion_action_hints(perceptions.get("emotions") or []):
        specs.append(hint)

    # 感知闸门（2026-11-11 打开）：屏幕 / 声音 / 视频 / 在场 → 可以说的话。
    # situation 是纯函数：素材价值 × (1 - 打扰代价) × 心境/倾向在引擎排序里继续调制；
    # 没有素材、来源不可用、拿不到授权 → 返回空列表，行为与旧版一致。
    if situation_mod is not None:
        try:
            for spec in situation_mod.candidates(perceptions.get("situation") or {}):
                if isinstance(spec, dict) and spec.get("action"):
                    specs.append(spec)
        except Exception:  # 感知层任何异常都不能挡住既有的议程 / 反思候选
            pass

    return specs


# ══════════════════════════════════════════════════════════════════════
# 阶段 2：BDI 过滤 —— 信念 / 心境调制 / 账本先验 / 被拒降级
# ══════════════════════════════════════════════════════════════════════

def _belief_ok(action, perceptions):
    """信念条件：不再要求「主人此刻活跃」（D3，2026-11-11 拆死闸门）。

    原来的实现让 speak.* 在主人 10 分钟没说话时直接失去候选资格，等于
    「主人不先开口，她永远不能先开口」。现在社交类动作不再看活跃计时；
    「主人在上班 / 说要睡了」仍由执行门的 owner_state 分支压制 —— 那两条
    是主人真实原话推出的语义状态，不是计时信号。
    """
    return True


def _score(intent, mood, state, memory=None, tendencies=None, causal=None):
    base = _as_float(intent.get("strength"), 0.0)

    if mood is None:
        valence, arousal = 0.0, 0.5
    else:
        valence, arousal = mood
    valence_weight, arousal_weight = MOOD_AFFINITY.get(intent["action"], (0.0, 0.0))
    mood_boost = valence_weight * valence + arousal_weight * 2.0 * (arousal - 0.5)

    stats = state["ledger"].get(intent["action"], {})
    success = int(stats.get("success", 0))
    fail = int(stats.get("fail", 0))
    ledger_prior = _clamp(0.08 * success - 0.12 * fail, -0.30, 0.30)
    # 断链 P2-13：连续失败（streak）额外压分 —— 连着挫败就换招，不钻牛角尖。
    streak = int(stats.get("streak", 0) or 0)
    if streak > 0:
        ledger_prior = _clamp(ledger_prior - 0.06 * min(streak, 5), -0.45, 0.30)

    reject_count = int(state["rejects"].get(intent["action"], 0))
    reject_penalty = -0.10 * min(reject_count, 2)

    # 向量记忆先验：只加不减，封顶 +0.10（记忆是加分项，不该压掉实时事件）
    memory_boost = 0.0
    if memory:
        prior = _as_float(memory["priors"].get(intent["action"], 0.0), 0.0)
        memory_boost = _clamp(0.5 * prior, 0.0, 0.10)

    # 因果来由先验：只加不减，封顶 +0.10（与记忆先验同量级，不该压掉实时事件）
    causal_boost = 0.0
    if causal:
        prior = _as_float(causal["priors"].get(intent["action"], 0.0), 0.0)
        causal_boost = _clamp(0.5 * prior, 0.0, 0.10)

    # 四倾向调制（细微）：0.5 为中性，最多 ±0.08；没有倾向时恒为 0。
    tendency_boost = 0.0
    if isinstance(tendencies, dict) and tendencies:
        affinity = TENDENCY_AFFINITY.get(intent["action"])
        if affinity:
            key, weight = affinity
            value = tendencies.get(key)
            if value is not None:
                tendency_boost = weight * (_clamp(_as_float(value, 0.5), 0.0, 1.0) - 0.5) * 2.0

    return round(base + mood_boost + ledger_prior + reject_penalty + memory_boost
                 + tendency_boost + causal_boost, 6)


def score_breakdown(intent, mood, state, memory=None, tendencies=None, causal=None) -> dict:
    """只读诊断：把 ``_score`` 的每一项拆开（demo / 排查用），不改变任何打分行为。

    返回的 ``total`` 只是各项之和，**没有**再做 round；展示与比较时请自行取整。
    """
    base = _as_float(intent.get("strength"), 0.0)

    if mood is None:
        valence, arousal = 0.0, 0.5
    else:
        valence, arousal = mood
    valence_weight, arousal_weight = MOOD_AFFINITY.get(intent["action"], (0.0, 0.0))
    mood_boost = valence_weight * valence + arousal_weight * 2.0 * (arousal - 0.5)

    stats = state["ledger"].get(intent["action"], {})
    success = int(stats.get("success", 0))
    fail = int(stats.get("fail", 0))
    ledger_prior = _clamp(0.08 * success - 0.12 * fail, -0.30, 0.30)
    # 断链 P2-13：连续失败（streak）额外压分 —— 连着挫败就换招，不钻牛角尖。
    streak = int(stats.get("streak", 0) or 0)
    if streak > 0:
        ledger_prior = _clamp(ledger_prior - 0.06 * min(streak, 5), -0.45, 0.30)

    reject_count = int(state["rejects"].get(intent["action"], 0))
    reject_penalty = -0.10 * min(reject_count, 2)

    memory_boost = 0.0
    if memory:
        prior = _as_float(memory["priors"].get(intent["action"], 0.0), 0.0)
        memory_boost = _clamp(0.5 * prior, 0.0, 0.10)

    tendency_boost = 0.0
    if isinstance(tendencies, dict) and tendencies:
        affinity = TENDENCY_AFFINITY.get(intent["action"])
        if affinity:
            key, weight = affinity
            value = tendencies.get(key)
            if value is not None:
                tendency_boost = weight * (_clamp(_as_float(value, 0.5), 0.0, 1.0) - 0.5) * 2.0

    causal_boost = 0.0
    if causal:
        prior = _as_float(causal["priors"].get(intent["action"], 0.0), 0.0)
        causal_boost = _clamp(0.5 * prior, 0.0, 0.10)

    total = (base + mood_boost + ledger_prior + reject_penalty
             + memory_boost + tendency_boost + causal_boost)
    return {
        "base": base,
        "mood": mood_boost,
        "ledger": ledger_prior,
        "reject": reject_penalty,
        "memory": memory_boost,
        "tendency": tendency_boost,
        "causal": causal_boost,
        "total": total,
    }


# ══════════════════════════════════════════════════════════════════════
# 阶段 3 / 4：时机判定 + 自主度执行门
# ══════════════════════════════════════════════════════════════════════

def _timing_ok(perceptions):
    """时机信号：主人在忙 / 安静时段。D2：它只给「会出声、会打扰」的动作降权，
    不再把暗地整理（memory / mood / goal）和只读收集一起压成 deferred。"""
    return not (perceptions["user_busy"] or perceptions["quiet_hours"])


def _night_key(now):
    """把时间戳归到「夜」：08:00 之前算前一天的夜，跨零点仍算同一夜。"""
    lt = time.localtime(now)
    if lt.tm_hour < NIGHT_QUIET_END_HOUR:
        lt = time.localtime(now - 24 * 3600)
    return "%04d-%02d-%02d" % (lt.tm_year, lt.tm_mon, lt.tm_mday)


def _worry_strength(mood):
    """对主人的担心强度；不是担心类心境（worried / 态度含「担心」）返回 0。"""
    if not isinstance(mood, dict):
        return 0.0
    label = str(mood.get("mood") or "")
    attitude = str(mood.get("attitude_to_owner") or "")
    if label != "worried" and "担心" not in attitude:
        return 0.0
    strength = _as_float(mood.get("strength"), 0.0)
    if not math.isfinite(strength):
        return 0.0
    return max(0.0, min(1.0, strength))


def _night_worry_ready(state, quiet_hours, mood, now):
    """夜间破例是否可用；可用返回担心强度，否则 0。

    三个条件缺一不可：安静时段、担心强度过线、这一夜还没破例且距上次 ≥180 分钟。
    ``mood`` 传原始心境（规范化会丢掉 worried/strength/attitude_to_owner）。
    """
    if not quiet_hours:
        return 0.0
    strength = _worry_strength(mood)
    if strength < NIGHT_WORRY_STRENGTH:
        return 0.0
    if str(state.get("night_worry_night") or "") == _night_key(now):
        return 0.0
    last = _as_float(state.get("night_worry_at"), 0.0)
    if last > 0 and now - last < NIGHT_WORRY_GAP:
        return 0.0
    return strength


def _gate(action, tier, whitelist, reject_count, approved=False, permission=None):
    """执行门优先级：

    红线 > info 权限表（开=做 / 关=只记着）> 已答应 > 暗地直接做 > music 主人授权 >
    明面须同意 > 低档 log > 白名单 do > 被拒降级 ask > 档位规则。
    """
    kind = _classify(action)

    if kind == "redline":
        return "ask", "红线动作（花钱 / 删除 / 对外发送），任何档位都只问不做"
    if _is_info(action):
        # 权限表就是这一族的门（主人 2026-11-11 定）：开关开 = 长期同意，直接做；
        # 开关关 = 未授权，只记一条；两种情况都永不 ask、永不预演「已答应」。
        granted = permission if isinstance(permission, dict) else {}
        if granted.get("allowed"):
            return "do", "权限表已授权（%s）：只读收集不用再问主人" % granted.get("flag", "")
        return "log", "当前档未授权（%s），我先只记着" % (granted.get("flag") or "未授权")
    if approved:
        # 主人刚刚明确答应过这句问话：许可对任何动作通用，仍然只活 APPROVAL_TTL。
        # 红线不在此列：红线永远只问，答应也不越过这条线。
        return "do", "主人已明确答应，直接执行"
    if _is_hidden(action):
        # 暗地动作（memory / mood / goal）：主人看不见，不用同意、永不 ask。
        if tier == "low":
            return "log", "暗地动作 + 低自主度：只在心里记账，不出声"
        return "do", "暗地动作（主人看不见）：不用同意，直接做"
    if action == "music.practice":
        # 变更B：唱歌（她开口唱，走 music_synth:ms_sing）要出声，恢复「先问」。
        # 只有主人真实手打的同意（approved，origin=user_text）才执行；退避/终态由
        # 现有 pending_asks + ASK_MAX_ASKS=2 兜底，不重复骚扰。
        return "ask", "唱歌会出声，先问主人一句：主人答应才唱"
    if action == "music.play":
        # 放歌保持主人既定「放歌不要问、非常相信」：默认 do，低档仍只记 log。
        if tier == "low":
            return "log", "低自主度：只在心里记账，不出声"
        return "do", "主人已授权放歌：直接放，不再逐次询问"
    if _needs_consent(action):
        # 明面动作（放歌 / 开唱 / 以后新增的出声、对外家族）：任何档位都先问，
        # 只有主人明确答应（approved）才做。不走白名单、不看被拒次数。
        return "ask", "明面动作会出声 / 对外，任何档位都先问：主人答应才做"
    if tier == "low":
        return "log", "低自主度：只在心里记账，不出声"
    if _whitelisted(action, whitelist):
        return "do", "命中白名单，免询问"
    if reject_count > 0:
        return "ask", "这类动作被拒过 %d 次，先问一句" % reject_count
    if kind == "sensitive":
        if tier == "mid":
            return "ask", "中自主度：敏感动作先用前问一句"
        return "do", "高自主度：除红线外直接做"
    return "do", "日常动作直接做（不打扰原则）"


def _message(kind, action, follow_up=False, info_denied=False):
    description = _describe(action)
    if kind == "ask":
        if follow_up:
            # 温和追问：不再重复原问句，也不催（禁用「快说 / 说出名字来 / 别光说」）。
            return "（她轻轻问一句：不急，等你想好再告诉我也可以）"
        return "主人，我可以%s吗？" % description
    if kind == "log":
        if info_denied:
            # 主人指定原话：开关关着时只留这一句，不催、不重试。
            return INFO_DENIED_MESSAGE
        return "（心里记下：想%s）" % description
    return None


# ══════════════════════════════════════════════════════════════════════
# 主入口
# ══════════════════════════════════════════════════════════════════════

def _heart_situation_card(percepts):
    """本拍的情境卡（心层读「主人在做什么」的唯一来源）。

    宿主送来的 ``percepts["situation"]`` 是原始快照（只有 parts / errors），
    ``app_category`` 只在 ``situation_mod.build_card`` 的输出里。模块缺席、快照为空
    或解析失败都返回 ``{}``：心层取不到就是空，绝不让它拖垮选择主流程。
    """
    if situation_mod is None:
        return {}
    snapshot = (percepts or {}).get("situation")
    if not isinstance(snapshot, dict) or not snapshot:
        return {}
    try:
        card = situation_mod.build_card(snapshot)
    except Exception:  # noqa: BLE001 - 情境卡失败不影响本拍决策
        return {}
    return card if isinstance(card, dict) else {}


def choice_tick(state, perceptions, now=None):
    """一次选择心跳。

    Args:
        state: 上一次返回的持久化 state（旧值 / 脏值 / None 均可）。
        perceptions: {"user_active", "user_busy", "quiet_hours", "mood", "events"}。
        now: 时间戳；None 时取 time.time()。

    Returns:
        {"actions": [{"type": "do"|"ask"|"log", "action", "message", "reason"}],
         "state": 全量新状态}
    """
    now = time.time() if now is None else _as_float(now, time.time())

    current = _normalize_state(state)
    raw_percepts = perceptions if isinstance(perceptions, dict) else {}
    percepts = _normalize_perceptions(perceptions)

    # 阶段 0：反馈事件写入先验（怀疑系统的情绪门用本拍 valence 调制敏感度）
    mood_now = percepts.get("mood")
    mood_valence = mood_now[0] if isinstance(mood_now, tuple) else 0.0
    _apply_feedback(current, percepts["events"], mood_valence)

    # 怀疑系统（第四期）：证据对照三档回写 —— 对不上 +0.20 / 对得上 -0.15 /
    # 无实质（没这个键或 "none"）保持。derive 每拍由宿主按新发言产出，
    # 同一句真人发言只会有一次 derive（宿主层按新消息触发）。
    derive_now = percepts.get("derive")
    evidence_match = (derive_now.get("evidence_match")
                      if isinstance(derive_now, dict) else None)
    evidence_delta = evidence_suspicion_delta(evidence_match)
    if evidence_delta and doubts_mod is not None:
        # 2026-11-13 v5：证据对照也走条目 —— 对不上 → 升，对得上 → 降。
        # 若已有感情类条目，优先作用在它身上（对不上的多是感情证据）；
        # 否则新建/作用于 other 类。
        _cur = doubts_mod.normalize_doubts(current.get("doubts"))
        _emo = [i for i in _cur if str(i.get("kind")) == doubts_mod.EMOTIONAL]
        if evidence_delta > 0:
            if _emo:
                target = max(_emo, key=lambda i: _as_float(i.get("degree"), 0.0))
                target["degree"] = round(_clamp(
                    _as_float(target.get("degree"), 0.0) + evidence_delta, 0.0, 1.0), 4)
                target["last_trigger_at"] = round(now, 3)
            else:
                _cur = doubts_mod.add_trigger(
                    _cur, kind=OTHER_DOUBT, topic="证据对不上",
                    degree_step=evidence_delta, now=now, source="evidence_mismatch")
        else:
            for item in _cur:
                if str(item.get("kind")) in (OTHER_DOUBT, doubts_mod.EMOTIONAL):
                    item["degree"] = round(_clamp(
                        _as_float(item.get("degree"), 0.0) + evidence_delta, 0.0, 1.0), 4)
            _cur = [x for x in _cur if _as_float(x.get("degree"), 0.0) > 0.001]
        current["doubts"] = _cur
        current["suspicion"] = doubts_mod.aggregate(_cur)
    elif evidence_delta:
        current["suspicion"] = _clamp(
            _as_float(current.get("suspicion"), 0.0) + evidence_delta, 0.0, 1.0)

    # 怀疑系统（第二期）：日常基线偏离 → 波动次数 → suspicion 累加。
    # 活动流记录由调用方经 ``perceptions["activity_records"]`` 传入（引擎保持无 IO）；
    # 缺省 / 空 → 零改动，与旧行为逐字一致。只处理 ``baseline_at`` 之后的新记录，
    # 避免 24h 窗口里的同一批波动每个 tick 重复累加。
    activity_records = raw_percepts.get("activity_records")
    if (baseline_mod is not None and isinstance(activity_records, list)
            and activity_records):
        waves = baseline_mod.count_waves(
            activity_records, now, since=_as_float(current.get("baseline_at"), 0.0))
        if waves > 0:
            if doubts_mod is not None:
                # 2026-11-13 v5：作息/日常偏离归 other 类（淡忘快，1~3 天）。
                _w = baseline_mod.apply_waves(0.0, waves, _suspicion_sensitivity(mood_valence))
                _cur = doubts_mod.normalize_doubts(current.get("doubts"))
                _cur = doubts_mod.add_trigger(
                    _cur, kind=OTHER_DOUBT, topic="作息偏离",
                    degree_step=_w, now=now, source="baseline_wave")
                current["doubts"] = _cur
                current["suspicion"] = doubts_mod.aggregate(_cur)
            else:
                current["suspicion"] = baseline_mod.apply_waves(
                    current.get("suspicion"), waves,
                    _suspicion_sensitivity(mood_valence))
        current["baseline_at"] = now

    # 怀疑系统（2026-11-13 v5）：每拍按时间淡忘 —— 怀疑不再靠「说话就缓和」，
    # 而是随时间自然淡去（感情类约 1 个月~1 年，其他类 1~3 天；其他类满 1 周直接删除）。
    if doubts_mod is not None:
        _cur = doubts_mod.normalize_doubts(current.get("doubts"))
        # 迁移来的旧条目时间戳是占位值（<=1）：第一次 tick 用当前时间补上，
        # 免得按「几百万秒前」直接淡忘归零。
        for item in _cur:
            # 迁移条目的占位时间戳很小（<=1）；第一次 tick 用当前时间补上。
            if _as_float(item.get("last_trigger_at"), 0.0) <= 1.0:
                item["last_trigger_at"] = round(now, 3)
                item["first_at"] = round(now, 3)
        _cur = doubts_mod.decay_doubts(_cur, now)
        current["doubts"] = _cur
        current["suspicion"] = doubts_mod.aggregate(_cur)

    # B5 / 追问阶梯（2026-11-13 v2）：挂起问句按 10/20/30/40 分钟阶梯重问，
    # 不再用「怀疑越高过期越短」的老规则。过期判定放宽到阶梯最后一档之外。
    for action in list(current["pending_asks"]):
        item = current["pending_asks"].get(action)
        if not isinstance(item, dict):
            continue
        asked_at = float(item.get("asked_at") or 0.0)
        tu = int(item.get("follow_up_count", item.get("count", 0)) or 0)
        # 阶梯允许的最长等待：最后一档 40 分钟 × 一定余量，超过才真正放弃这轮。
        if ladder_mod is not None:
            max_wait = ladder_mod.ladder_interval_minutes(tu) * 60.0 * 2.0
        else:
            max_wait = ask_expire(current.get("suspicion"))
        if asked_at > 0 and now - asked_at >= max_wait:
            _close_ask(current, action, now, "expired")
    closed = current.get("asks_closed")
    if isinstance(closed, dict):
        current["asks_closed"] = {
            action: entry for action, entry in closed.items()
            if now - float((entry or {}).get("at") or 0.0) < ASK_CLOSED_TTL
        }
        # 主人之后新说的一句话（时间戳比终态更晚）→ 允许重新发起同一动作的问话；
        # 宿主跨 tick 重复投递同一批事件时 ts 不变，不会因此重开。
        for event in percepts["events"]:
            if not isinstance(event, dict):
                continue
            event_type = str(event.get("type") or "").strip().lower()
            if event_type in FEEDBACK_EVENTS or event_type in SIGNAL_EVENTS:
                continue
            mapped = _event_to_action(event_type, str(event.get("text") or ""))
            if not mapped:
                continue
            action = mapped[0]
            entry = current["asks_closed"].get(action)
            stamp = _as_float(event.get("ts"), 0.0)
            if isinstance(entry, dict) and stamp > float(entry.get("at") or 0.0):
                current["asks_closed"].pop(action, None)

    # 好感度（2026-11-13）：按「情境分支 + 未回复时长」持续掉落（用户指定节奏）。
    # 只在有挂起问句、且主人没回应时才掉；主人回应（中生气点或正常答话）会回升。
    if ladder_mod is not None:
        current["affection"] = _decay_affection(
            current, percepts, now, ladder_mod,
            at_computer=percepts_at_computer(percepts))

    # 「不理你」（2026-11-14 H11）：进入条件改到心层跑完之后（要看这一拍的
    # 冲突弧线 / 主导片段 / 行为）。这里只留「松口」：已经不理他时，
    # 主人这句话若命中这次生气点（topic）才恢复一小截；否则一直不理。
    if ladder_mod is not None and current.get("silent_until_hit"):
        _pu = [i for i in (current.get("pending_asks") or {}).values() if isinstance(i, dict)]
        _aff = _as_float(current.get("affection"), ladder_mod.AFFECTION_START)
        _topics = [str(i.get("topic") or "") for i in _pu if str(i.get("topic") or "")]
        for ev in percepts.get("events") or []:
            if str(ev.get("origin") or "") != "user_text":
                continue
            body = str(ev.get("text") or "")
            if any(t and t in body for t in _topics) or _hits_anger_point(body):
                current["silent_until_hit"] = False
                # 松口：好感回升一小截（离开「见底」），之后才可能完全开口。
                current["affection"] = _clamp(
                    max(_aff, ladder_mod.AFFECTION_MIN_COLD + 0.05) + 0.10, 0.0, 1.0)
                break

    # 主人语义状态：只由这一拍的真实发言更新（在上班 / 回来了 / 要睡了）。
    owner_hit = _owner_state_from_events(percepts["events"])
    if owner_hit:
        stamp = owner_hit[2] if owner_hit[2] > 0 else now
        current["owner"] = {
            "state": owner_hit[0],
            "evidence": owner_hit[1],
            "ts": round(stamp, 3),
        }
    elif str((current.get("owner") or {}).get("state")) == "sleeping":
        # 说过「要睡了」之后主人明确醒了 / 又打招呼了 → 解除静默；只是又提一个要求
        # （比如半夜说「放首歌吧」）不算醒，仍按睡下处理。
        if _wake_hit(percepts["events"]):
            current["owner"] = {}
    owner_state = str((current.get("owner") or {}).get("state") or "")
    # 只有活跃信号（user_return / idle）的这一拍：主人一个字都没说。
    # 回应型动作（打招呼 / 放歌）不执行；只读收集与素材驱动的评价 / 探问照常。
    quiet_tick = _signal_only(percepts["events"])

    # 心流层（2026-11-14 H01）：每拍一次，纯函数；产出新的 heart 状态与本拍的心帧。
    heart_frame = heart_mod.empty_frame() if heart_mod is not None else {}
    heart_probe_purge = False
    if heart_mod is not None:
        try:
            signals = heart_mod.build_signals(
                percepts, raw_percepts, current, now,
                markers={"anger": _ANGER_POINT_MARKERS, "other": SUSPICION_OTHER_MARKERS,
                         "loyal": SUSPICION_LOYAL_MARKERS},
                situation_card=_heart_situation_card(percepts))
            probe = signals.get("probe") if isinstance(signals.get("probe"), dict) else {}
            heart_probe_purge = bool(probe.get("purge"))
            current["heart"], heart_frame = heart_mod.heart_step(
                current.get("heart"), signals, now=now)
        except Exception as exc:  # noqa: BLE001 - 心层失败绝不拖垮选择主流程
            heart_frame = heart_mod.empty_frame()
            heart_frame["inner"].append("心层异常：%s" % type(exc).__name__)

    # 「不理你」进入（H11）：从「追问次数到顶 + 好感见底」改成冲突弧线判定 ——
    # 张力高 + 主导片段还在 holding / ruminating + 这一拍的行为本身就是 silence。
    # 阶梯间隔（10/20/30/40）与屏幕 A~E 分支不在这里，原样保留。
    if arc_mod is not None and not current.get("silent_until_hit"):
        _arc_now = (current.get("heart") or {}).get("arc") or {}
        _dom_now = heart_frame.get("dominant") if isinstance(
            heart_frame.get("dominant"), dict) else {}
        _beh_now = heart_frame.get("behavior") if isinstance(
            heart_frame.get("behavior"), dict) else {}
        if arc_mod.should_stay_silent(_arc_now, _dom_now, _beh_now):
            # H11fix（H02 / H09fix 来源红线）：测试来源的沉默只在心里。
            # 「不理你」是持续状态，会一直压住真实发言，所以进入前先看来源：
            # 本拍行为或主导片段是合成 / 测试来的，就不进入，只写 inner。
            if _heart_source_synthetic(current, _beh_now, _dom_now):
                mark = getattr(episodes_mod, "SYNTHETIC_MARK", "")
                heart_frame.setdefault("inner", []).append(
                    "测试来源的沉默，不进入不理你%s" % mark)
            else:
                current["silent_until_hit"] = True
                heart_frame.setdefault("inner", []).append(
                    "冲突弧线：张力 %.2f，主导片段「%s」停在 %s，这一拍也选了沉默 → "
                    "先不理他，等他碰到这次的点"
                    % (_as_float(_arc_now.get("tension"), 0.0),
                       str(_dom_now.get("emotion") or "?"),
                       str(_dom_now.get("phase") or "?")))

    # 心流层残留（2026-11-14 H04）：一段情绪结束了，余温写进怀疑记忆（doubts）。
    # 只记账，不产生任何外显动作；synthetic 片段不会产出 residue（episodes.decay 已挡）。
    for request in heart_frame.get("residue_requests") or []:
        if doubts_mod is None or not isinstance(request, dict):
            continue
        try:
            degree_step = float(request.get("degree_step") or 0.0)
        except (TypeError, ValueError):
            degree_step = 0.0
        if degree_step <= 0:
            continue
        topic = str(request.get("topic") or "").strip() \
            or ("heart." + str(request.get("emotion") or "mood"))
        current["doubts"] = doubts_mod.add_trigger(
            doubts_mod.normalize_doubts(current.get("doubts")),
            kind=str(request.get("kind") or "other"), topic=topic,
            degree_step=degree_step, now=now, source="heart_residue")
        current["suspicion"] = doubts_mod.aggregate(current["doubts"])

    # 心流层清理（H02 复审义务 / H07）：probe.purge 时，来源为合成的意图也要清掉。
    # 心层 [S0] 已经清掉合成片段；意图若还引用它，就会变成悬空来源，下一拍再被
    # 「来源已不存在」拦下只是兜底，不该把测试痕迹留在队列里。
    if heart_probe_purge:
        purged_intents = 0
        kept_intents = []
        for intent in current.get("intents") or []:
            tag = intent.get("heart") if isinstance(intent, dict) else None
            if isinstance(tag, dict) and tag.get("synthetic"):
                purged_intents += 1
                continue
            kept_intents.append(intent)
        current["intents"] = kept_intents
        if purged_intents:
            heart_frame.setdefault("inner", []).append(
                "测试输入已清理：来源为合成的意图 %d 条" % purged_intents)

    # 明确答应的短时许可（过期即作废），本 tick 内可直接执行。
    approved_actions = _prune_approved(current, now)

    # 阶段 1：候选意图生成
    specs = _collect_candidates(current, percepts)
    # 心层行为谱（2026-11-14 H07）：一拍的「想做什么」并进同一套排序。silence 家族
    # 不产生候选（心帧已立 suppress_initiative）；合成来源的明面候选在 [S11] 已被拦下。
    for spec in heart_frame.get("specs") or []:
        if isinstance(spec, dict) and spec.get("action"):
            specs.append(spec)
    # 断链 P4-15：主人这句话里若交代了提醒，记下来（解析不出时间就不记，绝不猜）。
    for event in percepts.get("events") or []:
        if str(event.get("origin") or "") != "user_text":
            continue
        parsed = parse_reminder(str(event.get("text") or ""), now)
        if parsed:
            due, note = parsed
            current["reminders"] = _normalize_reminders(
                (current.get("reminders") or [])
                + [{"due": due, "note": note, "created": now}])
    # 到点且主人在场 → 生成一次提醒候选（说一次就清掉；人不在就等回来）。
    due_notes = []
    remaining = []
    for item in current.get("reminders") or []:
        if now >= float(item.get("due") or 0.0):
            if now - float(item.get("due") or 0.0) <= REMINDER_LATE_TOLERANCE:
                due_notes.append(item)
                continue  # 已到点、已排进提醒候选 → 从存储移除（说一次就够）
            continue  # 过期太久 → 直接丢
        remaining.append(item)
    if due_notes and percepts_at_computer(percepts):
        current["reminders"] = remaining
        specs.append({
            "action": "speak.reminder",
            "source": "reminder:due",
            "strength": 0.85,
            "reason": "你交代的提醒到点了：%s" % "；".join(str(n.get("note")) for n in due_notes[:2]),
            "reason_code": "L1.reminder|due",
        })
    elif due_notes:
        # 人不在：留着，等他回来再提（不丢、不催）。
        current["reminders"] = due_notes + remaining
    # 主动访问 / 收集：每拍由权限表 + 她的议程挑一项 info.* 任务（开关就是门）。
    info_spec, info_state = _info_plan(current, percepts, now)
    current["info"] = info_state
    if isinstance(info_spec, dict):
        specs.append(info_spec)

    # 阶段 2：欲望→意图过滤（合并旧的未执行意图，重新打分）
    by_action = {}
    for intent in current["intents"]:
        item = dict(intent)
        if _is_info(item.get("action")):
            # info 任务每拍由 _info_plan 重新派发：旧意图不沿用，免得绕过间隔 / 状态机。
            continue
        item["score"] = _score(item, percepts["mood"], current, percepts["memory"],
                              percepts["tendencies"], percepts["causal"])
        item["updated_at"] = now
        # H07fix：合并键带来源身份，真实与合成的同名意图各留各的账。
        by_action[_merge_key(item["action"], item.get("heart"))] = item

    for spec in specs:
        action = spec["action"]
        score = _score(spec, percepts["mood"], current, percepts["memory"],
                       percepts["tendencies"], percepts["causal"])
        spec_heart = spec.get("heart")
        key = _merge_key(action, spec_heart)
        existing = by_action.get(key)
        if existing is None:
            item = {
                "id": _intent_id(action, spec["source"], spec["reason"]),
                "action": action,
                "source": spec["source"],
                "strength": float(spec["strength"]),
                "score": score,
                "reason": spec["reason"],
                "status": STATUS_DESIRE,
                "created_at": now,
                "updated_at": now,
                "defer_count": 0,
            }
            cause = str(spec.get("cause", "") or "")
            if cause:
                item["cause"] = cause
            reason_code = str(spec.get("reason_code", "") or "")[:160]
            if reason_code:
                item["reason_code"] = reason_code
            if spec.get("fresh_intent"):
                # 2026-11-13：情绪边沿的新意图，不受旧问句阶梯退避限制。
                item["fresh_intent"] = True
            query = str(spec.get("query", "") or "")[:120]
            if query:
                item["query"] = query
            if isinstance(spec_heart, dict) and spec_heart:
                item["heart"] = copy.deepcopy(spec_heart)
            by_action[key] = item
        else:
            existing_heart = (existing.get("heart")
                              if isinstance(existing.get("heart"), dict) else {})
            # 行为变了（或来源片段换了）就算一次新的欲望，连带 source / reason 一起更新，
            # 否则会出现「行为是新的、背景是旧的」这种对不上的账。
            heart_changed = False
            if isinstance(spec_heart, dict) and spec_heart:
                old_behavior = existing_heart.get("behavior") \
                    if isinstance(existing_heart.get("behavior"), dict) else {}
                new_behavior = spec_heart.get("behavior") \
                    if isinstance(spec_heart.get("behavior"), dict) else {}
                heart_changed = (
                    str(old_behavior.get("id") or "") != str(new_behavior.get("id") or "")
                    or str(existing_heart.get("episode_id") or "")
                    != str(spec_heart.get("episode_id") or ""))
            if spec["strength"] > existing["strength"] or heart_changed:
                existing["strength"] = float(spec["strength"])
                existing["source"] = spec["source"]
                existing["reason"] = spec["reason"]
                cause = str(spec.get("cause", "") or "")
                if cause:
                    existing["cause"] = cause
                reason_code = str(spec.get("reason_code", "") or "")[:160]
                if reason_code:
                    existing["reason_code"] = reason_code
            if isinstance(spec_heart, dict) and spec_heart:
                existing["heart"] = copy.deepcopy(spec_heart)
            existing["score"] = max(existing["score"], score)
            query = str(spec.get("query", "") or "")[:120]
            if query and not str(existing.get("query") or ""):
                existing["query"] = query

    # 阶段 3：状态判定（冷却 → 欲望 / 时机受限 → 延迟 / 达标 → 承诺）
    timing_ok = _timing_ok(percepts)
    night_worry = 0.0 if timing_ok else _night_worry_ready(
        current,
        bool(percepts["quiet_hours"] or raw_percepts.get("quiet_hours")),
        raw_percepts.get("mood"),
        now,
    )
    night_candidates = set()
    for item in by_action.values():
        action = item["action"]
        reject_count = int(current["rejects"].get(action, 0))
        threshold = COMMIT_THRESHOLD_REJECTED if reject_count > 0 else COMMIT_THRESHOLD
        committed = item["score"] >= threshold and _belief_ok(action, percepts)
        # 主人已明确答应：冷却 / 时机 / 阈值都不再拦这一条。
        approved = action in approved_actions
        # 一次温和追问：跟 approved 一样放行冷却/时机，但仍走 gate 的 ask 分支。
        pending_item = current["pending_asks"].get(action)
        following = (isinstance(pending_item, dict)
                     and pending_item.get("follow_up") is True
                     and pending_item.get("follow_up_blocked") is not True)
        relaxed = approved or following or _is_heart_beat(item)
        # info 任务：阈值 / 时机（主人在忙、安静时段）都不拦 —— 只读收集不出声、不打扰，
        # 这正是「不是等主人开口才动」；但冷却照旧（间隔由权限桥统一缩放）。
        info_relax = _is_info(action)

        until = current["cooldowns"].get(action)
        if until is not None and now < until and not relaxed:
            item["status"] = STATUS_COOLING
        elif not committed and not relaxed and not info_relax:
            item["status"] = STATUS_DESIRE
        elif not timing_ok and not relaxed and not info_relax and not _is_hidden(action):
            # D2：时机只压「会打扰主人」的动作（出声 / 明面）；暗地整理照常提交，
            # 只读收集上面已走 info_relax。夜间担心破例只放行「说话」类动作。
            if night_worry > 0 and _is_speech(action):
                item["status"] = STATUS_COMMITTED
                night_candidates.add(action)
            else:
                if item["status"] != STATUS_DEFERRED:
                    item["defer_count"] = int(item.get("defer_count", 0)) + 1
                item["status"] = STATUS_DEFERRED
        else:
            item["status"] = STATUS_COMMITTED

    ordered = sorted(
        by_action.values(),
        # 只读收集排在最前：每拍真的会「自己去看 / 去收」，不被闲聊挤掉。
        key=lambda it: (0 if _is_info(it["action"]) else 1,
                        STATUS_RANK.get(it["status"], 9), -it["score"], it["action"], it["id"]),
    )[:MAX_INTENTS]

    # 阶段 4：执行门（本 tick 至多 MAX_ACTIONS_PER_TICK 条）
    # H10：beat_due 的那一拍只补一拍（speak.heart 带 beat 信息），别的说话类候选
    # 这一拍全部让路；只读收集不受影响。
    beat_due = bool(raw_percepts.get("heart_beat_due"))
    beat_present = any(_is_heart_beat(it) for it in ordered)
    if beat_due and beat_present:
        ordered = ([it for it in ordered if _is_heart_beat(it)]
                   + [it for it in ordered if not _is_heart_beat(it)])
    actions = []
    executed = set()
    night_used = False
    asks_emitted = 0
    holds = []
    if quiet_tick:
        # 只有活跃信号：回应型动作不执行、不开口。念头留着，等主人真开口的那一拍再说。
        holds.append("event.user_return|signal_only_no_action")
    for item in ordered:
        if item["status"] != STATUS_COMMITTED:
            continue
        action = item["action"]
        if _is_heart_beat(item) and not beat_due:
            # H10fix 双保险：一拍只活在取出它的那一轮。普通拍即使状态里还残留
            # 带 beat 的旧意图，也绝不执行；循环收尾时统一作废。
            continue
        if (beat_due and beat_present and _is_speech(action)
                and not _is_heart_beat(item)):
            # 补拍这一拍只说那一句：别的说话候选等下一拍。
            holds.append("heart.beat|one_beat_per_tick")
            continue
        if (heart_frame.get("suppress_initiative") and _is_speech(action)
                and action != "speak.reminder"):
            # 行为谱这一拍选了「沉默」（DESIGN 第 4 节）：除了已经承诺的提醒，
            # 任何说话类动作都不执行 —— 沉默不是没有情绪，是情绪此刻的形状。
            holds.append("heart.silence|suppress_initiative")
            continue
        if quiet_tick and not _is_info(action) and not _is_material_speak(action):
            # 只有活跃信号：不执行、不开口；只读收集不出声，素材驱动的评价 / 探问
            # 不依赖主人开口（主人安静看视频 / 听歌正是要用的场景），都照常走。
            continue
        if len(actions) >= MAX_ACTIONS_PER_TICK:
            break
        if (owner_state == "sleeping" and not _is_hidden(action)
                and not _is_info(action) and not _is_material_speak(action)):
            # 主人说要睡了：除了心里记账（memory / mood / goal）和不出声的只读收集，
            # 不再出声、不再明面动作。素材驱动的评价 / 探问例外：主人真在放视频 /
            # 听歌，本身就是「还没睡、在陪看」的事实，不靠再说一句早安来解除状态。
            holds.append("owner.sleeping|silent")
            continue
        if (owner_state == "working" and _is_speech(action)
                and not _is_material_speak(action)):
            # 主人说了在上班 / 在忙：不再送「小碎念」式的打招呼；有真实素材时
            # 评价 / 探问照常（一边工作一边放歌，评一句这首歌是低打扰旁白）。
            holds.append("owner.working|no_small_talk")
            continue
        is_night = action in night_candidates
        if is_night and night_used:   # 一夜只破例一次
            continue
        reject_count = int(current["rejects"].get(action, 0))
        permission = _permission_for(action, percepts) if _is_info(action) else None
        kind, gate_reason = _gate(
            action, current["tier"], current["whitelist"], reject_count,
            approved=action in approved_actions,
            permission=permission,
        )
        if is_night:
            gate_reason = "%s；%s（担心强度 %.2f，本夜限一次）" % (
                gate_reason, NIGHT_OVERRIDE_REASON, night_worry)

        # 问过还没回应：同一意图挂起，指数退避前不再重复问（绝不每 5 分钟复读）
        pending_item = current["pending_asks"].get(action)
        following = (isinstance(pending_item, dict)
                     and pending_item.get("follow_up") is True
                     and pending_item.get("follow_up_blocked") is not True)
        if kind == "ask":
            # 2026-11-13：情绪边沿产生的**新意图**只绕过「退避间隔」，不绕过终态
            # （问满 2 次 / 超时 / 被拒 依然算这轮结束，不能无限复问）。
            fresh = bool(item.get("fresh_intent"))
            if isinstance((current.get("asks_closed") or {}).get(action), dict):
                # B5：这轮问句已经结束（问满 2 次 / 超时 / 被拒），不再重发。
                continue
            # 2026-11-13 用户明令：去掉「这一轮还没开过口」这一关。
            # 同一轮里已经问过别的，不再因此压掉这条追问（其余门禁不动）。
            pending = current["pending_asks"].get(action)
            # 断链 P2-1：主人不在电脑前 → 不追、不积怨（把话留下来等他回来）。
            # 只在「已经问过一次、正在等回应」时才压；第一次问（没有 pending）
            # 不受影响——不在场时首次开口本来就会被别的门管住。
            if isinstance(pending, dict) and not percepts.get("at_computer", True):
                # 记一条「等你回来再提」，回来时由 user_return 事件重新唤起同一问句。
                current.setdefault("deferred_asks", {})[action] = {
                    "at": round(now, 3),
                    "text": str(pending.get("ask_text") or "")[:120],
                }
                continue
            if pending and now < float(pending.get("next_at") or 0) and not fresh:
                continue
            # 屏幕情境分支（2026-11-13）：已经有挂起问句、正要追问时，
            # 按「主人在干什么」决定问不问。判不出来 → unknown → 不打扰（fail-safe）。
            if isinstance(pending, dict) and ladder_mod is not None and not fresh:
                _scene = str(percepts.get("screen_scene") or "")
                # 没判定出场景（空 / unknown）：保持原有退避节奏，不额外拉长也不压制。
                # 只有**明确判定**为重要工作才拉长间隔；判不出来按普通重问走。
                if _scene and _scene != ladder_mod.SCENE_UNKNOWN:
                    _branch = ladder_mod.scene_branch(_scene)
                    _act = str(_branch.get("action") or "")
                    if _act == "skip":
                        # A 重要工作：不打扰，但问句不消失 —— 把下一次拉长。
                        _fu = int(pending.get("follow_up_count", 0) or 0) + 1
                        pending["follow_up_count"] = min(_fu, 99)
                        pending["next_at"] = round(
                            now + ladder_mod.ladder_interval_minutes(_fu) * 60.0, 3)
                        continue
                    if _act == "defer":
                        # E 屏幕不动：转成「等你回来再提」。
                        current.setdefault("deferred_asks", {})[action] = {
                            "at": round(now, 3),
                            "text": str(pending.get("ask_text") or "")[:120],
                        }
                        continue
                    if _act == "quiet":
                        # C 工作相关视频：不出声，等下一次。
                        continue
        # 开口类动作（打招呼/寒暄）同一句至少要隔 15 分钟：
        # 宿主事件窗口会跨 tick 重复投递同一批事件，不设间隔就会每 5 分钟复读一次。
        # H10 多拍的补拍是同一句话的后续，不算「又开一次口」，不走这个间隔。
        if (kind == "do" and _is_speech(action)
                and not _is_heart_beat(item)):
            last = float(current.get("last_speech_at") or 0.0)
            if last > 0 and now - last < SPEECH_REFLECTION_GAP:
                continue

        # 出声前再按来源核一次（H02 复审义务 / H07）：片段已经不在心里，或者本来就是
        # 合成输入 → 这一句不执行。意图可以跨拍存活，不能只信它创建时那张标签。
        if _is_speech(action):
            source_block = _heart_source_state(item, current)
            if source_block:
                holds.append("heart.source|%s" % source_block)
                continue

        info_denied = bool(_is_info(action) and kind == "log"
                           and not (permission or {}).get("allowed"))
        emitted = {
            "type": kind,
            "action": action,
            "message": _message(kind, action, follow_up=following, info_denied=info_denied),
            # 红线判定要看动作本身的分类，_gate 返回的 kind 只会是 do/ask/log
            "redline": _classify(action) == "redline",
            "reason": "%s；%s；score=%.3f" % (item["reason"], gate_reason, item["score"]),
        }
        if _is_info(action):
            # 审计：这条只读动作由哪几个开关把关（decision_log 里可直接核对）。
            emitted["permission_flag"] = str((permission or {}).get("flag") or "")
            emitted["permission_allowed"] = bool((permission or {}).get("allowed"))
            emitted["reason_code"] = ("permission_granted:" if emitted["permission_allowed"]
                                      else "permission_denied:") + emitted["permission_flag"]
        reason_code = str(item.get("reason_code") or "")
        if reason_code and not _is_info(action):
            emitted["reason_code"] = reason_code
        elif kind == "ask" and following:
            emitted["reason_code"] = "L1.off_topic|follow_up"
        if following:
            emitted["follow_up"] = True
        cause = str(item.get("cause", "") or "")
        if cause:
            emitted["cause"] = cause
        query = str(item.get("query") or "")[:120]
        if query:
            emitted["query"] = query
        # 动作一路带着心层来源（H07）：spec → intent → emitted 三处都能查到
        # episode_id / synthetic，出口与日志才知道这句话是从哪段情绪来的。
        heart_tag = item.get("heart")
        if isinstance(heart_tag, dict) and heart_tag:
            emitted["heart"] = copy.deepcopy(heart_tag)
        actions.append(emitted)
        # 许可用过一次就作废，避免同一条「好」被反复执行。
        if kind == "do" and action in approved_actions:
            current["approved"].pop(action, None)
        if kind == "ask":
            asks_emitted += 1
            prev_pending = current["pending_asks"].get(action)
            if not isinstance(prev_pending, dict):
                prev_pending = {}
            count = int(prev_pending.get("count", 0)) + 1
            fu_count = int(prev_pending.get("follow_up_count", 0))
            # H12（H11 §四-①）：只有真的又问了一次、上一次仍没回，才记一次「不回」
            # 的升温。旧做法是每拍墙钟 +0.02（60 秒一拍，一小时约 +1.2），比
            # 10/20/30/40 分钟的追问阶梯快太多；现在跟着追问节拍走，规则表数值不动。
            # ``fresh`` 是情绪边沿新起的意图（不是「他没回」），不记升温。
            if prev_pending and not fresh and arc_mod is not None and isinstance(
                    current.get("heart"), dict):
                _arc_before = current["heart"].get("arc") or {}
                _traits_now = heart_frame.get("traits")
                if not isinstance(_traits_now, dict):
                    _traits_now = {}
                current["heart"]["arc"] = arc_mod.update(
                    _arc_before, "ignore", _traits_now, now)
                heart_frame.setdefault("inner", []).append(
                    "追问没回（第 %d 次追问「%s」）：%s"
                    % (count, action,
                       arc_mod.describe_change(
                           _arc_before, current["heart"]["arc"], "ignore")))
            # 追问阶梯（2026-11-13 v2）：第 n 次等待 10/20/30/40 分钟（之后 40 循环）。
            if ladder_mod is not None:
                delay = ladder_mod.ladder_interval_minutes(fu_count) * 60.0
            else:
                delay = min(ASK_BACKOFF_BASE * (2 ** (count - 1)), ASK_BACKOFF_MAX)
            # 断链 P2-5：让心情/成长倾向真正影响节奏（此前 mood_choice_for_interval
            # 写好了却从没被调用）。倾向活跃 → 退避更短；低落/想安静 → 更长。
            if _mood_interval is not None:
                tend_now = percepts.get("tendencies") if isinstance(percepts.get("tendencies"), dict) else {}
                if tend_now:
                    try:
                        scaled, _why = _mood_interval(delay, tend_now)
                        if scaled and scaled > 0:
                            delay = scaled
                    except Exception:  # noqa: BLE001 - 节奏调制失败退回固定退避
                        pass
            # 情绪阶段（H11）：不再按追问次数查表，改由冲突弧线给出；旧的
            # ``stage_for`` 只留给旧持久化状态兜底（H18 退役）。
            if arc_mod is not None:
                stage = arc_mod.stage_name(
                    (current.get("heart") or {}).get("arc"))
            else:
                stage = ladder_mod.stage_for(fu_count) if ladder_mod is not None else "patience"
            current["pending_asks"][action] = {
                "asked_at": round(now, 3),
                "count": count,
                "follow_up_count": fu_count,
                "stage": stage,
                "next_at": round(now + delay, 3),
                # 生气点 = 这次问句的内容（主人回应到它才算松口）。
                "topic": str(emitted.get("message") or emitted.get("reason") or "")[:60],
            }
            # 追问计数跟着走；follow_up 标记用过即清（本次已经温和追问过）。
            follow_ups = int(prev_pending.get("follow_ups", 0))
            if follow_ups > 0:
                current["pending_asks"][action]["follow_ups"] = follow_ups
            # 记下触发这句问话的话题词，主人答「好」之后执行时还能用它去搜歌。
            if query:
                current["pending_asks"][action]["query"] = query
            # G3：问句原文随挂起保存 —— 判断「回来再 / 下班后」这类条件问句要用。
            ask_text = str(emitted.get("message") or "")[:120]
            if ask_text:
                current["pending_asks"][action]["ask_text"] = ask_text
            # G4：需要主人给名字的动作（如放歌）记下槽位；答名字才填槽，
            # 答昵称 / 别的话不记拒绝、不催第二遍。
            slot_name = SLOT_REQUEST.get(action)
            if slot_name:
                current["pending_asks"][action]["requested_slot"] = slot_name
            if count >= ASK_MAX_ASKS:
                # B5：问满 N 次 → 终态，彻底结束这轮问句（主人接受 / 拒绝 /
                # 或之后新说一句话才会重新发起）。
                _close_ask(current, action, now, "max_asks", count=count)
        elif kind == "do" and _is_speech(action):
            current["last_speech_at"] = round(now, 3)
        executed.add(item["id"])
        current["cooldowns"][action] = round(now + _cooldown(action), 3)
        if is_night:
            current["night_worry_at"] = round(now, 3)
            current["night_worry_night"] = _night_key(now)
            night_used = True

    # H10fix：一拍只活在取出它的那一轮。取出来后没发出去（被安静拍 / 「在上班」/
    # 沉默等门挡住）就当作废，和主人插话作废同一个语义 —— 半句话不跨轮留着，
    # 否则主人插话后的下一个普通拍会把这句「上一句的后续」接在他的新话后面。
    # 普通拍里残留的旧 beat 意图同样作废；两类都写 inner 留痕。
    kept_intents = []
    voided_beats = 0
    stale_beats = 0
    voided_chains = {}   # (shape_id, episode_id) → (作废拍的 index, created_at)
    for it in ordered:
        if it["id"] in executed:
            continue
        if _is_heart_beat(it):
            if beat_due:
                voided_beats += 1
            else:
                stale_beats += 1
            tag = it.get("heart") if isinstance(it.get("heart"), dict) else {}
            beat = tag.get("beat") if isinstance(tag.get("beat"), dict) else {}
            chain = (str(beat.get("shape_id") or ""),
                     str(beat.get("episode_id") or ""))
            if chain[0] and chain[1]:
                index = int(_as_float(beat.get("index"), 1))
                created = _as_float(beat.get("created_at"), 0.0)
                old = voided_chains.get(chain)
                voided_chains[chain] = (
                    max(index, old[0]) if old else index,
                    min(created, old[1]) if old and created > 0 else created)
            continue
        kept_intents.append(it)
    current["intents"] = kept_intents
    # H10 复审遗留：同一串多拍的某一拍作废时，这一串**后面的拍一起作废** ——
    # 前一拍都没说出来，后面的话不该到点又自己冒出来。只清同一串（同形态、
    # 同片段、创建时间不晚于作废拍）里 index 更大的拍；新一轮多拍（created_at
    # 更晚）不受影响。
    chained_beats = 0
    if voided_chains:
        heart_now = current.get("heart") if isinstance(current.get("heart"), dict) else {}
        beats_now = heart_now.get("beats")
        if isinstance(beats_now, list):
            kept_beats = []
            for beat in beats_now:
                chain = (str(beat.get("shape_id") or ""),
                         str(beat.get("episode_id") or "")) \
                    if isinstance(beat, dict) else ("", "")
                limit = voided_chains.get(chain)
                if limit is not None:
                    index = int(_as_float(beat.get("index"), 0))
                    created = _as_float(beat.get("created_at"), 0.0)
                    same_chain = (limit[1] <= 0 or created <= 0
                                  or created <= limit[1] + 1e-6)
                    if same_chain and index > limit[0]:
                        chained_beats += 1
                        continue
                kept_beats.append(beat)
            heart_now["beats"] = kept_beats
    if voided_beats:
        holds.insert(0, "heart.beat|not_sent_voided")
        heart_frame.setdefault("inner", []).append(
            "这一拍轮到却没能说出口，就地作废，不留到下一拍：%d 句" % voided_beats)
    if stale_beats:
        holds.insert(0, "heart.beat|stale_beat_voided")
        heart_frame.setdefault("inner", []).append(
            "旧的一拍没等到它那一轮，直接作废：%d 句" % stale_beats)
    if chained_beats:
        heart_frame.setdefault("inner", []).append(
            "同一串后面的 %d 拍一并作废：前一拍没说出来，后面的话不再追着说"
            % chained_beats)
    if holds:
        current["last_hold"] = {"reason_code": holds[0], "ts": round(now, 3)}
    current["cooldowns"] = {a: t for a, t in current["cooldowns"].items() if t > now}
    current["last_tick"] = now
    current["tick"] += 1

    return {"actions": actions, "state": current, "heart_frame": heart_frame}
