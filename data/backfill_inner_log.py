# -*- coding: utf-8 -*-
"""把已有的 decision_log.jsonl 只读复制成 inner_log 条目（回填）。

- 只读 decision_log.jsonl，只追加 inner_log.jsonl，绝不删除/修改源文件；
- 按 (cycle, at) 去重，重复跑不会产生重复条目；
- 历史记录里没有保存「内部参考原文」，如实留空并在 note 里标注。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(os.path.dirname(HERE), "engine")
if ENGINE not in sys.path:
    sys.path.insert(0, ENGINE)

import innerlog  # noqa: E402

SOURCE = os.path.join(HERE, "decision_log.jsonl")
TARGET = os.path.join(HERE, "inner_log.jsonl")


def existing_keys():
    keys = set()
    try:
        with open(TARGET, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if record.get("trigger") == "backfill":
                    keys.add((record.get("cycle"), record.get("at")))
    except FileNotFoundError:
        pass
    return keys


def to_record(item, seen):
    cycle = item.get("cycle")
    at = item.get("at")
    if (cycle, at) in seen:
        return None
    perceptions = item.get("perceptions") if isinstance(item.get("perceptions"), dict) else {}
    delivered = item.get("delivered") if isinstance(item.get("delivered"), list) else []
    actions = item.get("actions") if isinstance(item.get("actions"), list) else []
    error = str(item.get("detail") or "") if not item.get("ok") else ""

    outlet_detail = [
        {
            "action": str(row.get("action") or ""),
            "kind": str(row.get("kind") or ""),
            "query": "",
            "intent_text": "",
        }
        for row in delivered
        if isinstance(row, dict)
    ]
    ts = item.get("ts")
    record = innerlog.make_record(
        now=float(ts) if isinstance(ts, (int, float)) else 0.0,
        cycle=int(cycle) if isinstance(cycle, (int, float)) else 0,
        trigger="backfill",
        persona=str(perceptions.get("persona") or ""),
        perceptions=perceptions,
        mood={"mood": perceptions.get("mood"), "mood_source": perceptions.get("mood_source")},
        memory={
            "query": perceptions.get("memory_query"),
            "hits": perceptions.get("memory_hits"),
            "priors": perceptions.get("memory_priors") or {},
        },
        state={},
        actions=actions,
        delivered=delivered,
        outlet_detail=outlet_detail,
        state_before={},
        error=error,
        decision_log="decision_log.jsonl",
    )
    record["at"] = str(at or record.get("at") or "")
    record["backfill"] = True
    record["note"] = "历史回填（旧 decision_log 未保存内部参考原文）：" + str(record.get("note") or "")
    return record


def main():
    seen = existing_keys()
    written = skipped = bad = 0
    try:
        handle = open(SOURCE, "r", encoding="utf-8")
    except FileNotFoundError:
        print("decision_log.jsonl not found; nothing to backfill")
        return
    with handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            record = to_record(item, seen)
            if record is None:
                skipped += 1
                continue
            if innerlog.log_inner(TARGET, record):
                seen.add((record.get("cycle"), record.get("at")))
                written += 1
            else:
                bad += 1
    print("backfill written=%d skipped=%d bad=%d -> %s" % (written, skipped, bad, TARGET))


if __name__ == "__main__":
    main()
