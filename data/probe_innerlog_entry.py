# -*- coding: utf-8 -*-
"""验证用：等开口间隔到期后跑一次事件 choose，打印结果与最新 inner_log 记录。

只读 state.json / inner_log.jsonl；只调用宿主本地的 /runs 接口。
"""
import json
import os
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "http://127.0.0.1:48916"
TARGET = os.path.join(HERE, "inner_log.jsonl")


def csrf():
    return json.load(urllib.request.urlopen(BASE + "/security/csrf-token", timeout=10))["csrf_token"]


def main():
    state = json.load(open(os.path.join(HERE, "state.json"), encoding="utf-8"))
    last = float(state.get("last_speech_at") or 0.0)
    wait_until = last + 905.0  # 900s 间隔 + 5s 余量
    while time.time() < wait_until:
        time.sleep(5)
    print("gap ready at", time.strftime("%H:%M:%S"), "last_speech", time.strftime("%H:%M:%S", time.localtime(last)))

    token = csrf()
    args = {"perceptions": {"user_active": True, "user_busy": False, "quiet_hours": False,
                            "events": [{"type": "user_greet", "text": ""}]}}
    body = json.dumps({"plugin_id": "her_heart", "entry_id": "her_heart_choose", "args": args}).encode()
    req = urllib.request.Request(BASE + "/runs", data=body, method="POST",
                                 headers={"X-CSRF-Token": token, "Content-Type": "application/json"})
    rid = json.load(urllib.request.urlopen(req, timeout=60))["run_id"]
    status = {}
    for _ in range(40):
        time.sleep(0.5)
        status = json.load(urllib.request.urlopen(BASE + "/runs/" + rid, timeout=10))
        if status.get("status") in ("succeeded", "failed", "error", "cancelled"):
            break
    export = json.load(urllib.request.urlopen(BASE + "/runs/" + rid + "/export", timeout=10))
    data = (export["items"][0].get("json") or {}).get("data") or {}
    print("actions", json.dumps(data.get("actions"), ensure_ascii=False))
    print("delivered", json.dumps(data.get("delivered"), ensure_ascii=False))

    rows = [json.loads(line) for line in open(TARGET, encoding="utf-8") if line.strip()]
    last_row = rows[-1]
    print("INNER", json.dumps({k: last_row.get(k) for k in
                               ("at", "cycle", "trigger", "note", "observation",
                                "mood", "memory", "thoughts", "decision", "outlet")},
                              ensure_ascii=False))


if __name__ == "__main__":
    main()
