# -*- coding: utf-8 -*-
"""只读扫描记忆库文件清单（路径/大小/sha256/mtime），不写记忆库。"""
import hashlib
import json
import os
import time

ROOT = r"D:\ruanjian\N.E.K.O\memory"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "memory_inventory_after_task4_20261108.json")


def main():
    files = []
    for dirpath, _dirs, names in os.walk(ROOT):
        for name in names:
            path = os.path.join(dirpath, name)
            try:
                stat = os.stat(path)
                with open(path, "rb") as handle:
                    data = handle.read()
            except OSError:
                continue
            rel = os.path.relpath(path, ROOT).replace("\\", "/")
            files.append({
                "path": rel,
                "size": stat.st_size,
                "sha256": hashlib.sha256(data).hexdigest(),
                "mtime_ns": stat.st_mtime_ns,
            })
    files.sort(key=lambda item: item["path"])
    payload = {
        "root": ROOT,
        "taken_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "taken_at_ts": time.time(),
        "count": len(files),
        "files": files,
    }
    with open(OUT, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=1)
    print("files", len(files), "->", OUT)


if __name__ == "__main__":
    main()
