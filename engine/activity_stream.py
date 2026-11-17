# -*- coding: utf-8 -*-
"""活动记忆流：主人「一举一动」的 append-only 时间线（纯逻辑，无宿主依赖）。

2026-11-11 补断层：之前她只看「当前一帧」，看不到「流程到哪一步」。
这里把每个有变化的窗口/媒体/键鼠采样 append 成一条，供检索拼出连贯过程。
结构照搬 browser_history_insights/shared_inbox.py 的 post/read_since/rotate，
但 kind 不限、只写 her_heart/data/activity_stream.jsonl，绝不写宿主记忆。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

__all__ = ["post", "read_since", "read_tail", "stream_path", "MAX_BYTES"]

SCHEMA = "her_heart.activity_stream.v1"
MAX_BYTES = 4 * 1024 * 1024          # 超限 rotate（可调）
_LOCK = threading.Lock()


def stream_path() -> Path:
    forced = os.environ.get("HER_HEART_ACTIVITY_STREAM")
    if forced:
        return Path(forced)
    # 与 her_heart/data 同目录；由调用方传 data_dir 更稳，这里给默认兜底。
    return Path(__file__).resolve().parent.parent / "data" / "activity_stream.jsonl"


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def post(*, app: str, title: str, media: str, idle_s: float,
         path: Path | None = None) -> bool:
    """Append 一条活动采样。永不抛异常；失败返回 False。"""
    item = {
        "schema": SCHEMA, "id": uuid.uuid4().hex[:16], "ts": time.time(),
        "app": _clean(app, 60), "title": _clean(title, 80),
        "media": _clean(media, 120), "idle_s": round(float(idle_s or 0.0), 1),
    }
    p = path or stream_path()
    line = json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _LOCK:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            try:
                if p.stat().st_size > MAX_BYTES:
                    _rotate(p)
            except OSError:
                pass
            with open(p, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(line)
            return True
        except OSError:
            return False


def _rotate(p: Path) -> None:
    old = p.with_suffix(".old.jsonl")
    try:
        if old.exists():
            old.unlink()
    except OSError:
        pass
    try:
        os.replace(p, old)
    except OSError:
        pass


def read_since(cursor: dict | None, *, limit: int = 200,
               path: Path | None = None) -> tuple[list[dict], dict]:
    """Return (items, new_cursor)。cursor={"offset":int}。"""
    p = path or stream_path()
    cur = dict(cursor or {})
    offset = int(cur.get("offset") or 0)
    items: list[dict] = []
    try:
        size = p.stat().st_size
    except OSError:
        return [], {"offset": 0}
    if size < offset:
        offset = 0
    try:
        with open(p, "rb") as fh:
            fh.seek(offset)
            while len(items) < limit:
                raw = fh.readline()
                if not raw:
                    break
                if not raw.endswith(b"\n"):
                    break
                offset += len(raw)
                try:
                    obj = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(obj, dict) and obj.get("schema") == SCHEMA:
                    items.append(obj)
    except OSError:
        return [], {"offset": int(cur.get("offset") or 0)}
    return items, {"offset": offset}


def read_tail(limit: int = 60, path: Path | None = None) -> list[dict]:
    """读文件尾部最近 limit 条（活动轨迹要最新，不能从头读漏掉）。"""
    p = path or stream_path()
    items: list[dict] = []
    try:
        with open(p, "rb") as fh:
            for raw in fh:
                raw = raw.rstrip(b"\n")
                if not raw:
                    continue
                try:
                    obj = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(obj, dict) and obj.get("schema") == SCHEMA:
                    items.append(obj)
    except OSError:
        return []
    return items[-max(1, min(200, int(limit))):]
