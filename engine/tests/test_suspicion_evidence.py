# -*- coding: utf-8 -*-
"""怀疑系统第三期单测：活动 feed + 分阶段翻证据 + derive 证据对照。

覆盖派工单：
- ``_gather_suspicion_evidence``：query_memory → history_analyze_now →
  process_status_now 三阶段压缩成 ≤300 字摘要（每阶段 ≤100 字）；
- 任一阶段读不到 / 权限 denied / 抛异常 → 只跳过这一阶段，不抛异常；
- ``build_prompt`` 有 evidence 参数时拼出证据段 + 「对得上 / 对不上 / 无实质」对照指令；
- ``parse_decision`` 解析 suspicion 建议：对不上→高、对得上→低、无实质→不写该键
  （= 保持当前值），非数字 / 越界按缺省与 clamp 处理；
- ``derive_candidate`` 把 evidence 透传进提示词并把 posture.suspicion 带出来。

宿主方法用最小 ``plugin.sdk.plugin`` 桩导入，不需要真实宿主 SDK。
"""

import json
import os
import sys
import types

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE_DIR = os.path.dirname(_HERE)
_PLUGIN_ROOT = os.path.dirname(_ENGINE_DIR)
_PLUGINS_DIR = os.path.dirname(_PLUGIN_ROOT)
for _path in (_ENGINE_DIR, _PLUGIN_ROOT, _PLUGINS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from engine.derive import build_prompt, derive_candidate, parse_decision  # noqa: E402


def _plugin_class():
    """装最小宿主 SDK 桩后导入 her_heart，只取不碰宿主回调的纯方法。"""
    if "her_heart" in sys.modules:
        return sys.modules["her_heart"].HerHeartPlugin

    class _Base:
        def __init__(self, *_args, **_kwargs):
            pass

    def _decorator(*args, **_kwargs):
        if args and isinstance(args[0], type) and len(args) == 1:
            return args[0]
        return lambda fn: fn

    sdk_plugin = types.ModuleType("plugin.sdk.plugin")
    sdk_plugin.NekoPluginBase = _Base
    sdk_plugin.Ok = lambda value: value
    for name in ("lifecycle", "timer_interval", "message", "llm_tool",
                 "neko_plugin", "plugin_entry"):
        setattr(sdk_plugin, name, _decorator)
    names = ("plugin", "plugin.sdk", "plugin.sdk.plugin")
    saved = {name: sys.modules.get(name) for name in names}
    sys.modules.update({"plugin": types.ModuleType("plugin"),
                        "plugin.sdk": types.ModuleType("plugin.sdk"),
                        "plugin.sdk.plugin": sdk_plugin})
    try:
        import her_heart  # noqa: PLC0415 - 只在装了桩之后导入
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
    return her_heart.HerHeartPlugin


class _FakeMemory:
    def __init__(self, result=None, exc=None):
        self.result = result
        self.exc = exc
        self.calls = []

    def query(self, text, limit=6):
        self.calls.append((text, limit))
        if self.exc is not None:
            raise self.exc
        return self.result


def _fake_host(plugin, *, memory_result=None, memory_exc=None, entries=None):
    fake = types.SimpleNamespace()
    fake._persona = "示例角色"
    memory = _FakeMemory(memory_result, memory_exc)
    replies = dict(entries or {})

    def _memory_client(_self, persona):
        memory.persona = persona
        return memory

    fake._memory_client = types.MethodType(_memory_client, fake)
    fake._call_entry = types.MethodType(
        lambda _self, entry, args=None, timeout=2.0: replies.get(entry), fake)
    fake._info_result = plugin._info_result  # staticmethod → 普通函数，不绑定
    return fake, memory


# ── 1. 分阶段翻证据 ─────────────────────────────────────────────────────

def test_gather_evidence_compresses_three_stages():
    plugin = _plugin_class()
    fake, memory = _fake_host(
        plugin,
        memory_result={"ok": True, "results": [
            {"text": "主人说过周三晚上在家写代码"},
            {"text": "主人不喜欢玩 Steam"},
            {"text": "第三条不该被用上"},
        ]},
        entries={
            "browser_history_insights:history_analyze_now":
                {"ok": True, "summary": "最近浏览：GitHub、B站"},
            "browser_history_insights:process_status_now":
                {"ok": True, "summary": "实时扫描完成：共 120 个进程；Steam 正在运行"},
        },
    )
    out = plugin._gather_suspicion_evidence(fake, "今晚在干嘛")
    assert "记忆里有" in out and "周三晚上" in out
    assert "最近浏览：GitHub" in out
    assert "当前进程：实时扫描" in out
    assert len(out) <= 300
    assert memory.calls == [("今晚在干嘛", 6)]
    assert memory.persona == "示例角色"


def test_gather_evidence_each_stage_within_100_chars():
    plugin = _plugin_class()
    long_qa = "很长的记忆摘要" * 40
    long_browse = "很长的浏览摘要" * 40
    long_proc = "很长的进程摘要" * 40
    fake, _ = _fake_host(
        plugin,
        memory_result={"ok": True, "results": [{"text": long_qa}, {"text": long_qa}]},
        entries={
            "browser_history_insights:history_analyze_now":
                {"ok": True, "summary": long_browse},
            "browser_history_insights:process_status_now":
                {"ok": True, "summary": long_proc},
        },
    )
    out = plugin._gather_suspicion_evidence(fake, "查一下他在干嘛")
    assert len(out) <= 300
    labels = ("记忆里有：", "最近浏览：", "当前进程：")
    for index, label in enumerate(labels):
        start = out.index(label)
        end = out.index(labels[index + 1]) if index + 1 < len(labels) else len(out)
        assert end - start <= 100, "阶段摘要必须 ≤100 字：%s" % label


def test_gather_evidence_soft_fails_per_stage():
    plugin = _plugin_class()
    fake, _ = _fake_host(
        plugin,
        memory_exc=RuntimeError("memory down"),
        entries={
            "browser_history_insights:history_analyze_now":
                {"ok": False, "summary": "浏览读取权限尚未开启。"},
            "browser_history_insights:process_status_now":
                {"ok": True, "summary": "实时扫描完成：共 88 个进程"},
        },
    )
    out = plugin._gather_suspicion_evidence(fake, "查一下")
    assert "记忆里有" not in out            # 抛异常 → 跳过
    assert "最近浏览" not in out            # 权限关着（denied）→ 跳过
    assert "当前进程：实时扫描" in out
    assert len(out) <= 300


def test_gather_evidence_all_stages_missing_returns_empty():
    plugin = _plugin_class()
    fake, _ = _fake_host(plugin, memory_result={"ok": False, "results": []}, entries={})
    assert plugin._gather_suspicion_evidence(fake, "查一下") == ""


def test_gather_evidence_without_persona_skips_memory_stage():
    plugin = _plugin_class()
    fake, memory = _fake_host(
        plugin,
        memory_result={"ok": True, "results": [{"text": "不该被查"}]},
        entries={"browser_history_insights:process_status_now":
                 {"ok": True, "summary": "实时扫描完成：共 10 个进程"}},
    )
    fake._persona = ""
    fake._persona_name = types.MethodType(lambda _self: "", fake)
    out = plugin._gather_suspicion_evidence(fake, "查一下")
    assert memory.calls == []
    assert "当前进程" in out


# ── 2. derive prompt 证据对照 ───────────────────────────────────────────

def test_build_prompt_contains_evidence_and_comparison_instruction():
    prompt = build_prompt("我今晚一直在加班", evidence="浏览记录显示 22:00 还在打游戏")
    assert "你翻到了这些证据" in prompt
    assert "22:00 还在打游戏" in prompt
    assert "对得上（没说谎）" in prompt
    assert "对不上（疑似说谎）" in prompt
    assert "无实质证据" in prompt
    assert "suspicion" in prompt


def test_build_prompt_without_evidence_is_unchanged():
    prompt = build_prompt("我今晚一直在加班")
    assert "你翻到了这些证据" not in prompt
    assert "主人上一句" in prompt


# ── 3. parse_decision 解析 suspicion 建议 ──────────────────────────────

def _parse(payload):
    return parse_decision(json.dumps(payload, ensure_ascii=False))


def test_parse_suspicion_mismatch_is_high():
    decision = _parse({
        "should_derive": True, "reply_hint": "试探一下他",
        "relational_posture": {"confront": 0.7, "suspicion": 0.85},
    })
    assert decision["relational_posture"]["suspicion"] == 0.85


def test_parse_suspicion_match_is_low_from_top_level():
    decision = _parse({
        "should_derive": True, "reply_hint": "松口气", "suspicion": 0.05,
    })
    assert decision["relational_posture"]["suspicion"] == 0.05


def test_parse_suspicion_absent_means_keep_current():
    decision = _parse({
        "should_derive": True, "reply_hint": "先继续观察",
        "relational_posture": {"avoid": 0.2},
    })
    assert "suspicion" not in decision["relational_posture"], \
        "无实质证据时不能补默认 0，否则会被误读成「怀疑归零」"


def test_parse_suspicion_clamps_and_ignores_garbage():
    high = _parse({"should_derive": True, "reply_hint": "坐实了", "suspicion": 1.7})
    assert high["relational_posture"]["suspicion"] == 1.0
    bad = _parse({"should_derive": True, "reply_hint": "说不准", "suspicion": "高"})
    assert "suspicion" not in bad["relational_posture"]


# ── 4. derive_candidate 透传 ───────────────────────────────────────────

def test_derive_candidate_feeds_evidence_into_prompt_and_posture():
    seen = {}

    def model_fn(prompt):
        seen["prompt"] = prompt
        return json.dumps({
            "should_derive": True, "reply_hint": "试探他今晚到底在干嘛",
            "relational_posture": {"confront": 0.6, "suspicion": 0.9},
        }, ensure_ascii=False)

    spec = derive_candidate(
        text="今晚一直在整理房间", evidence="进程里有 Steam", model_fn=model_fn)
    assert spec is not None
    assert "进程里有 Steam" in seen["prompt"]
    assert spec["relational_posture"]["suspicion"] == 0.9


def test_derive_candidate_without_evidence_still_works():
    seen = {}

    def model_fn(prompt):
        seen["prompt"] = prompt
        return json.dumps({"should_derive": True, "reply_hint": "接一句"},
                          ensure_ascii=False)

    spec = derive_candidate(text="今天天气不错", model_fn=model_fn)
    assert spec is not None
    assert "你翻到了这些证据" not in seen["prompt"]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
