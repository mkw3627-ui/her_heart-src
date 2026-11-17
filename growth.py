# -*- coding: utf-8 -*-
"""成长账本（编排层，允许文件 IO）—— 经验 → 证据门槛 → 倾向。

搬自「为她所想」growth_ledger.py（V0.1.28），适配进「她的心」：

* 账本状态独立落在 ``her_heart/data/experience_growth_v1.json``，
  与 ``state.json`` / ``decision_log.jsonl`` / ``inner_log.jsonl`` **互不影响**；
* 经验只追加、不静默改写；后来的澄清/纠正另记一条并保留原记录；
* 倾向状态只由证据门槛计算（数量 / 不同天数 / 可靠度 / 反证），调用方不能直接设；
* 成长限速；稳定核心额外要求显式确认；主人可硬删除，模型只能软撤回；
* **只写本地账本，不写记忆库、不联网**。

新增 ``record_choice_tick``：把选择引擎每一轮的 do / ask / log 结果写成
真实经验，并记一条决策（引用这些经验），修好「她的抉择 → 她的成长经验」
这条原本断掉的链路。任何写失败都只进 ``errors``，绝不影响决策主流程。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCHEMA = "wtsx.experience_growth.v1"
VERSION = 1
MAX_FILE_BYTES = 2_000_000
MAX_EXPERIENCES = 600
MAX_REINTERPRETATIONS = 600
MAX_TENDENCIES = 120
MAX_DECISIONS = 300
MAX_AUDIT = 400
DAILY_EXPERIENCE_BUDGET = 40
DAILY_STATUS_CHANGE_BUDGET = 6
DEDUP_WINDOW_SECONDS = 86_400

SOURCES = {
    # source → 证据门槛用的可靠度（不是对内容意义的判断）
    "owner_chat": 0.9,
    "shared_activity": 0.9,
    "self_action": 0.85,
    "environment": 0.7,
    "companion_event": 0.75,
    "self_reflection": 0.6,
    "web_content": 0.2,
}
SPEECH_MODES = {"literal", "quote", "joke", "roleplay", "hypothetical", "instruction", "unknown"}
NON_EVIDENTIAL_MODES = {"quote", "joke", "roleplay", "hypothetical"}
VALIDITY = {"past_event", "ongoing_state", "commitment", "tool_result"}
DIMENSIONS = {"trust_relationship", "interest_curiosity", "caution_style", "value_judgement",
              "expression_timing", "habit_method", "language_style", "self_identity"}
LAYERS = {"growable", "stable_core"}
REINTERPRET_KINDS = {"clarified", "corrected", "apology", "trust_rebuilt", "reconsidered",
                     "evidence_contradicts", "evidence_supports"}
SIGNIFICANCE = {"low", "medium", "high"}
SENSITIVITY = {"normal", "sensitive"}
OUTCOMES = {"pending", "succeeded", "failed", "abandoned", "deferred"}
ONGOING_DEFAULT_TTL = 15 * 60

# 证据门槛：状态是算出来的，调用方不能直接设。
GATE = {
    "growable": {"emerging": (2, 1, 1.4), "established": (4, 3, 2.8)},
    "stable_core": {"emerging": (4, 3, 2.8), "established": (8, 14, 6.0)},
}
STABLE_CORE_MIN_DAYS_BETWEEN_CHANGES = 7

# 动作家族 → 成长维度（只用于自动汇总倾向）
TENDENCY_DIMENSION = {
    "speak": "expression_timing",
    "music": "interest_curiosity",
    "memory": "habit_method",
    "mood": "habit_method",
    "goal": "habit_method",
}


class GrowthError(ValueError):
    """账本拒绝写入 / 状态不合法。"""


# ══════════════════════════════════════════════════════════════════════
# 文本与安全工具（原依赖 contracts / sensitive_guard，这里内联）
# ══════════════════════════════════════════════════════════════════════

_SECRET_RE = re.compile(
    r"(?:https?://|bearer\s|api[_ -]?key\b|password\b|passwd\b|token\s*[=:]|secret\s*[=:])",
    re.I,
)
_SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("phone_number", re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")),
    ("phone_number", re.compile(r"(?<!\d)0\d{2,3}-\d{7,8}(?!\d)")),
    ("email_address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("national_id", re.compile(
        r"(?<!\d)\d{6}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)")),
    ("bank_card", re.compile(r"(?<!\d)(?:\d[ -]?){15,18}\d(?!\d)")),
    ("credential", re.compile(r"(?i)(?:password|passwd|pwd|token|api[_ -]?key|secret|验证码|密码|口令)\s*[:：=是为]\s*\S{3,}")),
    ("credential", re.compile(r"(?i)\b(?:sk|pk|ghp|xox[abp])[-_][A-Za-z0-9]{12,}")),
    ("precise_address", re.compile(
        r"[一-鿿]{2,}(?:省|市|区|县)[一-鿿0-9]{1,20}(?:路|街|道|巷|弄|村)[0-9一二三四五六七八九十]{1,6}(?:号|栋|幢)")),
    ("precise_address", re.compile(r"(?:\d{1,4}(?:号楼|栋|幢|单元)\s*\d{1,5}(?:室|号))")),
    ("health_medical", re.compile(
        r"(?:确诊|诊断为|患有|得了|病历|处方|服用|吃药|住院|手术|抑郁症|焦虑症|癌|艾滋|HIV|怀孕|流产|精神科|心理咨询)")),
    ("sexual_or_intimate", re.compile(r"(?:性取向|性生活|裸照|私密照)")),
    ("finance_private", re.compile(r"(?:工资是|月薪|年薪|欠款|贷款\s*\d|存款\s*\d|银行卡号)")),
    ("government_id", re.compile(r"(?:身份证号|护照号|驾驶证号|社保号)")),
)


def screen_sensitive(texts) -> dict[str, Any]:
    """保守的内容筛查：命中只返回类别名，不返回匹配原文。"""
    found: list[str] = []
    for value in texts:
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            sub = screen_sensitive(value)
            found.extend(c for c in sub["categories"] if c not in found)
            continue
        text = str(value)
        if not text:
            continue
        for category, pattern in _SENSITIVE_PATTERNS:
            if category not in found and pattern.search(text):
                found.append(category)
    return {"sensitive": bool(found), "categories": found}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def clean_text(value: Any, limit: int = 320, *, reject_secrets: bool = False) -> str:
    text = " ".join(str(value or "").split()).strip()[:limit]
    if reject_secrets and _SECRET_RE.search(text):
        return ""
    return text


def _compact(value: Any, *, depth: int = 0) -> Any:
    if depth > 6:
        return "[truncated]"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return round(value, 5)
    if isinstance(value, str):
        return clean_text(value, 800)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in list(value.items())[:64]:
            name = clean_text(key, 80)
            if name:
                out[name] = _compact(item, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple, set)):
        return [_compact(x, depth=depth + 1) for x in list(value)[:48]]
    return clean_text(value, 160)


def digest(value: Any, length: int = 24) -> str:
    raw = json.dumps(_compact(value), ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:max(8, min(64, length))]


def parse_time(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (ValueError, OverflowError):
            return 0.0
    return 0.0


def _empty() -> dict[str, Any]:
    return {"schema": SCHEMA, "version": VERSION, "revision": 0,
            "experiences": [], "reinterpretations": [], "tendencies": [],
            "decisions": [], "audit": [], "counters": {}}


def _enum(value: Any, allowed: set[str], field: str, default: str | None = None) -> str:
    text = str(value or "").strip()
    if not text and default is not None:
        return default
    if text not in allowed:
        raise GrowthError("invalid_" + field)
    return text


def _text(value: Any, limit: int, field: str, *, required: bool = True) -> str:
    text = clean_text(value, limit, reject_secrets=True)
    if required and not text:
        raise GrowthError("empty_or_rejected_" + field)
    if any(c in text for c in "<>`"):
        raise GrowthError("invalid_characters_" + field)
    return text


def _tags(value: Any) -> list[str]:
    out: list[str] = []
    for raw in list(value or [])[:8]:
        tag = clean_text(raw, 32).casefold()
        if tag and tag not in out:
            out.append(tag)
    return out


def _ids(value: Any, limit: int = 12) -> list[str]:
    out: list[str] = []
    for raw in list(value or [])[:limit]:
        item = clean_text(raw, 24)
        if re.fullmatch(r"[0-9a-f]{8,24}", item or "") and item not in out:
            out.append(item)
    return out


def _day(epoch: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(epoch))


class GrowthLedger:
    """经验 / 倾向 / 决策的本地账本（append-only 经验，原子替换落盘）。"""

    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self._clock = clock
        self._lock = threading.RLock()
        self._state = self._load()

    # ------------------------------------------------------------ storage
    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return _empty()
        if self.path.stat().st_size > MAX_FILE_BYTES:
            raise GrowthError("growth_store_too_large")
        try:
            value = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError) as exc:
            raise GrowthError("growth_store_corrupt") from exc
        if not isinstance(value, dict) or value.get("schema") != SCHEMA or value.get("version") != VERSION:
            raise GrowthError("growth_store_schema_mismatch")
        clean = _empty()
        for key in ("experiences", "reinterpretations", "tendencies", "decisions", "audit"):
            rows = value.get(key, [])
            if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
                raise GrowthError("growth_store_invalid_" + key)
            clean[key] = rows
        clean["revision"] = max(0, int(value.get("revision") or 0))
        clean["counters"] = value.get("counters") if isinstance(value.get("counters"), dict) else {}
        return clean

    def _change(self, writer: Callable[[dict[str, Any]], Any]) -> Any:
        with self._lock:
            candidate = json.loads(json.dumps(self._state, ensure_ascii=False))
            result = writer(candidate)
            candidate["revision"] += 1
            for key, limit in (("experiences", MAX_EXPERIENCES), ("reinterpretations", MAX_REINTERPRETATIONS),
                               ("tendencies", MAX_TENDENCIES), ("decisions", MAX_DECISIONS),
                               ("audit", MAX_AUDIT)):
                candidate[key] = candidate[key][-limit:]
            temp = self.path.with_suffix(self.path.suffix + ".tmp")
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temp.write_text(json.dumps(candidate, ensure_ascii=False, separators=(",", ":")),
                                encoding="utf-8")
                os.replace(temp, self.path)
            except OSError:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            self._state = candidate
            return result

    def _audit(self, state: dict[str, Any], action: str, target: str, **meta: Any) -> None:
        state["audit"].append({"at": utc_now(), "epoch": self._clock(), "action": action,
                               "target": target, **{k: v for k, v in meta.items() if v is not None}})

    def _bump(self, state: dict[str, Any], name: str) -> int:
        key = name + ":" + _day(self._clock())
        counters = {k: v for k, v in state["counters"].items()
                    if k.rsplit(":", 1)[-1] >= _day(self._clock() - 3 * 86400)}
        counters[key] = int(counters.get(key) or 0) + 1
        state["counters"] = counters
        return counters[key]

    def _count_today(self, state: dict[str, Any], name: str) -> int:
        return int(state["counters"].get(name + ":" + _day(self._clock())) or 0)

    # -------------------------------------------------------- experiences
    def record_experience(self, *, what_happened: str, source: str, speech_mode: str = "literal",
                          appraisal: str = "", significance: str = "medium",
                          occurred_at: str = "", actors: list[str] | None = None,
                          tags: list[str] | None = None, evidence_refs: list[str] | None = None,
                          evidence_confidence: float = 0.7, validity: str = "past_event",
                          valid_minutes: int = 0, sensitivity: str = "normal",
                          allow_sensitive: bool = False) -> dict[str, Any]:
        """存一条"模型自己决定值得记住"的经历（appraisal 原样保存，不代写）。"""
        summary = _text(what_happened, 300, "what_happened")
        source = _enum(source, set(SOURCES), "source")
        mode = _enum(speech_mode, SPEECH_MODES, "speech_mode", "unknown")
        sig = _enum(significance, SIGNIFICANCE, "significance", "medium")
        valid = _enum(validity, VALIDITY, "validity", "past_event")
        sens = _enum(sensitivity, SENSITIVITY, "sensitivity", "normal")
        appraisal_text = _text(appraisal, 300, "appraisal", required=False)
        detected = screen_sensitive([summary, appraisal_text, list(actors or []),
                                     list(tags or []), list(evidence_refs or [])])
        if detected["sensitive"]:
            sens = "sensitive"
        if sens == "sensitive" and not allow_sensitive:
            raise GrowthError("sensitive_experience_requires_owner_authorization:"
                              + ",".join(detected["categories"] or ["declared"]))
        now = self._clock()
        occurred = parse_time(occurred_at) if occurred_at else now
        if not occurred or occurred > now + 120:
            raise GrowthError("invalid_occurred_at")
        confidence = max(0.0, min(1.0, float(evidence_confidence)))
        actors_clean = [clean_text(a, 40) for a in list(actors or [])[:6] if clean_text(a, 40)]
        refs = [clean_text(r, 160) for r in list(evidence_refs or [])[:8] if clean_text(r, 160)]
        fingerprint = digest({"s": summary, "src": source, "a": sorted(actors_clean)}, 20)

        def writer(state: dict[str, Any]) -> dict[str, Any]:
            for row in reversed(state["experiences"]):
                if row.get("fingerprint") == fingerprint and now - float(row.get("recorded_epoch") or 0) < DEDUP_WINDOW_SECONDS:
                    return {**row, "deduplicated": True}
            if self._count_today(state, "experience") >= DAILY_EXPERIENCE_BUDGET:
                raise GrowthError("daily_experience_budget_reached")
            self._bump(state, "experience")
            ttl = 0
            if valid == "ongoing_state":
                ttl = max(2, min(240, int(valid_minutes or 0) or ONGOING_DEFAULT_TTL // 60)) * 60
            row = {
                "id": uuid.uuid4().hex[:16], "fingerprint": fingerprint,
                "occurred_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(occurred)),
                "occurred_epoch": occurred, "recorded_at": utc_now(), "recorded_epoch": now,
                "source": source, "source_reliability": SOURCES[source], "speech_mode": mode,
                "counts_as_evidence": mode not in NON_EVIDENTIAL_MODES and source != "web_content",
                "what_happened": summary, "actors": actors_clean, "tags": _tags(tags),
                "evidence_refs": refs, "evidence_confidence": round(confidence, 3),
                "appraisal_at_the_time": appraisal_text,
                "appraisal_author": "native_model" if appraisal_text else "",
                "significance": sig, "validity": valid,
                "valid_until_epoch": now + ttl if ttl else 0, "sensitivity": sens,
                "retracted": False,
            }
            state["experiences"].append(row)
            self._audit(state, "experience_recorded", row["id"], source=source, mode=mode)
            return dict(row)
        return self._change(writer)

    def reinterpret(self, *, experience_id: str, kind: str, note: str,
                    new_appraisal: str = "", evidence_refs: list[str] | None = None,
                    caused_by_experience_id: str = "") -> dict[str, Any]:
        """后来的理解另记一条，不编辑原记录。"""
        kind = _enum(kind, REINTERPRET_KINDS, "kind")
        note_text = _text(note, 300, "note")
        appraisal = _text(new_appraisal, 300, "new_appraisal", required=False)
        refs = [clean_text(r, 160) for r in list(evidence_refs or [])[:8] if clean_text(r, 160)]
        detected = screen_sensitive([note_text, appraisal, refs])
        if detected["sensitive"]:
            raise GrowthError("sensitive_experience_requires_owner_authorization:"
                              + ",".join(detected["categories"]))

        def writer(state: dict[str, Any]) -> dict[str, Any]:
            target = next((x for x in state["experiences"] if x.get("id") == experience_id), None)
            if target is None:
                raise GrowthError("experience_not_found")
            if caused_by_experience_id and not any(x.get("id") == caused_by_experience_id for x in state["experiences"]):
                raise GrowthError("cause_experience_not_found")
            row = {"id": uuid.uuid4().hex[:16], "experience_id": experience_id, "kind": kind,
                   "note": note_text, "new_appraisal": appraisal, "evidence_refs": refs,
                   "caused_by_experience_id": caused_by_experience_id or "",
                   "at": utc_now(), "epoch": self._clock(), "author": "native_model",
                   "original_preserved": True}
            state["reinterpretations"].append(row)
            self._audit(state, "experience_reinterpreted", experience_id, kind=kind)
            self._recompute_all(state)
            return dict(row)
        return self._change(writer)

    def retract_experience(self, *, experience_id: str, reason: str) -> dict[str, Any]:
        """模型侧软撤回（例如认错了），记录仍保留可审计。"""
        why = _text(reason, 200, "reason")

        def writer(state: dict[str, Any]) -> dict[str, Any]:
            target = next((x for x in state["experiences"] if x.get("id") == experience_id), None)
            if target is None:
                raise GrowthError("experience_not_found")
            target["retracted"] = True
            target["retracted_reason"] = why
            target["retracted_at"] = utc_now()
            self._audit(state, "experience_retracted", experience_id)
            self._recompute_all(state)
            return {"id": experience_id, "retracted": True, "record_kept_for_history": True}
        return self._change(writer)

    def owner_delete_experience(self, *, experience_id: str) -> dict[str, Any]:
        """主人隐私删除：删内容，只留一条不含内容的审计行。"""
        def writer(state: dict[str, Any]) -> dict[str, Any]:
            before = len(state["experiences"])
            state["experiences"] = [x for x in state["experiences"] if x.get("id") != experience_id]
            if len(state["experiences"]) == before:
                raise GrowthError("experience_not_found")
            state["reinterpretations"] = [x for x in state["reinterpretations"]
                                          if x.get("experience_id") != experience_id]
            for t in state["tendencies"]:
                t["supporting_experience_ids"] = [i for i in t.get("supporting_experience_ids", []) if i != experience_id]
                t["contradicting_experience_ids"] = [i for i in t.get("contradicting_experience_ids", []) if i != experience_id]
            self._audit(state, "owner_deleted_experience", experience_id, content_removed=True)
            self._recompute_all(state)
            return {"deleted": True, "id": experience_id}
        return self._change(writer)

    # --------------------------------------------------------- tendencies
    def _experience_effective(self, state: dict[str, Any], exp: dict[str, Any]) -> dict[str, Any]:
        """一条经历在重新理解之后的"有效状态"。"""
        if exp.get("retracted"):
            return {"usable": False, "why": "retracted"}
        if not exp.get("counts_as_evidence"):
            return {"usable": False, "why": "non_evidential_" + str(exp.get("speech_mode") or exp.get("source"))}
        later = [r for r in state["reinterpretations"] if r.get("experience_id") == exp.get("id")]
        kinds = [r.get("kind") for r in later]
        if any(k in {"corrected", "evidence_contradicts"} for k in kinds[-1:]):
            return {"usable": False, "why": "later_corrected"}
        weight = float(exp.get("source_reliability") or 0.5) * float(exp.get("evidence_confidence") or 0.5)
        if any(k in {"clarified", "apology", "trust_rebuilt"} for k in kinds):
            weight *= 0.5  # 原记录仍在，只是对旧理解的权重减半
        if exp.get("significance") == "high":
            weight *= 1.25
        elif exp.get("significance") == "low":
            weight *= 0.7
        return {"usable": True, "weight": weight, "day": _day(float(exp.get("occurred_epoch") or 0))}

    def _gate(self, state: dict[str, Any], t: dict[str, Any]) -> dict[str, Any]:
        by_id = {x.get("id"): x for x in state["experiences"]}
        support = [self._experience_effective(state, by_id[i]) for i in t.get("supporting_experience_ids", []) if i in by_id]
        contra = [self._experience_effective(state, by_id[i]) for i in t.get("contradicting_experience_ids", []) if i in by_id]
        usable = [s for s in support if s.get("usable")]
        weight = sum(s["weight"] for s in usable) - sum(c["weight"] for c in contra if c.get("usable"))
        days = len({s["day"] for s in usable})
        gate = GATE[t.get("layer") or "growable"]
        level = "candidate"
        for name in ("emerging", "established"):
            need_n, need_days, need_w = gate[name]
            if len(usable) >= need_n and days >= need_days and weight >= need_w:
                level = name
        if t.get("layer") == "stable_core" and level == "established" and not t.get("model_confirmed_core"):
            level = "emerging"
        return {"level": level, "usable_support": len(usable), "distinct_days": days,
                "weight": round(weight, 3), "excluded_support": len(support) - len(usable),
                "contradictions": sum(1 for c in contra if c.get("usable"))}

    def _recompute_all(self, state: dict[str, Any]) -> None:
        for t in state["tendencies"]:
            if t.get("withdrawn"):
                continue
            self._apply_gate(state, t)

    def _apply_gate(self, state: dict[str, Any], t: dict[str, Any]) -> None:
        result = self._gate(state, t)
        t["evidence"] = result
        target = result["level"]
        current = t.get("status") or "candidate"
        if target == current:
            return
        order = {"candidate": 0, "emerging": 1, "established": 2}
        rising = order[target] > order[current]
        now = self._clock()
        if rising:
            if self._count_today(state, "status_change") >= DAILY_STATUS_CHANGE_BUDGET:
                t["pending_change"] = target
                return
            if t.get("layer") == "stable_core":
                last = max((float(v.get("epoch") or 0) for x in state["tendencies"] if x.get("layer") == "stable_core"
                            for v in x.get("versions", []) if v.get("to") == "established"), default=0.0)
                if target == "established" and now - last < STABLE_CORE_MIN_DAYS_BETWEEN_CHANGES * 86400:
                    t["pending_change"] = target
                    return
            # 一次只升一级，成长保持渐进。
            target = {0: "emerging", 1: "established"}[order[current]]
            self._bump(state, "status_change")
        t["versions"].append({"at": utc_now(), "epoch": now, "from": current, "to": target,
                              "reason": "evidence_gate", "evidence": dict(result)})
        t["status"] = target
        t.pop("pending_change", None)
        self._audit(state, "tendency_status_changed", t["id"], to=target)

    def propose_tendency(self, *, dimension: str, statement: str, supporting_experience_ids: list[str],
                         layer: str = "growable", tendency_id: str = "",
                         contradicting_experience_ids: list[str] | None = None,
                         model_note: str = "") -> dict[str, Any]:
        """模型提出一个可能的长期倾向并挂上真实证据；状态由门槛计算。"""
        dim = _enum(dimension, DIMENSIONS, "dimension")
        lay = _enum(layer, LAYERS, "layer", "growable")
        text = _text(statement, 200, "statement")
        note = _text(model_note, 240, "model_note", required=False)
        support = _ids(supporting_experience_ids)
        contra = _ids(contradicting_experience_ids or [])

        def writer(state: dict[str, Any]) -> dict[str, Any]:
            known = {x.get("id") for x in state["experiences"]}
            unknown = [i for i in support + contra if i not in known]
            if unknown:
                raise GrowthError("unknown_experience_ids")
            if not support:
                raise GrowthError("tendency_requires_real_experience")
            row = next((x for x in state["tendencies"] if x.get("id") == tendency_id), None) if tendency_id else None
            if row is None:
                row = next((x for x in state["tendencies"] if not x.get("withdrawn") and x.get("dimension") == dim
                            and x.get("statement", "").casefold() == text.casefold()), None)
            if row is None:
                row = {"id": uuid.uuid4().hex[:16], "created_at": utc_now(), "created_epoch": self._clock(),
                       "dimension": dim, "layer": lay, "statement": text, "status": "candidate",
                       "supporting_experience_ids": [], "contradicting_experience_ids": [],
                       "versions": [{"at": utc_now(), "epoch": self._clock(), "from": "", "to": "candidate",
                                     "reason": "model_proposed"}],
                       "model_notes": [], "author": "native_model", "withdrawn": False,
                       "model_confirmed_core": False}
                state["tendencies"].append(row)
            if row.get("layer") != lay:
                raise GrowthError("layer_change_requires_new_tendency")
            row["supporting_experience_ids"] = list(dict.fromkeys(row["supporting_experience_ids"] + support))[-24:]
            row["contradicting_experience_ids"] = list(dict.fromkeys(row["contradicting_experience_ids"] + contra))[-24:]
            if note:
                row["model_notes"] = (row.get("model_notes") or [])[-7:] + [{"at": utc_now(), "note": note}]
            self._apply_gate(state, row)
            self._audit(state, "tendency_evidence_linked", row["id"], n=len(support))
            return dict(row)
        return self._change(writer)

    def confirm_core(self, *, tendency_id: str, note: str) -> dict[str, Any]:
        """稳定核心倾向需要一次显式确认。"""
        reason = _text(note, 240, "note")

        def writer(state: dict[str, Any]) -> dict[str, Any]:
            row = next((x for x in state["tendencies"] if x.get("id") == tendency_id), None)
            if row is None or row.get("layer") != "stable_core":
                raise GrowthError("stable_core_tendency_not_found")
            row["model_confirmed_core"] = True
            row["model_notes"] = (row.get("model_notes") or [])[-7:] + [{"at": utc_now(), "note": reason}]
            self._apply_gate(state, row)
            return dict(row)
        return self._change(writer)

    def withdraw_tendency(self, *, tendency_id: str, reason: str) -> dict[str, Any]:
        why = _text(reason, 200, "reason")

        def writer(state: dict[str, Any]) -> dict[str, Any]:
            row = next((x for x in state["tendencies"] if x.get("id") == tendency_id), None)
            if row is None:
                raise GrowthError("tendency_not_found")
            row["versions"].append({"at": utc_now(), "epoch": self._clock(), "from": row.get("status"),
                                    "to": "withdrawn", "reason": why})
            row["withdrawn"] = True
            row["status"] = "withdrawn"
            self._audit(state, "tendency_withdrawn", tendency_id)
            return dict(row)
        return self._change(writer)

    # ---------------------------------------------------------- decisions
    def log_decision(self, *, summary: str, referenced_ids: list[str], choice: str,
                     outcome: str = "pending", decision_id: str = "", outcome_note: str = "") -> dict[str, Any]:
        """模型记下"这次选择用了哪些历史"，以及后来真实结果如何。"""
        out = _enum(outcome, OUTCOMES, "outcome", "pending")
        note = _text(outcome_note, 240, "outcome_note", required=False)

        def writer(state: dict[str, Any]) -> dict[str, Any]:
            if decision_id:
                row = next((x for x in state["decisions"] if x.get("id") == decision_id), None)
                if row is None:
                    raise GrowthError("decision_not_found")
                row["outcome"] = out
                row["outcome_note"] = note
                row["outcome_at"] = utc_now()
                self._audit(state, "decision_outcome", decision_id, outcome=out)
                return dict(row)
            refs = _ids(referenced_ids)
            known = {x.get("id") for x in state["experiences"]} | {x.get("id") for x in state["tendencies"]}
            row = {"id": uuid.uuid4().hex[:16], "at": utc_now(), "epoch": self._clock(),
                   "summary": _text(summary, 200, "summary"), "choice": _text(choice, 160, "choice"),
                   "referenced_ids": [i for i in refs if i in known],
                   "unknown_references_dropped": len([i for i in refs if i not in known]),
                   "outcome": out, "outcome_note": note, "author": "native_model"}
            state["decisions"].append(row)
            self._audit(state, "decision_logged", row["id"], refs=len(row["referenced_ids"]))
            return dict(row)
        return self._change(writer)

    # ------------------------------------------------------------ queries
    def _temporal(self, exp: dict[str, Any], now: float) -> str:
        if exp.get("validity") == "ongoing_state":
            until = float(exp.get("valid_until_epoch") or 0)
            return "possibly_current_reconfirm" if until > now else "expired_not_current"
        if exp.get("validity") == "commitment":
            return "promise_not_proof_of_completion"
        if exp.get("validity") == "tool_result":
            return "past_result_tool_may_have_changed"
        return "past_event"

    def _exp_view(self, state: dict[str, Any], exp: dict[str, Any], now: float) -> dict[str, Any]:
        later = [r for r in state["reinterpretations"] if r.get("experience_id") == exp.get("id")]
        age_h = max(0.0, (now - float(exp.get("occurred_epoch") or now)) / 3600)
        return {"id": exp.get("id"), "occurred_at": exp.get("occurred_at"),
                "hours_ago": round(age_h, 1), "temporal_status": self._temporal(exp, now),
                "source": exp.get("source"), "speech_mode": exp.get("speech_mode"),
                "what_happened": exp.get("what_happened"), "actors": exp.get("actors"),
                "appraisal_at_the_time": exp.get("appraisal_at_the_time"),
                "later_understanding": [{"kind": r.get("kind"), "note": r.get("note"),
                                         "new_appraisal": r.get("new_appraisal"), "at": r.get("at")}
                                        for r in later[-3:]],
                "retracted": bool(exp.get("retracted")),
                "counts_as_evidence": bool(exp.get("counts_as_evidence")),
                "evidence_confidence": exp.get("evidence_confidence")}

    def recall(self, *, tags: list[str] | None = None, query: str = "", limit: int = 5) -> dict[str, Any]:
        """有界、按需检索（只读，无 IPC、无模型调用）。"""
        now = self._clock()
        want = set(_tags(tags))
        words = {w for w in re.split(r"[\s,，。；;、]+", clean_text(query, 120).casefold()) if len(w) >= 2}
        limit = max(1, min(8, int(limit)))
        with self._lock:
            state = json.loads(json.dumps(self._state, ensure_ascii=False))

        def score(exp: dict[str, Any]) -> float:
            if exp.get("sensitivity") == "sensitive":
                return -1
            s = 2.0 * len(want & set(exp.get("tags") or []))
            text = (exp.get("what_happened") or "").casefold()
            s += sum(1.0 for w in words if w in text)
            if s <= 0:
                return 0
            s += {"high": 1.0, "medium": 0.4, "low": 0.0}.get(exp.get("significance"), 0)
            s += max(0.0, 1.0 - (now - float(exp.get("occurred_epoch") or 0)) / (30 * 86400))
            return s

        ranked = sorted((e for e in state["experiences"] if score(e) > 0), key=score, reverse=True)[:limit]
        tend = [t for t in state["tendencies"] if not t.get("withdrawn") and t.get("status") in {"emerging", "established"}
                and (not want or any(i in {e.get("id") for e in ranked} for i in t.get("supporting_experience_ids", []))
                     or not ranked)]
        tend.sort(key=lambda t: {"established": 0, "emerging": 1}.get(t.get("status"), 2))
        return {"schema": SCHEMA + ".recall", "read_only": True,
                "experiences": [self._exp_view(state, e, now) for e in ranked],
                "related_tendencies": [self._tendency_view(t) for t in tend[:4]],
                "matched": len(ranked),
                "past_events_are_not_current_state": True,
                "advisory_only_native_model_decides": True,
                "no_fixed_action_mapping": True}

    @staticmethod
    def _tendency_view(t: dict[str, Any]) -> dict[str, Any]:
        return {"id": t.get("id"), "dimension": t.get("dimension"), "layer": t.get("layer"),
                "statement": t.get("statement"), "status": t.get("status"),
                "evidence": t.get("evidence"), "pending_change": t.get("pending_change"),
                "since": t.get("created_at"),
                "history": [{"to": v.get("to"), "at": v.get("at"), "reason": v.get("reason")}
                            for v in (t.get("versions") or [])[-4:]]}

    def layers_brief(self) -> dict[str, Any]:
        """稳定层 / 可成长层的小结。"""
        with self._lock:
            tendencies = [t for t in self._state["tendencies"] if not t.get("withdrawn")]
        core = [t for t in tendencies if t.get("layer") == "stable_core" and t.get("status") == "established"]
        grow = [t for t in tendencies if t.get("layer") == "growable" and t.get("status") in {"emerging", "established"}]
        grow.sort(key=lambda t: {"established": 0, "emerging": 1}.get(t.get("status"), 2))
        return {
            "stable_core": {"host_original_persona_is_authoritative": True,
                            "experience_backed_core_statements": [
                                {"id": t["id"], "statement": t.get("statement")} for t in core[:4]]},
            "growable": [{"id": t["id"], "dimension": t.get("dimension"), "statement": t.get("statement"),
                          "status": t.get("status")} for t in grow[:5]],
            "candidates_waiting_for_evidence": sum(1 for t in tendencies if t.get("status") == "candidate"),
            "explain_layers": {"stable_core": "长期稳定的特点", "growable": "最近经历中逐渐形成的倾向",
                               "instant": "只是当前情绪或暂时反应"},
        }

    def snapshot(self, *, limit: int = 40) -> dict[str, Any]:
        """只投影真实保存的记录。"""
        now = self._clock()
        with self._lock:
            state = json.loads(json.dumps(self._state, ensure_ascii=False))
        exps = [e for e in state["experiences"] if e.get("sensitivity") != "sensitive"]
        decisions = state["decisions"][-limit:]
        verified = {}
        for d in state["decisions"]:
            for ref in d.get("referenced_ids", []):
                v = verified.setdefault(ref, {"used": 0, "succeeded": 0, "failed": 0})
                v["used"] += 1
                if d.get("outcome") == "succeeded":
                    v["succeeded"] += 1
                elif d.get("outcome") == "failed":
                    v["failed"] += 1
        tendencies = []
        for t in state["tendencies"]:
            view = self._tendency_view(t)
            view["later_behaviour"] = verified.get(t.get("id"), {"used": 0, "succeeded": 0, "failed": 0})
            view["supporting_experience_ids"] = t.get("supporting_experience_ids", [])
            view["model_notes"] = (t.get("model_notes") or [])[-3:]
            view["verification"] = ("behaviour_observed" if view["later_behaviour"]["used"] else "not_yet_verified_by_behaviour")
            tendencies.append(view)
        return {"schema": SCHEMA + ".snapshot", "read_only": True,
                "experiences": [self._exp_view(state, e, now) for e in exps[-limit:]],
                "tendencies": tendencies[-limit:],
                "decisions": decisions,
                "counts": {"experiences": len(state["experiences"]), "reinterpretations": len(state["reinterpretations"]),
                           "tendencies": len(state["tendencies"]), "decisions": len(state["decisions"]),
                           "sensitive_hidden": len(state["experiences"]) - len(exps)},
                "budget_today": {"experiences": self._count_today(state, "experience"),
                                 "experience_limit": DAILY_EXPERIENCE_BUDGET,
                                 "status_changes": self._count_today(state, "status_change"),
                                 "status_change_limit": DAILY_STATUS_CHANGE_BUDGET},
                "audit_tail": state["audit"][-12:],
                "all_records_are_model_authored_or_real_events": True,
                "hidden_model_reasoning_not_stored": True}


# ══════════════════════════════════════════════════════════════════════
# 「她的抉择 → 她的成长经验」：把一轮选择结果写进账本
# ══════════════════════════════════════════════════════════════════════

_VERB = {"do": "执行", "ask": "先问", "log": "只记心里"}


def _outcome_for(action: dict[str, Any], delivered_by_action: dict[str, dict[str, Any]],
                 undelivered: frozenset = frozenset()) -> str:
    name = str(action.get("action") or "")
    receipt = delivered_by_action.get(name)
    if receipt is not None:
        return "succeeded" if receipt.get("ok") else "failed"
    if name in undelivered:
        # 生成了 ask，但本 tick 的「只开口一次」配额/去重没让它出声，且已回滚 pending。
        # 与「宿主没有执行器」区分开：这不是她不想问，是这一轮没排上。
        return "abandoned"
    if str(action.get("type")) == "log":
        return "deferred"
    # 没有宿主原生执行器（练歌/整理记忆/理心情/排计划）：只落账，不算失败。
    return "deferred"


def record_choice_tick(ledger: GrowthLedger, *, cycle: int, trigger: str,
                       actions: list[dict[str, Any]], delivered: list[dict[str, Any]],
                       now: float, persona: str = "",
                       decision_log: str = "decision_log.jsonl",
                       undelivered: list[str] | None = None) -> dict[str, Any]:
    """把一轮 do / ask / log 结果写成经验 + 决策，并汇总可成长的倾向。

    - 每个动作一条经验（同一天同一动作同类型会按账本自身指纹去重）；
    - 一条决策引用本轮全部经验，记录真实结果；
    - 同一动作出现 ≥3 次、跨 ≥2 天时，自动提出一个可成长倾向
      （状态仍由证据门槛计算，不能手动设）。

    ``undelivered`` 是本轮生成了、但没能真正开口的 ask 动作名（被出口上限拦下）：
    它们记 ``abandoned``，和「宿主没有执行器」的 ``deferred`` 分开算。

    永不抛异常：单条失败进 ``errors``，返回摘要。
    """
    out: dict[str, Any] = {"experiences": [], "decision": "", "tendencies": [], "errors": []}
    try:
        actions = [a for a in (actions or []) if isinstance(a, dict)]
        delivered = [d for d in (delivered or []) if isinstance(d, dict)]
        undelivered_names = frozenset(
            str(name) for name in (undelivered or []) if str(name or "").strip()
        )
        delivered_by_action: dict[str, dict[str, Any]] = {}
        for receipt in delivered:
            name = str(receipt.get("action") or "")
            if name and name not in delivered_by_action:
                delivered_by_action[name] = receipt

        day = time.strftime("%Y-%m-%d", time.localtime(now))
        experience_ids = []
        for action in actions:
            name = str(action.get("action") or "").strip()
            if not name:
                continue
            kind = str(action.get("type") or "")
            outcome = _outcome_for(action, delivered_by_action, undelivered_names)
            summary = "%s：决定%s %s（%s）" % (day, _VERB.get(kind, kind or "处理"), name, trigger or "periodic")
            try:
                row = ledger.record_experience(
                    what_happened=summary,
                    source="self_action",
                    speech_mode="literal",
                    appraisal=str(action.get("reason") or "")[:300],
                    significance="medium" if kind in ("do", "ask") else "low",
                    actors=[persona] if persona else None,
                    tags=[name, kind, trigger or "periodic", name.split(".")[0]],
                    evidence_refs=["cycle:%d" % int(cycle), "decision_log:%s" % decision_log],
                    evidence_confidence=0.85 if outcome == "succeeded" else 0.6,
                    validity="tool_result" if outcome in ("succeeded", "failed") else "past_event",
                )
                out["experiences"].append({"id": row.get("id"), "action": name,
                                           "outcome": outcome, "deduplicated": bool(row.get("deduplicated"))})
                if row.get("id"):
                    experience_ids.append(row["id"])
            except Exception as exc:  # 单条失败不影响其它动作
                out["errors"].append("%s: %s: %s" % (name, type(exc).__name__, exc))

        # 决策：引用本轮真实经验，结果如实汇总。
        if actions:
            outcomes = [item["outcome"] for item in out["experiences"]]
            if "failed" in outcomes and "succeeded" not in outcomes:
                decision_outcome = "failed"
            elif "succeeded" in outcomes:
                decision_outcome = "succeeded"
            elif outcomes and all(o in ("deferred", "abandoned") for o in outcomes):
                decision_outcome = "deferred"
            else:
                decision_outcome = "pending"
            try:
                decision = ledger.log_decision(
                    summary="第 %d 轮选择（%s）：%s" % (
                        int(cycle), trigger or "periodic",
                        "、".join("%s %s" % (_VERB.get(str(a.get("type") or ""), "处理"), a.get("action"))
                                  for a in actions)[:180]),
                    referenced_ids=experience_ids,
                    choice=", ".join(str(a.get("action") or "") for a in actions)[:160],
                    outcome=decision_outcome,
                    outcome_note="本轮出口回执：%s" % ("有" if delivered else "无"),
                )
                out["decision"] = str(decision.get("id") or "")
            except Exception as exc:
                out["errors"].append("decision: %s: %s" % (type(exc).__name__, exc))

        # 自动汇总倾向：只认 ≥3 次、跨 ≥2 天的真实选择证据。
        seen = set()
        for action in actions:
            name = str(action.get("action") or "")
            if not name or name in seen:
                continue
            seen.add(name)
            try:
                recalled = ledger.recall(tags=[name], limit=8)
                rows = [r for r in recalled.get("experiences") or [] if r.get("id")]
                days = {str(r.get("occurred_at") or "")[:10] for r in rows if r.get("occurred_at")}
                days.discard("")
                if len(rows) < 3 or len(days) < 2:
                    continue
                family = name.split(".")[0]
                dimension = TENDENCY_DIMENSION.get(family, "habit_method")
                statement = "在「%s」这件事上，她越来越按自己的判断来做（%d 次真实选择，跨 %d 天）" % (
                    name, len(rows), len(days))
                tendency = ledger.propose_tendency(
                    dimension=dimension,
                    statement=statement,
                    supporting_experience_ids=[r["id"] for r in rows],
                    layer="growable",
                    model_note="由真实抉择自动汇总；只作参考，可撤回。",
                )
                out["tendencies"].append({"id": tendency.get("id"), "action": name,
                                          "status": tendency.get("status")})
            except Exception as exc:
                out["errors"].append("tendency:%s: %s: %s" % (name, type(exc).__name__, exc))
    except Exception as exc:  # 账本整体失败也绝不外抛
        out["errors"].append("growth: %s: %s" % (type(exc).__name__, exc))
    return out
