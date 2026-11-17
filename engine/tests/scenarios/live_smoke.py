# -*- coding: utf-8 -*-
"""接口冒烟（H02 建）：经插件服 ``127.0.0.1:48916`` 真跑一轮心流探针通道。

用法::

    python engine/tests/scenarios/live_smoke.py all

做的事（PLAN 5 H02）：

1. 先调 ``her_heart_status`` 打印 ``runtime_rev``（重载后确认跑的是新代码）；
2. 三套剧本各发 2~3 句**探针原话**（``perceptions={"heart_probe": {...}}``，
   **不带 events**，因此不触发旧引擎路径）；
3. 每次打印 ``heart_frame`` 摘要，并断言心层确实读到了探针（inner 里有
   「测试探针：读入 N 句合成发言」）；
4. 每次核对 ``heart_frame.traits`` 六个参数齐全、``tier`` 合法，并打印数值
   （H03：与 ``plugin.toml`` 的 ``[heart]`` 段对照，缺省应为六项 0.5 / real）；
5. 最后发一次 ``purge``，并核对 ``state`` / ``data/state.json`` 里没有
   ``synthetic: true`` 的残留。

退出码：0 = 全过；1 = 有断言失败；2 = 连不上插件服 / 入口报错。
脚本只读宿主数据，不写任何文件。
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:48916"
PLUGIN_ID = "her_heart"
HDRS = {
    "Content-Type": "application/json",
    "Origin": BASE,
    "Referer": BASE + "/",
}

_HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.abspath(os.path.join(_HERE, "..", "..", "..", "data", "state.json"))

# 三套剧本：各自 2~3 句探针原话（与离线三剧本同主题，便于对照）。
SCENARIOS = {
    "betrayal": ["今晚加班，晚点聊", "在干嘛呀", "对不起，我不该骗你说加班"],
    "happy": ["我回来了", "你唱得真好听"],
    "sad": ["难听死了", "你好烦"],
}


def _post(path, payload):
    req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode(),
                                 headers=HDRS, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get(path):
    req = urllib.request.Request(BASE + path, headers=HDRS, method="GET")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def call_entry(entry_id, args=None, wait=180):
    """按 ``_call_entry.py`` 的 /runs 写法调一个插件入口。"""
    run = _post("/runs", {"plugin_id": PLUGIN_ID, "entry_id": entry_id,
                          "args": args or {}})
    rid = run["run_id"]
    deadline = time.time() + wait
    view = {}
    while time.time() < deadline:
        view = _get("/runs/" + rid)
        if view.get("status") in ("succeeded", "failed", "canceled", "timeout"):
            break
        time.sleep(1)
    export = _get("/runs/" + rid + "/export")
    data = None
    for item in export.get("items", []):
        if item.get("label") == "trigger_response":
            data = (item.get("json") or {}).get("data")
    return {"run": view, "data": data}


PROBE_MARK = "[探针]"


def _probe(text, active=True, purge=False):
    # 脚本合成输入统一加可识别前缀，便于在心层/日志里与真实发言区分。
    marked = (PROBE_MARK + text) if text else ""
    return {"heart_probe": {"active": active, "purge": purge,
                            "user_texts": [{"text": marked}] if marked else []}}


def _synthetic_items(value, *, path="state"):
    """递归找 ``synthetic: true``（episode / beat / thought_request）。"""
    found = []
    if isinstance(value, dict):
        if value.get("synthetic") is True:
            found.append(path)
        for key, item in value.items():
            found.extend(_synthetic_items(item, path=path + "." + str(key)))
    elif isinstance(value, list):
        for i, item in enumerate(value):
            found.extend(_synthetic_items(item, path="%s[%d]" % (path, i)))
    return found


EXPECTED_REV = "2026-11-15.H18"
TRAITS = ("clingy", "grudge", "pride", "volatility", "security", "expressive")
TIERS = ("gentle", "real", "harsh")


def _traits_line(traits):
    traits = traits if isinstance(traits, dict) else {}
    return " ".join("%s=%s" % (name, traits.get(name)) for name in TRAITS)


def _check_traits(name, frame):
    """H03：frame 里六个参数齐全（0~1 数值）、tier 合法；返回失败描述列表。"""
    problems = []
    traits = frame.get("traits")
    if not isinstance(traits, dict) or set(traits) != set(TRAITS):
        problems.append("%s：traits 不是六个参数 %r" % (name, traits))
    else:
        for key, value in traits.items():
            if not isinstance(value, (int, float)) or not 0.0 <= float(value) <= 1.0:
                problems.append("%s：traits.%s=%r 不在 0~1" % (name, key, value))
    tier = frame.get("tier")
    if tier not in TIERS:
        problems.append("%s：tier=%r 不合法" % (name, tier))
    return problems


def _frame_line(frame):
    inner = frame.get("inner") or []
    probe_lines = [line for line in inner if "测试探针" in line]
    behavior = frame.get("behavior") if isinstance(frame.get("behavior"), dict) else {}
    behavior_line = "%s:%s" % (behavior.get("family") or "-",
                               behavior.get("id") or "-")
    shape = frame.get("shape") if isinstance(frame.get("shape"), dict) else {}
    shape_line = "%s:%s" % (shape.get("id") or "-",
                            shape.get("beats") if shape else "-")
    return ("dominant=%s behavior=%s shape=%s specs=%d tier=%s traits[%s] | %s"
            % (json.dumps(frame.get("dominant"), ensure_ascii=False),
               behavior_line, shape_line,
               len(frame.get("specs") or []), frame.get("tier"),
               _traits_line(frame.get("traits")),
               "；".join(probe_lines) or "（无探针标记）"))


def _print_delivery(body):
    """探针拍是**真实拍**：宿主照常读真实聊天，投递的可能是真实输入产生的动作。

    只打印、不判失败；不为空时把动作和原因标出来，说明这来自真实输入而不是探针。
    """
    actions = body.get("actions") or []
    delivered = body.get("delivered") or []
    line = "    actions=%d delivered=%d" % (len(actions), len(delivered))
    if delivered:
        names = []
        for item in delivered:
            if isinstance(item, dict):
                names.append(str(item.get("action") or item.get("kind") or "?"))
        line += "（真实输入产生的动作：%s；不计入冒烟判定）" % "、".join(names[:4])
    print(line)


def run_all():
    failures = []

    status = call_entry("her_heart_status")
    data = status.get("data") or {}
    rev = data.get("runtime_rev")
    print("runtime_rev = %s" % rev)
    if rev != EXPECTED_REV:
        print("  ⚠ 运行进程不是 H03（期望 %s）" % EXPECTED_REV)

    for name, texts in SCENARIOS.items():
        print("== %s ==" % name)
        last_frame = {}
        for text in texts:
            got = call_entry("her_heart_choose", {"perceptions": _probe(text)})
            body = got.get("data") or {}
            if not body.get("ok"):
                failures.append("%s：入口返回失败 %r" % (name, body.get("error")))
                continue
            frame = body.get("heart_frame") or {}
            last_frame = frame
            print("  说「%s」→ %s" % (text, _frame_line(frame)))
            _print_delivery(body)
            inner = frame.get("inner") or []
            if not any("测试探针：读入 1 句合成发言" in line for line in inner):
                failures.append("%s：「%s」的心层没读到探针" % (name, text))
            failures.extend(_check_traits(name, frame))
            if frame.get("specs"):
                # H07 之前恒空；一旦非空，合成输入也绝不能带明面候选。
                outward = [s for s in frame["specs"] if s.get("outward")]
                if outward:
                    failures.append("%s：合成输入产出了明面候选 %r" % (name, outward))
        if last_frame:
            print("  traits：%s" % _traits_line(last_frame.get("traits")))

    print("== purge ==")
    got = call_entry("her_heart_choose", {"perceptions": _probe("", purge=True)})
    body = got.get("data") or {}
    if not body.get("ok"):
        failures.append("purge：入口返回失败 %r" % (body.get("error"),))
    else:
        frame = body.get("heart_frame") or {}
        print("  %s" % _frame_line(frame))
        _print_delivery(body)
        heart = (body.get("state") or {}).get("heart") or {}
        for key in ("episodes", "beats", "thought_requests"):
            if any(item.get("synthetic") is True for item in heart.get(key) or []
                   if isinstance(item, dict)):
                failures.append("purge：state.%s 仍有 synthetic 残留" % key)

    # state.json 是宿主落盘的真实状态（只读核对）。
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as handle:
            on_disk = json.load(handle) or {}
        left = _synthetic_items((on_disk.get("heart") or {}), path="state.heart")
        if left:
            failures.append("purge 后 state.json 仍有 synthetic 残留：%s" % left[:5])
        else:
            print("state.json：synthetic 残留 0 条（%s）" % STATE_FILE)
    except FileNotFoundError:
        print("state.json 不存在（宿主还没落盘过）：%s" % STATE_FILE)
    except Exception as exc:  # 只读核对，失败不算功能失败，但要说清
        print("state.json 读取失败：%s: %s" % (type(exc).__name__, exc))

    if failures:
        for line in failures:
            print("[FAIL] %s" % line)
        print("共 %d 条失败" % len(failures))
        return 1
    print("PASS：%d 套剧本 + purge，探针通道全通" % len(SCENARIOS))
    return 0


def main(argv):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    args = [a for a in argv[1:] if not a.startswith("--")] or ["all"]
    try:
        if args[0] == "status":
            status = call_entry("her_heart_status")
            print(json.dumps(status.get("data") or {}, ensure_ascii=False, indent=2))
            return 0
        if args[0] != "all":
            print("用法：python live_smoke.py [all|status]")
            return 2
        return run_all()
    except (urllib.error.URLError, ConnectionError, KeyError) as exc:
        print("连不上插件服 %s：%s: %s" % (BASE, type(exc).__name__, exc))
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
