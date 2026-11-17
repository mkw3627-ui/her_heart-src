# -*- coding: utf-8 -*-
"""心流层编排器：**唯一入口** ``heart_step``。

插槽顺序固定（S0 → S11），后续片只在自己的插槽里接代码，不许挪顺序。
纯函数：不改入参、不读文件 / 时钟 / 全局随机。

**合成输入永不外显（硬约束，见 PLAN 第 1 节第 5 条）**：判定按「来源」走，不按
「这一拍是不是全合成」走 —— 只要一条明面候选的念头来自探针 / 测试输入，就拦下。
后续片的义务：
- H04 生成情绪片段时，来源是探针或合成发言的，``synthetic`` 必须为真；
- H07 / H16 生成候选时，必须把来源 ``episode_id`` 与 ``synthetic`` 带进 ``spec["heart"]``。
"""
from __future__ import annotations

from . import arc as arc_mod
from . import care as care_mod
from . import companion as companion_mod
from . import episodes as episodes_mod
from . import repertoire as repertoire_mod
from . import shape as shape_mod
from . import thoughts as thoughts_mod
from . import traits as traits_mod
from .schema import MAX_CARE_HELD, empty_frame, normalize_heart, rng_for


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _arc_reply(signals):
    """这一拍主人真正的回应（只认 ``origin=user_text``、未标合成）。

    探针 / 冒烟 / 测试输入不驱动真实冲突弧线：arc 是全局单份状态，没有来源标记，
    让合成发言改它就会污染真实的冷战走势（与 H02「按来源判断」同一条原则）。
    """
    for item in reversed(signals.get("user_texts") or []):
        if not isinstance(item, dict):
            continue
        if str(item.get("origin") or "") != "user_text":
            continue
        if item.get("synthetic"):
            continue
        return item
    return None


def _purge_synthetic(heart):
    """[S0] 探针清理：删掉所有 ``synthetic`` 的 episode / beat / thought_request。

    只清测试输入留下的痕迹，真实感知产生的东西一条都不碰（PLAN 5 H02）。
    返回 ``(清理计数 dict)``，供 inner 记账。
    """
    counts = {}
    for key in ("episodes", "beats", "thought_requests"):
        items = heart.get(key)
        if not isinstance(items, list):
            continue
        kept = [item for item in items
                if not (isinstance(item, dict) and item.get("synthetic"))]
        if len(kept) != len(items):
            counts[key] = len(items) - len(kept)
        heart[key] = kept
    return counts


def _is_outward(spec):
    """候选是否需要「明面」执行（出声等）。三种写法都认，宁可多拦。"""
    if not isinstance(spec, dict):
        return False
    if spec.get("outward"):
        return True
    inner = spec.get("heart") if isinstance(spec.get("heart"), dict) else {}
    if inner.get("outward"):
        return True
    behavior = inner.get("behavior") if isinstance(inner.get("behavior"), dict) else {}
    return bool(behavior.get("outward"))


def _synthetic_episode_ids(heart):
    """两拍之间合成片段的 id 集合（H04 起探针情绪会存进真实 state）。"""
    ids = set()
    for episode in heart.get("episodes") or []:
        if not isinstance(episode, dict) or not episode.get("synthetic"):
            continue
        ep_id = episode.get("id")
        if ep_id:
            ids.add(str(ep_id))
    return ids


def _spec_synthetic_reason(spec, synthetic_ids):
    """候选来源是否合成：返回拦截原因（``spec`` / ``episode``），真实来源返回 ``None``。"""
    if spec.get("synthetic"):
        return "spec"
    inner = spec.get("heart") if isinstance(spec.get("heart"), dict) else {}
    if inner.get("synthetic"):
        return "spec"
    ep_id = inner.get("episode_id")
    if ep_id and str(ep_id) in synthetic_ids:
        return "episode"
    return None


def _drop_synthetic_outward(frame, heart, signals):
    """[S11] 合成输入永不外显：按**来源**拦截明面候选（H02 返工，AUDIT H02 问题 1）。

    一条 outward 候选只要满足任一条就移除：
    ① 本拍全部发言都是合成（``signals.synthetic_only``）；
    ② 候选自身或 ``spec["heart"]`` 标了 ``synthetic``；
    ③ ``spec["heart"]["episode_id"]`` 指向的片段在 ``heart["episodes"]`` 里是合成。

    暗地候选（outward 为假，只记账 / 改心境）一律不动 —— 测试输入可以让心层自己
    看见、记账，但永远不能借它让主人听到任何一句话。

    只改 ``frame``（本拍现算，不入 state），返回同一个 frame。
    """
    if not isinstance(frame, dict):
        return frame
    specs = frame.get("specs")
    if not isinstance(specs, list) or not specs:
        return frame

    tick_synthetic = bool(signals.get("synthetic_only")) if isinstance(
        signals, dict) else False
    synthetic_ids = _synthetic_episode_ids(heart if isinstance(heart, dict) else {})
    dropped = {"tick": 0, "spec": 0, "episode": 0}
    kept = []
    for spec in specs:
        if not _is_outward(spec):
            kept.append(spec)
            continue
        reason = "tick" if tick_synthetic else _spec_synthetic_reason(
            spec, synthetic_ids)
        if reason:
            dropped[reason] += 1
            continue
        kept.append(spec)

    if any(dropped.values()):
        labels = (("tick", "整拍合成"), ("spec", "候选标了合成"),
                  ("episode", "来自合成片段"))
        frame["inner"].append("合成输入不外显：拦下 " + "、".join(
            "%s %d 条" % (label, dropped[key])
            for key, label in labels if dropped[key]))
    frame["specs"] = kept
    return frame


def _episode_synthetic(heart, episode_id):
    """来源片段是不是合成（H07 义务：spec 必须带 ``heart.synthetic``）。"""
    for episode in heart.get("episodes") or []:
        if (isinstance(episode, dict)
                and str(episode.get("id") or "") == str(episode_id or "")):
            return bool(episode.get("synthetic"))
    return False


def _episode_exists(heart, episode_id):
    """来源片段还在心里吗（H10：多拍的来源片段可能已经淡出 / 被挤掉）。"""
    episode_id = str(episode_id or "")
    for episode in heart.get("episodes") or []:
        if (isinstance(episode, dict)
                and str(episode.get("id") or "") == episode_id):
            return True
    return False


def _owner_interjected(sig):
    """这一拍有没有主人**真实**的新发言（探针 / 合成输入不算）。"""
    for item in (sig.get("user_texts") if isinstance(sig, dict) else None) or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("origin") or "") != "user_text":
            continue
        if item.get("synthetic"):
            continue
        return True
    return False


def _void_beats(heart, frame, reason, episode_id=None):
    """清掉待发的拍（全部 / 指定来源片段）；只动 ``heart["beats"]``，返回清掉几条。"""
    beats = heart.get("beats")
    if not isinstance(beats, list) or not beats:
        return 0
    kept, dropped = [], 0
    for beat in beats:
        if not isinstance(beat, dict):
            continue
        if episode_id is None or str(beat.get("episode_id") or "") == str(episode_id):
            dropped += 1
            continue
        kept.append(beat)
    if dropped:
        heart["beats"] = kept
        frame["inner"].append(reason % dropped)
    return dropped


def _drop_beat(heart, beat):
    """从待发队列里拿掉一条（按 id；没有 id 时按对象身份）。"""
    beats = heart.get("beats")
    if not isinstance(beats, list):
        return
    beat_id = str(beat.get("id") or "")
    kept = []
    for item in beats:
        if item is beat:
            continue
        if beat_id and isinstance(item, dict) and str(item.get("id") or "") == beat_id:
            continue
        kept.append(item)
    heart["beats"] = kept


def _take_due_beat(heart, now, frame):
    """取一条到点的拍（最早到点）；发出前按 ``beat.synthetic`` / ``beat.episode_id``
    再查一次来源（H02 复审义务）。

    合成 / 没有来处 / 来源片段已不在心里 或 本身就是合成片段 → 这一拍作废，写 inner，
    绝不外显。返回 ``(beat, 拦截原因)``：成功时原因为 ``""``，被拦时 beat 为 None。
    """
    beats = heart.get("beats")
    if not isinstance(beats, list) or not beats:
        return None, ""
    due = None
    for beat in beats:
        if not isinstance(beat, dict):
            continue
        try:
            due_at = float(beat.get("due_at") or 0.0)
        except (TypeError, ValueError):
            due_at = 0.0
        if due_at > now:
            continue
        if due is None or due_at < due[0]:
            due = (due_at, beat)
    if due is None:
        return None, ""

    beat = due[1]
    episode_id = str(beat.get("episode_id") or "")
    reason = ""
    if bool(beat.get("synthetic")):
        reason = "synthetic"
    elif not episode_id:
        reason = "episode_missing"
    elif not _episode_exists(heart, episode_id):
        reason = "episode_gone"
    elif _episode_synthetic(heart, episode_id):
        reason = "episode_synthetic"
    if reason:
        if reason in ("episode_gone", "episode_synthetic"):
            # 来源片段不对：这段情绪所有没说完的拍都不该再说，一起作废。
            _void_beats(heart, frame, "多拍的来源片段已不在心里：剩余 %d 拍作废",
                        episode_id=episode_id)
        else:
            _drop_beat(heart, beat)
        frame["inner"].append(
            "一拍到点了，但来源是合成 / 没有来处（%s）：只在心里，不说出口%s"
            % (reason, episodes_mod.SYNTHETIC_MARK))
        return None, reason
    _drop_beat(heart, beat)
    return beat, ""


def _beat_spec(beat):
    """一条到点的拍 → ``speak.heart`` 候选（heart 带 beat 信息，出去只有这一句）。"""
    behavior = beat.get("behavior") if isinstance(beat.get("behavior"), dict) else {}
    shape_id = str(beat.get("shape_id") or "")
    total = int(_num(beat.get("total"), 1))
    index = int(_num(beat.get("index"), 1))
    instruction = str(beat.get("instruction") or "")
    return {
        "action": "speak.heart",
        "source": "heart:beat:%s" % (beat.get("id") or "unknown"),
        "strength": round(_num(beat.get("strength"), 0.5), 4),
        "reason": str(beat.get("reason") or behavior.get("describe") or "话还没说完"),
        "outward": True,
        "heart": {
            "behavior": dict(behavior),
            "episode_id": str(beat.get("episode_id") or ""),
            "synthetic": bool(beat.get("synthetic")),
            "outward": True,
            "shape": {"id": shape_id, "beats": total, "instruction": instruction},
            "beat": {
                "id": str(beat.get("id") or ""),
                "shape_id": shape_id,
                "index": index,
                "total": total,
                "episode_id": str(beat.get("episode_id") or ""),
                "synthetic": bool(beat.get("synthetic")),
                "created_at": round(_num(beat.get("created_at"), 0.0), 3),
                "due_at": round(_num(beat.get("due_at"), 0.0), 3),
            },
        },
    }


def _schedule_beats(heart, spec, shape, now, frame):
    """多拍形态的后续拍写进 ``heart["beats"]``（第一拍已经在 spec 里现在说）。

    ``afterthought``（``defer_first``）的第一拍本身就是延后拍：spec 会被调用方
    撤掉，这里把第 1 拍排进队列。
    """
    plan = shape.get("plan") if isinstance(shape.get("plan"), dict) else {}
    rows = plan.get("beats") if isinstance(plan.get("beats"), list) else []
    if not rows:
        return 0
    tag = spec.get("heart") if isinstance(spec.get("heart"), dict) else {}
    if bool(tag.get("synthetic")):
        # 合成来源不排后续拍：测试输入只在心里，不在队列里留痕。
        frame["inner"].append(
            "测试来源的多拍只在心里，不排后续拍%s" % episodes_mod.SYNTHETIC_MARK)
        return 0
    # 新的多拍决定覆盖旧的待发拍（换了话头，旧的那半句不追着说了）。
    if heart.get("beats"):
        _void_beats(heart, frame, "新的多拍开始：之前没说完的 %d 拍作废")
    episode_id = str(tag.get("episode_id") or "")
    behavior = dict(tag.get("behavior") or {})
    queued = []
    for row in rows:
        index = int(_num(row.get("index"), 1))
        queued.append({
            "id": "%s:%s:%d" % (str(shape.get("id") or ""), episode_id or "unknown",
                                index),
            "shape_id": str(shape.get("id") or ""),
            "index": index,
            "total": int(_num(plan.get("total"), len(rows) + 1)),
            "instruction": str(row.get("instruction") or ""),
            "episode_id": episode_id,
            "synthetic": False,
            "outward": True,
            "behavior": behavior,
            "strength": spec.get("strength"),
            "reason": str(spec.get("reason") or ""),
            "created_at": round(now, 3),
            "due_at": round(now + _num(row.get("due_in"), 0.0), 3),
        })
    heart["beats"] = queued
    return len(queued)


def _behavior_spec(behavior, dominant, episode_id, synthetic):
    """一条选中的行为 → 候选（H07）。``heart`` 里带来源片段与合成标记。

    ``outward`` 同时写在候选顶层：出口 / 冒烟脚本只看得到帧，也必须能判断
    「这条候选会不会出声」，不能靠猜家族名。
    """
    dominant = dominant if isinstance(dominant, dict) else {}
    intensity = _num(dominant.get("intensity"), 0.0)
    strength = behavior["base"] * (0.7 + 0.6 * intensity)
    strength = max(0.05, min(0.95, strength))
    action = "speak.heart" if behavior["family"] == "speak" else "mood.heart"
    return {
        "action": action,
        "source": "heart:%s" % (episode_id or "unknown"),
        "strength": round(strength, 4),
        "reason": str(behavior.get("describe") or ""),
        "outward": bool(behavior.get("outward")),
        "heart": {
            "behavior": {key: behavior.get(key) for key in
                         ("id", "family", "describe", "outward")},
            "episode_id": str(episode_id or ""),
            "synthetic": bool(synthetic),
            "outward": bool(behavior.get("outward")),
        },
    }


def _append_thought_note(frame, spec, note):
    """H15 外漏档 2：把「刚翻了以前的聊天」写进这一句的内部 reason。

    只写给真正要出声的 speak 候选；合成来源不写（测试输入永不外显）。
    """
    if not note or not isinstance(spec, dict):
        return False
    if str(spec.get("action") or "") != "speak.heart" or not spec.get("outward"):
        return False
    tag = spec.get("heart") if isinstance(spec.get("heart"), dict) else {}
    if bool(tag.get("synthetic")):
        return False
    base = str(spec.get("reason") or "").strip()
    spec["reason"] = ("%s（%s）" % (base, note)) if base else note
    frame["inner"].append("外漏档：下一句带一句（%s）" % note)
    return True


def heart_step(heart_state, signals, *, now):
    """返回 ``(新的 HeartState, HeartFrame)``。纯函数，不改入参。"""
    heart = normalize_heart(heart_state)
    frame = empty_frame()
    sig = signals if isinstance(signals, dict) else {}
    now = _num(now, 0.0)

    # [S0] 规范化 + probe.purge                 H01/H02
    probe = sig.get("probe") if isinstance(sig.get("probe"), dict) else {}
    if probe.get("purge"):
        purged = _purge_synthetic(heart)
        if purged:
            frame["inner"].append("测试输入已清理：" + "、".join(
                "%s %d 条" % (key, count) for key, count in sorted(purged.items())))
        else:
            frame["inner"].append("测试输入已清理：没有残留")
    if probe.get("active"):
        # 证明探针通道整条通：宿主 override → payload → signals → 心层。
        count = sum(1 for item in (sig.get("user_texts") or [])
                    if str((item or {}).get("origin") or "") == "probe")
        frame["inner"].append("测试探针：读入 %d 句合成发言" % count)
    # [S1] traits / tier                         H03
    cfg = sig.get("config") if isinstance(sig.get("config"), dict) else {}
    frame["traits"] = traits_mod.normalize_traits(cfg)
    frame["tier"] = traits_mod.tier_of(cfg)
    allowed = [name for name in traits_mod.FEATURES
               if traits_mod.allows(frame["tier"], name)]
    frame["inner"].append(
        "性格：黏人 %.2f / 记仇 %.2f / 嘴硬 %.2f / 波动 %.2f / 安全感 %.2f / 外露 %.2f；"
        "强度档=%s（允许：%s）"
        % (frame["traits"]["clingy"], frame["traits"]["grudge"],
           frame["traits"]["pride"], frame["traits"]["volatility"],
           frame["traits"]["security"], frame["traits"]["expressive"],
           frame["tier"], "、".join(allowed) or "无"))
    # [S2] arc                                   H11
    # 主人这一拍真的说了话 → 先分类再更新冲突弧线。合成输入一律不碰 arc。
    # H12：主人明确求和时整段收掉（张力归零、动量到下限、负面片段转 softening），
    # 不再按八类里的一类去加权。观察①：这里**不再**按墙钟「每拍不回 +0.02」——
    # 升温改到 choice 的追问发出处，跟着 10/20/30/40 分钟的追问节拍走。
    arc_before = dict(heart.get("arc") or {})
    reply = _arc_reply(sig)
    arc_kind = None
    if reply is not None and arc_mod.is_reconcile_text(reply):
        heart["arc"] = arc_mod.reconcile(heart.get("arc"), now)
        frame["inner"].append(
            arc_mod.describe_reconcile(arc_before, heart["arc"]))
        frame["inner"].extend(
            episodes_mod.reconcile_soften(heart, now))
    else:
        if reply is not None:
            arc_kind = arc_mod.classify_reply(reply, sig)
        if arc_kind is not None:
            heart["arc"] = arc_mod.update(
                heart.get("arc"), arc_kind, frame["traits"], now,
                anger_point_hit=bool(reply is not None
                                     and arc_mod.hits_anger_point(reply)))
            frame["inner"].append(
                arc_mod.describe_change(arc_before, heart["arc"], arc_kind))
    # [S3] episodes.appraise                     H04
    frame["inner"].extend(
        episodes_mod.appraise(heart, sig, frame["traits"], now))
    # [S4] episodes.apply_thoughts               H15
    # 上一拍的只读结果：真实原话进 frame["evidence"]；verdict 决定喂 / 削弱这段
    # 情绪；mismatch + holding 当拍转 flare。imagine / self.check 只进 inner，
    # 永不进 evidence / spec。
    thought_results = sig.get("thought_results")
    thought_results = thought_results if isinstance(thought_results, list) else []
    thought_applied = episodes_mod.apply_thoughts(heart, thought_results, now)
    frame["inner"].extend(thought_applied["inner"])
    frame["evidence"].extend(thought_applied["evidence"])
    thought_note = str(thought_applied.get("note") or "")
    thought_note_used = False
    # [S5] episodes.advance（衰减 + 残留 + 阶段转移）      H04/H05
    residue = episodes_mod.decay(heart, now)
    if residue:
        frame["residue_requests"].extend(residue)
        frame["inner"].append("有 %d 段情绪淡了，留下余温（写进心里的记性）"
                              % len(residue))
    # H12 冷战上限：负面片段冷得太久 → 强制软化（规则，上限是配置项）。
    frame["inner"].extend(episodes_mod.enforce_cold_limit(
        heart, traits_mod.max_cold_hours(cfg), now))
    frame["inner"].extend(
        episodes_mod.advance(heart, dict(sig, arc=heart.get("arc")),
                             frame["traits"], now,
                             rng_for(int(max(0.0, now)))))
    # [S6] repertoire.pick                       H07
    # 行为谱要读 dominant（最强的那段情绪），而 [S11] 才正式组装它；这里先算一次，
    # 同一个纯函数、同一份状态，[S11] 再算的结果逐字相同。
    frame["dominant"], frame["blend"] = episodes_mod.summarize(heart)
    # H08：先给上一次行为判效果（主人这一拍的第一条真实发言），再抽这一次的行为。
    judged = repertoire_mod.judge_last_behavior(heart, sig, now)
    if judged:
        frame["inner"].append(
            "行为效果：「%s」→ %s（%s；ok=%d bad=%d）"
            % (judged["id"], judged["verdict"], judged["reason"],
               judged["ok"], judged["bad"]))
    speech_spec = None
    # H10：这一拍是不是「补一拍」；主人一插话，之前没说完的拍全部作废。
    beat_tick = bool(sig.get("beat_due"))
    interjected = _owner_interjected(sig)
    if interjected:
        _void_beats(heart, frame,
                    "主人插话：之前没说完的 %d 拍作废，不追着说下去")
    previous = heart.get("last_behavior")
    if not isinstance(previous, dict):
        previous = {}
    beat_taken = None
    behavior = None
    if beat_tick and not interjected:
        beat_taken, _beat_blocked = _take_due_beat(heart, now, frame)
        if beat_taken is not None:
            speech_spec = _beat_spec(beat_taken)
            frame["specs"].append(speech_spec)
            frame["behavior"] = dict(speech_spec["heart"]["behavior"])
            frame["shape"] = dict(speech_spec["heart"]["shape"])
            frame["beat"] = dict(speech_spec["heart"]["beat"])
            thought_note_used = _append_thought_note(
                frame, speech_spec, thought_note)
            frame["inner"].append(
                "话语形态：%s 第 %d/%d 拍到点了，这一拍只说这一句"
                % (frame["shape"]["id"], frame["beat"]["index"],
                   frame["beat"]["total"]))
    if beat_taken is None:
        behavior = repertoire_mod.pick(
            heart, frame, sig, frame["traits"],
            rng_for(int(max(0.0, now)), "repertoire"))
        # H13：陪伴处于 seek_harbor（想被安慰）时，从同一池子里的求安抚行为中
        # 优先选一条（结构性偏置，不改任何权重）；没有求安抚候选就保持原本的抽取。
        if (behavior is not None and "prefer_comfort" in companion_mod.constraints_for(
                companion_mod.action_of(sig))):
            behavior = companion_mod.prefer_comfort(
                behavior,
                repertoire_mod.candidates(heart, frame, sig, frame["traits"]))
    if behavior is not None:
        dominant = frame["dominant"] if isinstance(frame["dominant"], dict) else {}
        episode_id = str(dominant.get("episode_id") or "")
        synthetic = _episode_synthetic(heart, episode_id)
        family = str(behavior.get("family") or "")
        behavior_id = str(behavior.get("id") or "")
        p = repertoire_mod.probability(heart, frame, sig, frame["traits"],
                                       behavior.get("id"))
        factor = repertoire_mod.ledger_factor(heart, behavior.get("id"))
        frame["behavior"] = {
            "id": behavior.get("id"),
            "family": family,
            "describe": behavior.get("describe"),
            "outward": bool(behavior.get("outward")),
            "episode_id": episode_id,
            "synthetic": bool(synthetic),
            "p": round(p, 4),
            "ledger": round(factor, 4),
        }
        # 同一条行为（同 id、同片段）继续被抽中时，继承「已判过」标记：主人的
        # 第一条回复只记一次账；换了行为 / 换了片段就是新的一次，重新等回复。
        carry_judged = bool(
            previous.get("judged")
            and str(previous.get("id") or "") == behavior_id
            and str(previous.get("episode_id") or "") == episode_id)
        heart["last_behavior"] = {
            "id": behavior_id,
            "family": family,
            "emotion": str(dominant.get("emotion") or ""),
            "phase": str(dominant.get("phase") or ""),
            "episode_id": episode_id,
            "synthetic": bool(synthetic),
            "at": round(now, 3),
            "judged": carry_judged,
        }
        frame["inner"].append(
            "行为谱：选了「%s」（%s 家族，%s/%s；p=%.3f）"
            % (behavior.get("describe"), family or "未知",
               dominant.get("emotion") or "?", dominant.get("phase") or "?", p))
        if abs(factor - 1.0) > 1e-9:
            stats = (heart.get("behavior_ledger") or {}).get(behavior_id) or {}
            frame["inner"].append(
                "行为账本：「%s」ok=%d bad=%d → 权重×%.2f"
                % (behavior_id, int(_num(stats.get("ok"), 0)),
                   int(_num(stats.get("bad"), 0)), factor))
        if family == "silence":
            # 沉默也是一种行为：这一拍不出候选；但只有**真实来源**的沉默才立
            # 「别主动开口」。测试来源的情绪只能在心里留痕，不能压掉她对主人
            # 真实消息的回应（H09fix：合成影响真实红线）。
            frame["inner"].append("行为谱：这一拍选择不出声（沉默不是没有情绪）")
            if bool(frame["behavior"].get("synthetic")):
                frame["inner"].append(
                    "测试来源的沉默，只在心里，不压真实发言%s"
                    % episodes_mod.SYNTHETIC_MARK)
            else:
                frame["suppress_initiative"] = True
        elif family in ("speak", "quiet"):
            speech_spec = _behavior_spec(behavior, dominant, episode_id, synthetic)
            frame["specs"].append(speech_spec)
    # [S7] care.plan                             H16/H17
    # 只从真实感知推断「他现在怎么了」，再映射到现有能力（关心话 / 安静陪 /
    # 有偏好记忆才放歌 / 授权了才只读看一眼）。同一个需要在同一段情绪里只在
    # **刚出现**时关心一次：care_held 记着它，需求消失才删 —— 这是边沿触发，
    # 不是冷却数字。整拍合成 / 主导片段合成一律不产出候选（测试输入永不外显）。
    #
    # H17 情绪交叉：主导片段还气着 / 还委屈着（anger/hurt，未软化也未到余味）时，
    # 关心不外显，先憋进 care_held（said=False）；等片段进 softening / 结束后，
    # 下一次 afterthought 拍再把「当时看到的事实」带进那一句的参考里并标 said。
    # 冷战破防是唯一例外：同一段冷战弧线里，熬夜 / 累了 + affection 不低时允许
    # 一次关心 speak（形态 mono），arc 不动，下一次继续冷 —— 结构标记
    # care_break_at = arc.opened_at，不用任何冷却时间。
    if not sig.get("synthetic_only"):
        needs = care_mod.infer_needs(sig)
        dominant_now = frame.get("dominant") \
            if isinstance(frame.get("dominant"), dict) else {}
        care_episode = str(dominant_now.get("episode_id") or "")
        care_synthetic = (_episode_synthetic(heart, care_episode)
                          if care_episode else False)
        if needs and care_synthetic:
            frame["inner"].append(
                "测试来源的情绪：关心的念头只在心里，不外显%s"
                % episodes_mod.SYNTHETIC_MARK)
            needs = []
        if needs:
            for need in needs:
                need["episode_id"] = care_episode
                need["synthetic"] = bool(care_synthetic)
        current_keys = {(str(need["id"]), care_episode) for need in needs}
        if care_mod.conflict_holding(frame):
            # 1) 气头上：关心先憋着，一条候选都不出。
            fresh_held = care_mod.hold(heart, needs, care_episode, now)
            for need in needs:
                label = care_mod.NEED_LABELS.get(need["id"], need["id"])
                if need["id"] in fresh_held:
                    frame["inner"].append(
                        "冷着，先把关心记在心里：%s（%s；先不说）"
                        % (label, "；".join(need.get("evidence") or [])))
                else:
                    frame["inner"].append(
                        "为他着想：%s还憋着（气还没消，不重复提）" % label)
            # 3) 冷战破防：熬夜 / 累了 + affection 不低 → 允许一次关心 speak。
            #    「不理你」是持续状态（H11/H12）：态中不破防，压制一直有效。
            #    行为谱选了沉默（H07「沉默也是情绪」）：这一拍完全不破防，不占本段冷战的额度。
            behavior_silent = (str((frame.get("behavior") or {}).get("family") or "")
                               == "silence")
            break_blocked = (care_synthetic or behavior_silent
                             or bool(sig.get("silent_until_hit")))
            break_need = None if break_blocked else care_mod.cold_break_need(
                heart, heart.get("arc"), sig.get("affection"), needs)
            if break_need is not None:
                spec = care_mod.breakthrough_spec(
                    break_need, care_episode, care_synthetic)
                frame["specs"].append(spec)
                # 「破防」＝这一次关心压过这一拍的沉默；只清 silence，S9 的陪伴
                # 约束与 choice 的其它门照旧。
                frame["suppress_initiative"] = False
                care_mod.mark_break(heart, heart.get("arc"), now)
                care_mod.mark_said(heart, break_need["id"], care_episode, now)
                frame["inner"].append(
                    "破防：冷战里没忍住，关心用 mono 说一小句：%s（%s）"
                    % (spec["heart"]["behavior"]["describe"],
                       "；".join(break_need.get("evidence") or [])))
            care_mod.prune_held(heart, current_keys)
        else:
            # 2) 还没说完的关心遇到 afterthought 拍：带进这一句的参考里并标 said。
            #    这一拍有没有新的需要都要先看（和好后的第一次 afterthought 正是
            #    把憋着的话带出来的时机）。
            shape_now = frame.get("shape") \
                if isinstance(frame.get("shape"), dict) else {}
            if (str(shape_now.get("id") or "") == "afterthought"
                    and speech_spec is not None):
                frame["inner"].extend(
                    care_mod.emit_held(speech_spec, heart, now))
            if needs:
                held = [item for item in heart.get("care_held") or []
                        if isinstance(item, dict)]
                held_keys = {(str(item.get("need") or ""),
                              str(item.get("episode_id") or "")) for item in held}
                for item in held:
                    if (str(item.get("need") or ""),
                            str(item.get("episode_id") or "")) in current_keys:
                        item["last_at"] = round(now, 3)
                fresh = [need for need in needs
                         if (need["id"], care_episode) not in held_keys]
                for need in needs:
                    key = (need["id"], care_episode)
                    if key in held_keys:
                        label = care_mod.NEED_LABELS.get(need["id"], need["id"])
                        if any(care_mod._key(item) == key
                               and item.get("said") is not True for item in held):
                            frame["inner"].append(
                                "为他着想：%s还憋着，等一个合适的时机再说" % label)
                        else:
                            frame["inner"].append(
                                "为他着想：%s还在，已经记在心里（不重复劝）" % label)
                care_specs = care_mod.plan(
                    fresh, frame, frame["traits"],
                    rng_for(int(max(0.0, now)), "care"))
                if care_specs:
                    frame["specs"].extend(care_specs)
                    for need in fresh:
                        frame["inner"].append(care_mod.describe_need(need))
                    for spec in care_specs:
                        frame["inner"].append(
                            "关心候选：%s（%s）"
                            % (spec["action"],
                               str((spec.get("heart") or {}).get("behavior", {})
                                   .get("describe") or "")))
                    for need in fresh:
                        heart.setdefault("care_held", []).append({
                            "need": need["id"],
                            "episode_id": care_episode,
                            "first_at": round(now, 3),
                            "last_at": round(now, 3),
                            "said": True,
                            "evidence": list(need.get("evidence") or []),
                        })
            # 没有任何需要成立时：说过的关心作废；还没说出口的憋着的那条留到
            # 来源片段消失（H17：等下一次 afterthought），不用时间阈值。
            care_mod.prune_held(heart, current_keys)
        heart["care_held"] = (heart.get("care_held") or [])[:MAX_CARE_HELD]
    # [S8] shape.select + beats                  H09/H10
    # 只有「说出口」的行为才有话语形态：quiet 只是心里记账，沉默行为本来就没有 spec。
    # 形态只描述长短 / 停顿 / 语气，instruction 随 spec 的心层标签一路到出口的参考文本。
    if (speech_spec is not None and beat_taken is None
            and str((frame.get("behavior") or {}).get("family") or "") == "speak"):
        shape, shape_notes = shape_mod.select_with_notes(
            frame, frame["behavior"], frame["traits"], frame["tier"],
            rng_for(int(max(0.0, now)), "shape"))
        frame["inner"].extend(shape_notes)
        frame["shape"] = {key: shape[key] for key in
                          ("id", "beats", "instruction")}
        if shape["id"] == "silent":
            # 「把话咽回去」等价于沉默：这条候选不成立；同样只有真实来源才立
            # 沉默标记。测试来源的咽话只是心里的一段，不压真实发言（H09fix）。
            frame["specs"] = [spec for spec in frame["specs"] if spec is not speech_spec]
            frame["inner"].append("形态：这一拍把话咽回去了（silent，不出声）")
            if bool(frame["behavior"].get("synthetic")):
                frame["inner"].append(
                    "测试来源的沉默，只在心里，不压真实发言%s"
                    % episodes_mod.SYNTHETIC_MARK)
            else:
                frame["suppress_initiative"] = True
        else:
            speech_spec["heart"]["shape"] = {
                key: shape[key] for key in ("id", "beats", "instruction")}
            # H15 外漏档 2：话真说出口时，把「刚翻了以前的聊天」写进内部 reference；
            # 先写再排多拍，后续拍的 reason 也会带上同一个由头。
            thought_note_used = _append_thought_note(
                frame, speech_spec, thought_note) or thought_note_used
            frame["inner"].append(
                "形态：%s（%s）" % (shape["id"], shape["instruction"]))
            plan = shape.get("plan") if isinstance(shape.get("plan"), dict) else {}
            if plan.get("defer_first"):
                # afterthought：这一拍先不说，唯一那一拍排进队列等话题空档。
                frame["specs"] = [spec for spec in frame["specs"]
                                  if spec is not speech_spec]
                scheduled = _schedule_beats(heart, speech_spec, shape, now, frame)
                frame["inner"].append(
                    "形态：afterthought 延后，%d 拍等话题空档再说" % scheduled
                    if scheduled else "形态：afterthought 没有排上拍（来源不适合）")
            elif plan.get("beats"):
                scheduled = _schedule_beats(heart, speech_spec, shape, now, frame)
                if scheduled:
                    frame["inner"].append(
                        "多拍：第一拍现在说，还有 %d 拍排队（到点再补）" % scheduled)
    if thought_note and not thought_note_used:
        frame["inner"].append("外漏档：这一拍没有要说的，先记心里")
    # [S9] companion 映射                        H13
    # 陪伴 action → 约束（ebb_tide 不主动开口 / shallow_reef 形态上限 / storm_surge
    # 允许 outpour / seek_harbor 偏向求安抚）+ 按主导片段给出可选的心情工具建议；
    # 陪伴连续回暖且弧线还开着时，把动量往降温侧推一点。只写 frame / arc，不动作。
    frame["inner"].extend(companion_mod.apply(heart, frame, sig, now))
    # [S10] thoughts.select                      H14
    # 上一拍的只读结果先回灌（只写 inner，不改这一拍的选择）；这一拍按主导片段
    # 挑最多 2 条心思请求，交给宿主下一拍只读执行。请求每拍重写，不追加，
    # 宿主取走后即清 —— 不会越积越多。
    thought_results = sig.get("thought_results")
    thought_results = thought_results if isinstance(thought_results, list) else []
    if thought_results:
        frame["inner"].append(thoughts_mod.describe_results(thought_results))
    requests = thoughts_mod.select(
        heart, frame, frame["traits"],
        rng_for(int(max(0.0, now)), "thoughts"))
    if requests:
        # 有新选择就整批换掉（宿主每拍取走即清，不会堆积）；没有新选择时保留
        # 之前没被取走的真实请求（例如探针清理后仍待宿主执行的那条）。
        for request in requests:
            request["created_at"] = round(now, 3)
        heart["thought_requests"] = requests
    pending = [item for item in heart.get("thought_requests") or []
               if isinstance(item, dict)]
    frame["thought_requests"] = [dict(item) for item in pending]
    for request in requests:
        frame["inner"].append(thoughts_mod.describe_request(request))
    # [S11] 组装 frame

    heart["last_step_at"] = round(now, 3)
    frame["inner"].append("心层就位：%d 段情绪在心里" % len(heart["episodes"]))
    if sig.get("anger_point_hit"):
        frame["inner"].append("signals: anger_point_hit=True")
    if str(sig.get("situation_category") or ""):
        frame["inner"].append("signals: situation_category=%s" % sig["situation_category"])

    # [S11] 组装 frame：dominant（最强一段）/ blend（全部）      H04
    frame["dominant"], frame["blend"] = episodes_mod.summarize(heart)

    # [S11] 合成输入永不外显：按来源拦截明面候选（整拍合成 / 候选标了合成 /
    # 来自合成片段；见函数注释与模块文档里的后续片义务）。
    _drop_synthetic_outward(frame, heart, sig)
    return heart, frame
