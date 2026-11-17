# -*- coding: utf-8 -*-
"""主动接话「第二句自然衍生」单测（DERIVATION_PLAN §7 的 9 条）。

模型调用一律用 stub 注入假返回，不真调 API；不写 recent.json、不做键鼠注入。
"""

import json
import os
import sys

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

import derive  # noqa: E402
import outlet  # noqa: E402
from choice import choice_tick  # noqa: E402


def ev(event_type, text="", ts=1000.0, **extra):
    item = {"type": event_type, "text": text, "ts": ts}
    item.update(extra)
    return item


def perc(**overrides):
    base = {
        "user_active": True,
        "user_busy": False,
        "quiet_hours": False,
        "mood": None,
        "events": [],
    }
    base.update(overrides)
    return base


class Model:
    """假模型：记录调用次数，按顺序返回预设内容。"""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = 0

    def __call__(self, prompt):
        self.calls += 1
        if not self.replies:
            return None
        value = self.replies.pop(0)
        if isinstance(value, BaseException):
            raise value
        return value


# 1. 普通闲聊 + 模型说接 → 生成 speak.derive 候选，reason 含 reply_hint
def test_derive_candidate_from_model_hint():
    model = Model(json.dumps({"should_derive": True, "reply_hint": "问她忙完没有"}))
    spec = derive.derive_candidate(
        text="已经都处理完了给ai处理的", event_type="user_message", model_fn=model,
    )
    assert spec is not None
    assert spec["action"] == "speak.derive"
    assert spec["source"] == "derive:model"
    assert "忙完" in spec["reason"]
    assert model.calls == 1


def test_derive_candidate_reaches_choice_gate():
    # 走进 choice：speak.derive 是日常出声动作，mid 档直接 do（睡眠/工作门另行压制）。
    out = choice_tick(
        {"tier": "mid"},
        perc(derive={"action": "speak.derive", "source": "derive:model",
                     "strength": 0.60, "reason": "问她忙完没有", "query": "已经处理完了"}),
        now=1000.0,
    )
    actions = [(a["action"], a["type"]) for a in out["actions"]]
    assert ("speak.derive", "do") in actions


# 2. 问句 → 粗筛拦下，不调模型
def test_question_skips_model():
    model = Model(json.dumps({"should_derive": True, "reply_hint": "不该被用到"}))
    assert derive.derive_candidate(text="在吗？", event_type="question", model_fn=model) is None
    assert derive.derive_candidate(text="你吃了吗", event_type="user_message", model_fn=model) is None
    assert model.calls == 0


# 3. 过短 / 纯语气词 → 不调模型
def test_short_text_skips_model():
    model = Model(json.dumps({"should_derive": True, "reply_hint": "不该被用到"}))
    assert derive.derive_candidate(text="嗯", event_type="user_message", model_fn=model) is None
    assert derive.derive_candidate(text="知道了", event_type="user_message", model_fn=model) is None
    assert model.calls == 0


# 4. 道别 / 睡觉 / 上班语义 → 不调模型（owner_state 门接走）
def test_farewell_and_owner_state_skip_model():
    model = Model(json.dumps({"should_derive": True, "reply_hint": "不该被用到"}))
    for text in ("睡了", "我去上班了", "晚安啦", "我先忙，晚点聊"):
        assert derive.derive_candidate(text=text, model_fn=model) is None, text
    assert model.calls == 0


def test_pending_ask_skips_model():
    model = Model(json.dumps({"should_derive": True, "reply_hint": "不该被用到"}))
    assert derive.derive_candidate(
        text="今天数据同步好了", pending_asks=True, model_fn=model,
    ) is None
    assert model.calls == 0


# 5. 模型说 should_derive=false → 不生成
def test_model_declines():
    model = Model(json.dumps({"should_derive": False, "reply_hint": ""}))
    assert derive.derive_candidate(text="今天数据同步好了", model_fn=model) is None
    assert model.calls == 1


# 6. 非 JSON → 重试一次后仍失败 → 不生成
def test_non_json_falls_back_after_retry():
    model = Model("我觉得可以接一句", "还是随便聊聊吧")
    assert derive.derive_candidate(text="今天数据同步好了", model_fn=model) is None
    assert model.calls == 2


def test_empty_then_json_retry_succeeds():
    model = Model("", json.dumps({"should_derive": True, "reply_hint": "问问数据对不对"}))
    spec = derive.derive_candidate(text="今天数据同步好了", model_fn=model)
    assert spec is not None and "数据" in spec["reason"]
    assert model.calls == 2


# 7. 模型异常 → 不生成、不抛
def test_model_exception_is_swallowed():
    model = Model(RuntimeError("provider down"))
    assert derive.derive_candidate(text="今天数据同步好了", model_fn=model) is None


# 8. speak.derive 在 SPEAK_ACTIONS 里，能被 outlet 转成私密参考
def test_outlet_turns_derive_into_private_note():
    assert "speak.derive" in outlet.SPEAK_ACTIONS
    plans = outlet.build_pushes(
        [{"type": "do", "action": "speak.derive", "reason": "问她忙完没有"}]
    )
    assert len(plans) == 1
    plan = plans[0]
    assert plan["kind"] == "do_voice"
    assert plan["action"] == "speak.derive"
    assert "顺着主人刚才的话接一句" in plan["note"]
    assert "问她忙完没有" in plan["note"]
    assert plan["kwargs"]["ai_behavior"] == "respond"


# 9. 合成事件（origin=override）绝不被当成主人原话
def test_override_events_are_not_user_text():
    events = [ev("user_message", "我回来了", origin="override", claimed_origin="user_text")]
    assert derive.latest_user_text(events) == ("", "")
    model = Model(json.dumps({"should_derive": True, "reply_hint": "不该被用到"}))
    assert derive.derive_candidate(text="", model_fn=model) is None
    assert model.calls == 0


# ── 10. 第2档：先查权限内只读工具，再把结果喂给模型综合 ──
import types  # noqa: E402

import pytest  # noqa: E402

_HERE = os.path.dirname(os.path.abspath(__file__))
_PLUGIN_ROOT = os.path.dirname(os.path.dirname(_HERE))
_PLUGINS_DIR = os.path.dirname(_PLUGIN_ROOT)
for _path in (_PLUGIN_ROOT, _PLUGINS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _plugin_class():
    """装最小 ``plugin.sdk`` 桩后导入 her_heart（同 test_permission_bridge 的做法）。"""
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
    had_module = "her_heart" in sys.modules
    sys.modules.update({"plugin": types.ModuleType("plugin"),
                        "plugin.sdk": types.ModuleType("plugin.sdk"),
                        "plugin.sdk.plugin": sdk_plugin})
    try:
        import her_heart  # noqa: PLC0415 - 只在装了桩之后导入
        # 预加载方法里的懒相对导入（``from .engine import derive``）。
        import her_heart.engine.derive  # noqa: F401,PLC0415
    except Exception as exc:  # pragma: no cover - 宿主 SDK 完全不可用时跳过
        pytest.skip("宿主 SDK 不可用：%s" % type(exc).__name__)
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
    cls = sys.modules["her_heart"].HerHeartPlugin
    if not had_module:
        # 别把桩导出的 her_heart 留在缓存里，免得影响其它「真实 SDK 才跑」的用例。
        sys.modules.pop("her_heart", None)
    return cls


def test_needs_fact_lookup_hits():
    for text in ("谁处理的哪几条", "我最近在干嘛", "帮我看看我在忙什么",
                 "查一下进程", "浏览了什么"):
        assert derive.needs_fact_lookup(text) is True, text


def test_needs_fact_lookup_misses():
    for text in ("mua", "今天下雨了", "", None, "晚安啦", "已经都处理完了给ai处理的"):
        assert derive.needs_fact_lookup(text) is False, text


def test_derive_candidate_passes_fact_result_into_prompt():
    seen = {}

    def model(prompt):
        seen["prompt"] = prompt
        return json.dumps({"should_derive": True,
                           "reply_hint": "根据浏览记录：最近常看技术文档，接一句"})

    spec = derive.derive_candidate(
        text="谁处理的哪几条",
        fact_result="浏览记录：最近常看技术文档",
        model_fn=model,
    )
    assert spec is not None
    # 查到的结果必须真的进提示词
    assert "浏览记录：最近常看技术文档" in seen["prompt"]
    assert "你已经查到" in seen["prompt"]
    # reason 是模型基于查到的事实给出的方向
    assert "技术文档" in spec["reason"]


def test_derive_candidate_without_fact_keeps_old_prompt():
    seen = {}

    def model(prompt):
        seen["prompt"] = prompt
        return json.dumps({"should_derive": True, "reply_hint": "问她忙完没有"})

    spec = derive.derive_candidate(text="已经都处理完了给ai处理的", model_fn=model)
    assert spec is not None
    assert "你已经查到" not in seen["prompt"]


def _fake_host(plugin, replies):
    fake = types.SimpleNamespace()
    calls = []

    def call_entry(self, entry, args=None, timeout=2.0):
        calls.append((entry, dict(args or {})))
        return replies.get(entry)

    fake._call_entry = types.MethodType(call_entry, fake)
    fake._info_result = plugin._info_result
    return fake, calls


def test_lookup_fact_for_derive_returns_summary():
    plugin = _plugin_class()
    fake, calls = _fake_host(plugin, {
        "browser_history_insights:history_analyze_now":
            {"ok": True, "summary": "浏览记录：最近常看技术文档"},
    })
    got = plugin._lookup_fact_for_derive(fake, "谁处理的哪几条")
    assert got == "浏览记录：最近常看技术文档"
    assert calls[0] == ("browser_history_insights:history_analyze_now", {})


def test_lookup_fact_for_derive_skips_denied_entries():
    plugin = _plugin_class()
    fake, calls = _fake_host(plugin, {
        "browser_history_insights:history_analyze_now":
            {"status": "denied", "message": "history 未授权"},
        "browser_history_insights:process_status_now":
            {"ok": True, "summary": "进程：Code.exe 正在跑"},
    })
    got = plugin._lookup_fact_for_derive(fake, "看看进程")
    assert got == "进程：Code.exe 正在跑"
    assert [c[0] for c in calls] == [
        "browser_history_insights:history_analyze_now",
        "browser_history_insights:process_status_now",
    ], "权限关的入口必须被跳过，继续试下一个只读入口"


def test_lookup_fact_for_derive_empty_when_all_fail():
    plugin = _plugin_class()
    fake, calls = _fake_host(plugin, {})
    assert plugin._lookup_fact_for_derive(fake, "我最近在干嘛") == ""
    assert len(calls) == 5, "五个只读入口都要试过才放弃"


def test_derive_reply_candidate_wires_lookup_into_prompt():
    plugin = _plugin_class()
    fake = types.SimpleNamespace()
    prompts = []
    lookups = []

    def derive_completion(prompt):
        prompts.append(prompt)
        return json.dumps({"should_derive": True, "reply_hint": "顺着查到的记录接一句"})

    def lookup(text):
        lookups.append(text)
        return "浏览记录：最近常看技术文档"

    fake._derive_completion = derive_completion
    fake._lookup_fact_for_derive = lookup
    fake._activity_context = lambda: ""
    fake._companion_affect = lambda: None
    payload = {
        "events": [ev("user_message", "谁处理的哪几条", origin="user_text")],
        "mood": {},
        "situation": {},
    }
    obs = {"errors": [], "recent_dialog": []}
    spec = plugin._derive_reply_candidate(fake, payload, obs, {"pending_asks": {}})
    assert spec is not None and spec["action"] == "speak.derive"
    assert lookups == ["谁处理的哪几条"], "命中关键词才查"
    assert "浏览记录：最近常看技术文档" in prompts[0]
    assert obs["errors"] == []


def test_derive_reply_candidate_skips_lookup_for_small_talk():
    plugin = _plugin_class()
    fake = types.SimpleNamespace()
    lookups = []

    def lookup(text):
        lookups.append(text)
        return "不该被查到"

    fake._derive_completion = lambda prompt: json.dumps(
        {"should_derive": True, "reply_hint": "问她忙完没有"})
    fake._lookup_fact_for_derive = lookup
    fake._activity_context = lambda: ""
    fake._companion_affect = lambda: None
    payload = {
        "events": [ev("user_message", "已经都处理完了给ai处理的", origin="user_text")],
        "mood": {},
        "situation": {},
    }
    obs = {"errors": [], "recent_dialog": []}
    spec = plugin._derive_reply_candidate(fake, payload, obs, {"pending_asks": {}})
    assert spec is not None
    assert lookups == [], "闲聊不查工具，省成本"


# ── 11. 第3层：最近一条已经是 AI 发言 → 主模型已接住，derive 不抢话 ──
def _neutral_payload():
    return {
        "events": [ev("user_message", "今天数据同步好了", origin="user_text")],
        "mood": {},
        "situation": {},
    }


def test_derive_reply_candidate_returns_none_when_last_msg_is_ai():
    plugin = _plugin_class()
    fake = types.SimpleNamespace()
    prompts = []
    fake._derive_completion = lambda prompt: (
        prompts.append(prompt) or json.dumps(
            {"should_derive": True, "reply_hint": "不该被用到"}))
    obs = {"errors": [], "recent_dialog": [], "last_msg_type": "ai"}
    spec = plugin._derive_reply_candidate(fake, _neutral_payload(), obs, {"pending_asks": {}})
    assert spec is None
    assert prompts == [], "主模型已接住时连模型都不该调"


def test_derive_reply_candidate_proceeds_when_last_msg_is_human():
    plugin = _plugin_class()
    fake = types.SimpleNamespace()
    prompts = []
    fake._derive_completion = lambda prompt: (
        prompts.append(prompt) or json.dumps(
            {"should_derive": True, "reply_hint": "问问数据对不对"}))
    fake._activity_context = lambda: ""
    fake._companion_affect = lambda: None
    obs = {"errors": [], "recent_dialog": [], "last_msg_type": "human"}
    spec = plugin._derive_reply_candidate(fake, _neutral_payload(), obs, {"pending_asks": {}})
    assert spec is not None and spec["action"] == "speak.derive"
    assert len(prompts) == 1


