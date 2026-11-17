# -*- coding: utf-8 -*-
"""her_heart 三件细腻度能力的**离线测试台**（CMD 交互 / 剧本模式）。

只读引擎源码，所有状态写进 ``demo/sandbox/``，**绝不触碰**插件真实的
``data/state.json``、``data/causal_memory.json``、``data/inner_log.jsonl``。

用法（在本目录或任意位置都行）::

    python demo/console.py            # 交互式
    python demo/console.py --fresh    # 从零开始（清空沙箱）
    python demo/console.py --script demo/script.txt   # 按剧本逐行执行并回显

不连宿主、不起 HTTP、不调模型、无新依赖；纯 Python 标准库 + 本插件 engine 模块。
"""

from __future__ import annotations

import argparse
import copy
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = DEMO_DIR.parent
SANDBOX = DEMO_DIR / "sandbox"
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from engine.causal_memory import (  # noqa: E402
    CausalMemory, importance_breakdown, score_importance,
)
from engine.choice import (  # noqa: E402
    _apply_feedback, _collect_candidates, _normalize_perceptions, _normalize_state,
    choice_tick, score_breakdown,
)
from engine.mood_engine import compute as mood_compute  # noqa: E402
from engine.outlet import build_pushes, intent_note  # noqa: E402

# 心境标签 → (中文名, valence -1..1, arousal 0..1)
MOODS = {
    "happy": ("开心", 0.40, 0.60),
    "sad": ("难过", -0.40, 0.30),
    "angry": ("生气", -0.50, 0.70),
    "curious": ("好奇", 0.20, 0.60),
    "tired": ("累", -0.20, 0.20),
    "excited": ("兴奋", 0.60, 0.80),
    "calm": ("平静", 0.05, 0.35),
    "worried": ("担心", -0.30, 0.60),
    "lonely": ("寂寞", -0.35, 0.30),
    "neutral": ("中性", 0.00, 0.50),
}
MOOD_ALIASES = {
    "开心": "happy", "高兴": "happy", "愉快": "happy",
    "难过": "sad", "伤心": "sad", "低落": "sad",
    "生气": "angry", "愤怒": "angry",
    "好奇": "curious", "兴奋": "excited", "激动": "excited",
    "累": "tired", "困": "tired", "疲惫": "tired",
    "平静": "calm", "安定": "calm", "中性": "neutral",
    "担心": "worried", "焦虑": "worried",
    "寂寞": "lonely", "孤独": "lonely",
}

EVENT_TYPES = {
    "praise", "critique", "music_request", "user_message", "user_greet",
    "user_return", "goal", "payment_request", "delete_request",
    "external_send_request", "idle",
}
TYPE_ALIASES = {
    "夸": "praise", "表扬": "praise", "好听": "praise",
    "批评": "critique", "难听": "critique",
    "唱歌": "music_request", "听歌": "music_request",
    "普通": "user_message", "消息": "user_message",
    "回来": "user_return", "目标": "goal", "计划": "goal",
    "安静": "idle",
}
for _name in EVENT_TYPES:
    TYPE_ALIASES[_name] = _name


def _guess_type(text: str) -> str:
    """中文事件文本 → 事件类型（演示台用的确定性关键词判断）。"""
    body = str(text or "")
    if any(word in body for word in ("夸", "好听", "真棒", "喜欢")):
        return "praise"
    if any(word in body for word in ("难听", "不好", "批评", "差")):
        return "critique"
    if "唱" in body or "歌" in body:
        return "music_request"
    if any(word in body for word in ("计划", "安排", "明天")):
        return "goal"
    return "user_message"


class DemoConsole:
    """一次演示就是一个独立的小世界：沙箱状态 + 沙箱因果记忆。"""

    def __init__(self, fresh: bool = False):
        if fresh:
            self._wipe_sandbox()
        SANDBOX.mkdir(parents=True, exist_ok=True)
        self.step = 0
        self.now = 1000.0
        self.state = self._load_state()
        self.store = CausalMemory.load(str(SANDBOX / "causal_memory.json"))
        self.pending: list[dict] = []
        self.last_focal = ""
        self.mood: dict | None = None
        self.last_causal: dict = {}
        self._apply_mood_label("calm", announce=False)

    # ---------------- 沙箱 ----------------

    def _wipe_sandbox(self) -> None:
        if SANDBOX.exists():
            shutil.rmtree(SANDBOX)

    def _load_state(self) -> dict:
        path = SANDBOX / "state.json"
        try:
            with path.open("r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                return loaded
        except (OSError, ValueError):
            pass
        return {}

    def _save_state(self) -> None:
        path = SANDBOX / "state.json"
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(self.state, handle, ensure_ascii=False, indent=2)
            handle.write("\n")

    # ---------------- 心境 ----------------

    def _set_mood(self, mood: dict | None) -> None:
        self.mood = mood

    def _apply_mood_label(self, label: str, announce: bool = True) -> None:
        key = MOOD_ALIASES.get(label, label)
        if key not in MOODS:
            if announce:
                print("不认识的标签：%s；可用：%s" % (label, "、".join(sorted(MOODS))))
            return
        zh, valence, arousal = MOODS[key]
        affect = {
            "status": "ok",
            "label": key,
            "label_zh": zh,
            "affect_dimensions": {"valence": valence, "arousal": arousal},
        }
        self.mood = mood_compute(
            affect=affect, situation={"presence": "active"},
            now=datetime.fromtimestamp(self.now),
        )
        if announce:
            self._show_mood()

    def _apply_mixed(self, first: str, second: str) -> None:
        key_a = MOOD_ALIASES.get(first, first)
        key_b = MOOD_ALIASES.get(second, second)
        if key_a not in MOODS or key_b not in MOODS:
            print("不认识的标签：%s / %s" % (first, second))
            print("可用标签：%s" % "、".join(sorted(MOODS)))
            return
        zh_a, val_a, aro_a = MOODS[key_a]
        zh_b, val_b, aro_b = MOODS[key_b]
        affect = {
            "status": "ok",
            "label": key_a,
            "label_zh": zh_a,
            "affect_dimensions": {"valence": val_a, "arousal": aro_a},
            "companion": {
                "valence": val_b, "arousal": aro_b, "label": key_b, "source": "demo",
            },
        }
        self.mood = mood_compute(
            affect=affect, situation={"presence": "active"},
            now=datetime.fromtimestamp(self.now),
        )
        self._show_mood()

    def _show_mood(self) -> None:
        if self.mood is None:
            print("当前心境：None（旧路径；出口不会出现【心境参考】行）")
            return
        keys = ("mood", "mood_zh", "valence", "arousal", "strength", "tone_hint",
                "tendencies", "mixed", "mixed_phrase")
        shown = {key: self.mood.get(key) for key in keys if key in self.mood}
        print(json.dumps(shown, ensure_ascii=False, indent=2))

    # ---------------- 因果记忆 ----------------

    def _refresh_causal(self) -> dict:
        """按当前语境重新取一次先验/候选（不新增事件）。"""
        result = self.store.update(
            [], mood=self.mood, focal=self.last_focal, now=self.now,
        )
        self.last_causal = result
        return result

    def _show_causal_result(self, result: dict, prefix: str = "") -> None:
        for item in result.get("reflections") or []:
            print(prefix + "触发反思：%s" % item.get("text"))
            print(prefix + "  证据链：%s" % " → ".join(item.get("evidence") or []))
        for item in result.get("candidates") or []:
            print(prefix + "本轮因果候选：%s（强度 %.3f）" % (
                item.get("action"), float(item.get("strength") or 0.0)
            ))
            print(prefix + "  来由：%s" % item.get("cause"))

    # ---------------- 命令：事件 ----------------

    def cmd_event(self, args: list[str]) -> None:
        if not args:
            print("用法：事件 <中文文本> [类型]")
            print("      例：事件 主人夸我唱歌好听")
            print("      例：事件 主人说我唱歌还需要练 critique")
            return
        text = " ".join(args)
        etype = ""
        if args[-1] in TYPE_ALIASES:
            etype = TYPE_ALIASES[args[-1]]
            text = " ".join(args[:-1]).strip()
        if not text:
            print("事件文本不能为空。")
            return
        if not etype:
            etype = _guess_type(text)

        parts = importance_breakdown(etype, text, self.mood)
        # 用同一公式再算一次，防止展示与真实打分漂移（不一致会直接提示）。
        real = score_importance(etype, text, self.mood)
        assert parts["total"] == real, "importance 展示与打分不一致"

        self.step += 1
        event = {"type": etype, "text": text, "ts": self.now}
        self.pending.append(event)
        self.last_focal = text
        result = self.store.update([event], mood=self.mood, focal=text, now=self.now)

        print("已注入事件 #%d：类型=%s ｜ 文本=%s" % (self.step, etype, text))
        print("importance=%d（基准 %d + 关键词 %d + 心境 %d）" % (
            parts["total"], parts["base"], parts["keyword"], parts["mood"],
        ))
        remain = max(0.0, self.store.trigger_curr)
        print("因果累积：%.1f / %.0f；%s" % (
            self.store.trigger_curr, self.store.threshold,
            "已触发反思" if result.get("trigger", {}).get("fired") else "还差 %.1f 触发反思" % remain,
        ))
        self._show_causal_result(result, "  ")
        print("观察：这条事件的 importance 是否符合直觉；离 20 阈值还有多少。")

    # ---------------- 命令：tick ----------------

    def cmd_tick(self, args: list[str]) -> None:
        self.now += 300.0
        self.step += 1
        causal = self._refresh_causal()
        perceptions = {
            "user_active": True,
            "user_busy": False,
            "quiet_hours": False,
            "mood": self.mood,
            "events": list(self.pending),
            "causal": {
                "priors": dict(causal.get("priors") or {}),
                "candidates": list(causal.get("candidates") or []),
            },
        }

        # 只读诊断：按本轮真实输入重算每个候选的分数明细。
        current = _normalize_state(copy.deepcopy(self.state))
        pecepts = _normalize_perceptions(perceptions)
        _apply_feedback(current, pecepts["events"])
        specs = _collect_candidates(current, pecepts)

        rows = []
        for intent in current["intents"]:
            rows.append({
                "action": intent["action"], "source": intent["source"],
                "strength": float(intent["strength"]), "origin": "旧意图",
            })
        for spec in specs:
            rows.append({
                "action": spec["action"], "source": spec["source"],
                "strength": float(spec["strength"]), "origin": "新候选",
            })
        merged = {}
        for row in rows:
            key = (row["action"], row["source"])
            if key not in merged or row["strength"] > merged[key]["strength"]:
                merged[key] = row
        rows = sorted(merged.values(), key=lambda r: (r["action"], -r["strength"]))[:14]

        result = choice_tick(self.state, perceptions, now=self.now)
        self.state = result["state"]
        self._save_state()
        self.pending = []

        print("—— 第 %d 轮 tick（模拟时间 %s）——" % (
            self.step, datetime.fromtimestamp(self.now).strftime("%H:%M:%S"),
        ))
        if causal.get("reflections"):
            print("本轮同时触发了反思：")
            self._show_causal_result(causal, "  ")
        elif causal.get("candidates"):
            print("本轮按语境浮现的因果候选：")
            self._show_causal_result(causal, "  ")
        if not rows:
            print("没有候选意图。")

        print("\n候选 / 旧意图分数明细（按本轮输入重算）：")
        header = "%-16s %-18s %7s %7s %7s %7s %7s %7s %7s %8s  %s" % (
            "动作", "来源", "基础", "心境", "账本", "被拒", "记忆", "透镜", "因果", "合计", "状态",
        )
        print(header)
        status_by_action = {
            str(it.get("action")): str(it.get("status"))
            for it in result["state"]["intents"] if isinstance(it, dict)
        }
        executed = {str(a.get("action")) for a in result["actions"]}
        for row in rows:
            parts = score_breakdown(
                row, pecepts["mood"], current, pecepts["memory"],
                pecepts["tendencies"], pecepts["causal"],
            )
            status = "已执行" if row["action"] in executed else status_by_action.get(row["action"], "-")
            print("%-16s %-18s %7.3f %7.3f %7.3f %7.3f %7.3f %7.3f %7.3f %8.3f  %s" % (
                row["action"][:16], row["source"][:18],
                parts["base"], parts["mood"], parts["ledger"], parts["reject"],
                parts["memory"], parts["tendency"], parts["causal"], parts["total"], status,
            ))

        print("\n本轮动作（过了 COMMIT_THRESHOLD=0.30 且过执行门）：")
        if not result["actions"]:
            print("  （没有）")
        for action in result["actions"]:
            print("  - [%s] %s ｜ %s" % (
                action.get("type"), action.get("action"), action.get("reason"),
            ))
            if action.get("cause"):
                print("    来由：%s" % action["cause"])

        if result["actions"]:
            print("\n入口内部参考预览（intent_note，宿主主人物模型实际看到的就是这段）：")
            for action in result["actions"]:
                text = intent_note(
                    str(action.get("action") or ""), str(action.get("reason") or ""),
                    asking=str(action.get("type")) == "ask",
                    redline=bool(action.get("redline")),
                    mood=self.mood, cause=str(action.get("cause") or ""),
                )
                print("— %s —" % action.get("action"))
                print(text)
                plans = build_pushes([action], mood=self.mood)
                if not plans:
                    print("（该动作在宿主没有执行器：只做内部状态，不会开口 / 播放。）")

        print("\n观察：")
        print("  · 「透镜」列来自心境 tendencies；「因果」列来自【来由】先验（≤0.10）。")
        print("  · 同一动作若同时有事件候选和因果候选，会看到两行不同来源、不同基础分。")

    # ---------------- 命令：记忆 / 反思 / 来由 ----------------

    def cmd_memory(self, args: list[str]) -> None:
        events = self.store.event_nodes()
        thoughts = self.store.thought_nodes()
        print("沙箱因果记忆：%s" % (SANDBOX / "causal_memory.json"))
        print("节点 %d 个（事件 %d / 反思 %d）｜触发进度 %.1f / %.0f" % (
            len(self.store.nodes), len(events), len(thoughts),
            self.store.trigger_curr, self.store.threshold,
        ))
        if not self.store.nodes:
            print("  （空。先输入几条 事件，再 反思。）")
            return
        for node in self.store.nodes:
            mark = "事件" if node.get("kind") == "event" else "反思"
            print("  %-7s %-6s imp=%d  %s" % (
                node.get("node_id"), mark, int(node.get("importance") or 0),
                str(node.get("text") or "")[:70],
            ))
            if node.get("evidence"):
                print("          证据：%s" % ", ".join(node["evidence"]))
        print("观察：反思节点的 evidence 是否指向真实事件节点 id。")

    def cmd_reflect(self, args: list[str]) -> None:
        thoughts = self.store.make_reflections(now=self.now)
        if not thoughts:
            print("这次没有生成新的反思（没有事件，或同样的话已经想过）。")
            print("提示：先 事件 两句，再回来 反思。")
            return
        print("手动触发反思（不等 20 阈值）：")
        for item in thoughts:
            print("  因为句：%s" % item.get("text"))
            print("  指向动作：%s ｜ 强度 %.2f ｜ 重要性 %s" % (
                item.get("action"), float(item.get("strength") or 0.0), item.get("importance"),
            ))
            print("  证据链：%s" % " → ".join(item.get("evidence") or []))
        print("观察：句子是否为「因为〔证据事件〕，所以〔倾向〕」，证据 id 是否存在。")

    def cmd_cause(self, args: list[str]) -> None:
        action = args[0] if args else ""
        thoughts = [n for n in self.store.thought_nodes() if n.get("action")]
        if action:
            thoughts = [n for n in thoughts if n.get("action") == action]
        if not thoughts:
            print("还没有指向%s的因果反思。" % (action or "任何动作"))
            print("提示：事件 → 反思，或直接 反思 手动生成。")
            return
        node = thoughts[-1]
        action = str(node.get("action"))
        print("因果原句：%s" % node.get("text"))
        print("证据链：%s" % " → ".join(node.get("evidence") or []))
        text = intent_note(action, "演示台取出的话", asking=False, mood=self.mood,
                           cause=str(node.get("text") or ""))
        for line in text.splitlines():
            if line.startswith("【来由】"):
                print("intent_note 里的来由行：")
                print("  " + line)
                break
        print("观察：来由行只在一句话里出现一次，且不代替真正台词。")

    # ---------------- 命令：状态 / 重置 ----------------

    def cmd_status(self, args: list[str]) -> None:
        print("沙箱目录：%s" % SANDBOX)
        print("真实 data 目录：%s（本测试台从不写入）" % (PLUGIN_ROOT / "data"))
        label = "None" if self.mood is None else str(self.mood.get("mood"))
        print("轮次=%d ｜ 待用事件=%d ｜ 心境=%s ｜ 因果节点=%d ｜ 触发进度=%.1f/%.0f" % (
            self.step, len(self.pending), label, len(self.store.nodes),
            self.store.trigger_curr, self.store.threshold,
        ))

    def cmd_reset(self, args: list[str]) -> None:
        self._wipe_sandbox()
        SANDBOX.mkdir(parents=True, exist_ok=True)
        self.step = 0
        self.now = 1000.0
        self.state = {}
        self.store = CausalMemory.load(str(SANDBOX / "causal_memory.json"))
        self.pending = []
        self.last_focal = ""
        self.last_causal = {}
        self._apply_mood_label("calm", announce=False)
        print("沙箱已清空，回到初始状态（心境=平静）。")

    # ---------------- 命令分发 ----------------

    def dispatch(self, line: str) -> bool:
        line = str(line or "").strip()
        if not line or line.startswith("#"):
            return True
        parts = line.split()
        head = parts[0].lower()
        args = parts[1:]
        if head in ("帮助", "help", "?", "？"):
            self.cmd_help()
        elif head in ("事件", "inject", "event"):
            self.cmd_event(args)
        elif head in ("走路", "tick", "选择", "跑"):
            self.cmd_tick(args)
        elif head in ("心境", "mood"):
            if not args:
                self._show_mood()
                print("可用：心境 <标签> / 心境 无 / 混合 <标签A> <标签B>")
            elif args[0] in ("无", "none", "None", "无心境"):
                self._set_mood(None)
                print("心境已设为 None。观察：走路 后出口不再出现【心境参考】，打分也回到中性。")
            else:
                self._apply_mood_label(args[0])
        elif head in ("混合", "mix"):
            if len(args) < 2:
                print("用法：混合 <标签A> <标签B>   例：混合 happy sad")
            else:
                self._apply_mixed(args[0], args[1])
                print("观察：mixed_phrase 是否为「既…又…（dyad）」，语气行是否带上它。")
        elif head in ("记忆", "memory"):
            self.cmd_memory(args)
        elif head in ("反思", "reflect"):
            self.cmd_reflect(args)
        elif head in ("来由", "cause"):
            self.cmd_cause(args)
        elif head in ("状态", "status"):
            self.cmd_status(args)
        elif head in ("重置", "reset"):
            self.cmd_reset(args)
        elif head in ("退出", "quit", "exit", "q"):
            return False
        else:
            print("不认识命令：%s（输入 帮助 看清单）" % head)
        return True

    def cmd_help(self) -> None:
        print("""
命令清单（全部中文事件 / 中文输入）：
  事件 <中文文本> [类型]   注入一条事件；类型可省略（自动判断）。
                          例：事件 主人夸我唱歌好听
                          例：事件 主人说我唱歌还需要练 critique
  走路                    跑一轮完整选择（四环节），显示候选分数明细。
  心境                    查看当前心境。
  心境 <标签>             设定单一心境，如：心境 开心 / 心境 难过 / 心境 curious
  心境 无                 设为 None（测向后兼容）。
  混合 <标签A> <标签B>    构造混合心境，如：混合 happy sad
  记忆                    列出因果节点 / 重要性 / 证据链 / 触发进度。
  反思                    手动触发一次反思（不等阈值），显示「因为…所以…」原句。
  来由 [动作]             显示某动作的【来由】行原文，如：来由 speak.greet
  状态                    查看沙箱 / 轮次 / 心境 / 因果进度。
  重置                    清空沙箱重来。
  退出                    离开。

提示：所有写入都在 demo/sandbox/，真实 data 目录不会被碰。
""".strip())

    def banner(self) -> None:
        print("=" * 66)
        print(" her_heart 细腻度测试台（离线）  ①混合措辞 ②透镜取舍 ③因果来由")
        print("=" * 66)
        print("沙箱：%s" % SANDBOX)
        print("真实 data 目录只读不改：%s" % (PLUGIN_ROOT / "data"))
        print("输入 帮助 看命令；输入 退出 离开。\n")
        self.cmd_status([])

    def run(self) -> None:
        self.banner()
        try:
            while self.dispatch(input("\nher_heart> ")):
                pass
        except (EOFError, KeyboardInterrupt):
            print("\n输入结束。")
        print("再见。")

    def run_script(self, path: Path) -> None:
        self.banner()
        lines = path.read_text(encoding="utf-8").splitlines()
        for line in lines:
            if not str(line).strip():
                continue
            print("\nher_heart> %s" % line)
            if not self.dispatch(line):
                break
        print("剧本执行完毕。")


def _configure_stdio() -> None:
    """管道 / 重定向时按 UTF-8 收发；真实控制台保持系统编码（配合 bat 的 chcp 65001）。"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            if stream is not None and not stream.isatty():
                stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def main(argv=None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="her_heart 离线测试台")
    parser.add_argument("--fresh", action="store_true", help="启动前清空沙箱")
    parser.add_argument("--script", type=str, default="", help="按 UTF-8 剧本文件逐行执行")
    args = parser.parse_args(argv)

    console = DemoConsole(fresh=args.fresh)
    if args.script:
        script = Path(args.script)
        if not script.is_absolute():
            script = (DEMO_DIR / script) if not script.exists() else script
        console.run_script(script)
    else:
        console.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
