# -*- coding: utf-8 -*-
"""权限桥 + 主动只读收集 回归（离线，不连宿主、不碰真实 %LOCALAPPDATA%）。

对应主人 2026-11-11 的要求：
- 开关全开 = 长期同意：她自己去看 / 去收，不征得同意、不产生 ask；
- 只有开着的类别能访问，关着的只留一条「当前档未授权，我先只记着」，不重试；
- 权限表永远解锁不了明面（music.*）与红线（花钱 / 删除 / 对外发送）；
- 每拍主动挑一项收集任务，结果写进她的记忆；全关时只记日志。

隔离：所有测试都在临时 ``NEKO_CONTROL_RUNTIME_POLICY_ROOT`` 下读策略，
``NEKO_AUTONOMY_TIER=hell`` 固定三档缩放（间隔 300s / 每日 8 次）。
"""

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

import permission_bridge as pb  # noqa: E402
from choice import INFO_DENIED_MESSAGE, choice_tick  # noqa: E402

_BHI_DIR = os.path.join(os.path.dirname(_PLUGIN_ROOT), "browser_history_insights")
_NOW = 1_800_000_000.0  # 固定时钟：2027-01-15 左右，不依赖真实时间


@pytest.fixture(autouse=True)
def _isolated_policy(tmp_path, monkeypatch):
    monkeypatch.setenv("NEKO_CONTROL_RUNTIME_POLICY_ROOT", str(tmp_path))
    monkeypatch.setenv("NEKO_AUTONOMY_TIER", "hell")
    return tmp_path


def _toml(flags):
    """按 FLAGS 生成策略文本；flags 里没有的键一律 false。"""
    sections = {}
    for flag, (section, key) in pb.FLAGS.items():
        sections.setdefault(section, {})[key] = bool(flags.get(flag, False))
    for extra in ("camera", "desktop_capture"):
        sections.setdefault(extra, {})["enabled"] = bool(flags.get(extra, False))
    lines = ["[plugin]", 'id = "browser_history_insights"', ""]
    for section in sorted(sections):
        lines.append("[%s]" % section)
        for key in sorted(sections[section]):
            lines.append("%s = %s" % (key, "true" if sections[section][key] else "false"))
        lines.append("")
    return "\n".join(lines)


def _write(root, flags):
    path = root / "owner_runtime_policy_v1.toml"
    path.write_text(_toml(flags), encoding="utf-8")
    return path


def _all_on():
    flags = {flag: True for flag in pb.FLAGS}
    flags["camera"] = True
    flags["desktop_capture"] = True
    # 同一摄像头：一次性观察（context_camera）与连续陪伴（camera_watch）互斥；
    # 「全开」按陪伴摄像头这一档算，一次性观察让位。
    flags["context_camera"] = False
    return flags


def _all_off():
    return {flag: False for flag in pb.FLAGS}


def _percepts(switches, **extra):
    base = {
        "user_active": False, "user_busy": False, "quiet_hours": False,
        "mood": None, "events": [], "memory": {"priors": {}, "facts": []},
        "permissions": {"ok": True, "tier": "hell", "switches": switches, "path": "test"},
    }
    base.update(extra)
    return base


def _info_actions(out):
    return [a for a in out["actions"] if str(a.get("action") or "").startswith("info.")]


# ── 1. 开关全开 = 自由访问（不用同意、不产生 ask）────────────────────────－
def test_all_on_beat_collects_without_asking(tmp_path):
    path = _write(tmp_path, _all_on())
    shots, error = pb.read_switches(path)
    assert error == ""
    assert shots["history"] and shots["web_research_search"] and shots["camera_watch"]

    out = choice_tick(None, _percepts(shots), now=_NOW)
    picked = _info_actions(out)
    assert picked, "全开时这一拍必须自己出去收集"
    assert picked[0]["type"] == "do"
    assert picked[0]["permission_allowed"] is True
    assert picked[0]["permission_flag"]
    assert picked[0]["reason_code"].startswith("permission_granted:")
    assert not [a for a in out["actions"] if a["type"] == "ask" and a["action"].startswith("info.")]
    # 状态机：已发起，计数 +1，同一拍不会再来一条。
    task = out["state"]["info"]["tasks"][picked[0]["action"]]
    assert task["state"] == "initiated"
    assert out["state"]["info"]["count"] == 1


# ── 2. 部分开：只有开着的类别可以访问 ───────────────────────────────────－
def test_partial_switches_only_enabled_categories_can_run(tmp_path):
    flags = _all_off()
    flags["owner_prefs"] = True
    flags["desktop_capture"] = True  # media_watch / 桌面类别仍是关的
    path = _write(tmp_path, flags)
    shots, error = pb.read_switches(path)
    assert error == ""
    assert pb.grant("info.owner.prefs", shots)["allowed"] is True
    assert pb.grant("info.history.analyze", shots)["allowed"] is False
    assert pb.grant("info.media.status", shots)["allowed"] is False

    # 内存里有事实（memory_gap 不触发）、主人不在场、没有倾向：只轮到 daily 任务。
    permitted, denied = set(), set()
    state = None
    now = _NOW
    for _ in range(40):
        out = choice_tick(state, _percepts(shots), now=now)
        state = out["state"]
        for action in _info_actions(out):
            (permitted if action["permission_allowed"] else denied).add(action["action"])
        now += 300.0
    assert permitted == {"info.owner.prefs"}
    assert "info.history.analyze" in denied
    assert "info.bili.status" in denied


# ── 3. 全关：只记一条「当前档未授权，我先只记着」，不重试、不提问 ─────────－
def test_all_off_logs_exactly_once_per_task_and_never_retries(tmp_path):
    path = _write(tmp_path, _all_off())
    shots, error = pb.read_switches(path)
    assert error == ""
    assert not any(shots[flag] for flag in pb.INFO_TASKS["info.history.analyze"]["flags"])

    state = None
    now = _NOW
    logged = []
    asked = []
    collected = []
    for _ in range(60):  # 一小时，够把每条议程过两遍
        out = choice_tick(state, _percepts(shots), now=now)
        state = out["state"]
        for action in out["actions"]:
            if action["type"] == "log" and action["action"].startswith("info."):
                logged.append(action)
            elif action["type"] == "ask":
                asked.append(action)
            elif action["action"].startswith("info.") and action["type"] == "do":
                collected.append(action)
        now += 60.0

    assert not asked, "权限表关着时绝不能变成一次提问"
    assert not collected, "权限表关着时绝不能真的去访问"
    assert logged, "全关时也要留下「我先只记着」的痕迹"
    assert all(a["message"] == INFO_DENIED_MESSAGE for a in logged)
    assert all(a["reason_code"].startswith("permission_denied:") for a in logged)
    actions = [a["action"] for a in logged]
    assert len(actions) == len(set(actions)), "同一任务只记一次，不重试循环"


# ── 4. 层级撤销：父开关关掉，子授权一律失效 ─────────────────────────────－
def test_hierarchy_revocation_cases(tmp_path):
    root = tmp_path

    flags = _all_off()
    flags.update({"history": False, "trust_history": True})
    shots, _ = pb.read_switches(_write(root, flags))
    assert shots["trust_history"] is False

    flags = _all_off()
    flags.update({"web_research": False, "web_research_search": True,
                  "web_research_fetch": True, "auto_browse": True})
    shots, _ = pb.read_switches(_write(root, flags))
    assert shots["web_research_search"] is False
    assert shots["web_research_fetch"] is False
    assert shots["auto_browse"] is False
    assert shots["web_research_robots"] is True  # 只做限制，恒为开

    flags = _all_off()
    flags.update({"camera": True, "camera_watch": True, "context_camera": True})
    shots, _ = pb.read_switches(_write(root, flags))
    assert shots["camera_watch"] is False, "同一摄像头：一次性观察与连续陪伴互斥"

    flags = _all_off()
    flags.update({"desktop_capture": True, "windows": True, "window_capture": True,
                  "window_trust": True, "window_restore": True})
    shots, _ = pb.read_switches(_write(root, flags))
    assert shots["window_restore"] is True
    flags["window_trust"] = False
    shots, _ = pb.read_switches(_write(root, flags))
    assert shots["window_restore"] is False

    flags = _all_off()
    flags.update({"web_research": True, "web_research_fetch": True,
                  "web_research_session": True, "web_research_login": True,
                  "bili_interact": True})
    shots, _ = pb.read_switches(_write(root, flags))
    assert shots["bili_interact"] is True
    flags["web_research_session"] = False
    shots, _ = pb.read_switches(_write(root, flags))
    assert shots["bili_interact"] is False


# ── 5. 身份不符 / 文件不存在：一律当未授权（fail closed）─────────────────－
def test_missing_or_foreign_policy_is_denied(tmp_path):
    switches, error = pb.read_switches(tmp_path / "owner_runtime_policy_v1.toml")
    assert error.startswith("policy_unreadable")
    assert not any(value for key, value in switches.items() if key != "web_research_robots")

    foreign = tmp_path / "owner_runtime_policy_v1.toml"
    foreign.write_text('[plugin]\nid = "someone_else"\n\n[history]\nenabled = true\n', "utf-8")
    switches, error = pb.read_switches(foreign)
    assert error == "policy_identity_mismatch"
    assert switches["history"] is False


# ── 6. 权限表解锁不了红线；music.* 由主人另行授权（不是权限表给的）─────────－
def test_permission_table_never_unlocks_redline(tmp_path):
    shots, error = pb.read_switches(_write(tmp_path, _all_on()))
    assert error == ""

    def event(kind, text):
        return {"type": kind, "text": text, "ts": _NOW}

    out = choice_tick(None, _percepts(
        shots,
        user_active=True,
        events=[event("music_request", "放首歌吧")],
    ), now=_NOW)
    music = [a for a in out["actions"] if a["action"] == "music.play"]
    # 2026-11-11 主人明确「放歌不要问」：music.* 默认 do。
    assert music and music[0]["type"] == "do", "music.* 已按主人授权直接做"

    out = choice_tick(None, _percepts(
        shots,
        user_active=True,
        events=[event("payment_request", "帮我买一个")],
    ), now=_NOW)
    redline = [a for a in out["actions"] if a["action"] == "cost.purchase"]
    assert redline and redline[0]["type"] == "ask" and redline[0]["redline"] is True


# ── 7. 与「为她所控」源文件的结构一致性（同构副本不能漂）────────────────－
def test_flags_and_hierarchy_match_browser_history_insights(tmp_path):
    if not os.path.isfile(os.path.join(_BHI_DIR, "panel_policy.py")):
        pytest.skip("browser_history_insights 未安装")
    sys.path.insert(0, _BHI_DIR)
    try:
        import panel_policy  # noqa: PLC0415 - 只在这个一致性测试里加载
    finally:
        sys.path.remove(_BHI_DIR)
    assert set(panel_policy.FLAGS) == set(pb.FLAGS), "开关清单必须逐条一致"

    for name, flags in (
        ("all_on", _all_on()),
        ("all_off", _all_off()),
        ("partial", {**_all_off(), "history": True, "web_research": True,
                     "web_research_fetch": True, "web_research_session": True,
                     "camera": True, "camera_watch": True, "context_camera": True,
                     "windows": True, "window_capture": True}),
    ):
        path = tmp_path / ("cmp_%s.toml" % name)
        path.write_text(_toml(flags), encoding="utf-8")
        theirs = panel_policy.read_switches(path)
        ours, error = pb.read_switches(path)
        assert error == ""
        assert ours == theirs, "层级撤销语义必须与源文件逐条一致（%s）" % name


# ── 8. 主动驱动的执行 / 落记忆 / 全关只记日志 ─────────────────────────────－
class _Ledger:
    def __init__(self):
        self.rows = []

    def record_experience(self, **kwargs):
        self.rows.append(kwargs)
        return {"id": "exp%d" % len(self.rows)}


class _FakeHost:
    """只填 _collect_info / _settle_info / _record_info_memory 需要的字段。"""

    def __init__(self, reply):
        self.reply = reply
        self.calls = []
        self.ledger = _Ledger()
        self.logger = types.SimpleNamespace(warning=lambda *a, **k: None)
        self._log_file = types.SimpleNamespace(name="decision_log.jsonl")
        self._growth_ledger = lambda: self.ledger


def _host_class():
    try:
        import her_heart  # noqa: PLC0415 - 需要宿主 SDK（离线测试桩）
    except Exception as exc:  # pragma: no cover - 没有桩时跳过
        pytest.skip("宿主 SDK 不可用：%s" % type(exc).__name__)
    return her_heart.HerHeartPlugin


def _host_class_with_shim():
    """不依赖真实宿主 SDK：装一个最小 ``plugin.sdk.plugin`` 桩再导入 her_heart。

    只给不碰宿主回调的纯方法测试用（例如 ``_enrich_mood``）；
    ``_host_class()`` 的「真实 SDK 才跑」语义保持不变。
    """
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


def test_driver_all_on_collects_and_writes_memory():
    plugin = _host_class()
    fake = _FakeHost({"ok": True, "summary": "浏览记录：最近常看技术文档"})
    fake._call_entry = types.MethodType(
        lambda self, entry, args=None, timeout=2.0: (self.calls.append((entry, dict(args or {})))
                                                     or self.reply), fake)
    fake._record_info_memory = types.MethodType(plugin._record_info_memory, fake)
    fake._info_result = plugin._info_result

    action = {"action": "info.history.analyze", "type": "do", "permission_allowed": True}
    ok, detail = plugin._collect_info(fake, action)
    assert ok is True and "浏览记录" in detail
    assert fake.calls and fake.calls[0][0] == "browser_history_insights:history_analyze_now"

    state = {"info": pb.normalize_info({"tasks": {"info.history.analyze": {
        "state": "initiated", "at": _NOW, "flag": "history,history_probe", "day": "2027-01-15"}}})}
    delivered = [{"kind": "info_collect", "action": "info.history.analyze",
                  "receipt": {"degraded": False, "detail": detail}}]
    plugin._settle_info(fake, state, [action], delivered)
    assert state["info"]["tasks"]["info.history.analyze"]["state"] == "done"
    assert state["info"]["log"][-1]["ok"] is True
    assert fake.ledger.rows, "收集结果必须写进她的记忆（成长账本）"
    assert fake.ledger.rows[0]["source"] == "self_action"
    assert "info" in fake.ledger.rows[0]["tags"]


def test_driver_all_off_only_logs_never_calls_entries():
    plugin = _host_class()
    fake = _FakeHost({"ok": True, "summary": "不该被调用"})
    fake._call_entry = types.MethodType(
        lambda self, entry, args=None, timeout=2.0: self.calls.append((entry, args)) or self.reply,
        fake)
    actions = [{"type": "log", "action": "info.history.analyze",
                "message": INFO_DENIED_MESSAGE,
                "reason_code": "permission_denied:history,history_probe"}]
    receipts, details = plugin._execute_local(fake, actions, [])
    assert receipts == [] and details == []
    assert fake.calls == [], "未授权的收集绝不能真的去访问"


# ── 9. A1：curious 议程不再依赖「好奇倾向 >= 0.55」──────────────────────－
def test_curious_agenda_does_not_require_tendency(tmp_path):
    shots, _ = pb.read_switches(_write(tmp_path, _all_on()))
    percepts = _percepts(shots)  # 刻意不带 tendencies
    # memory_gap 关闭（有事实）、owner_active 关闭（主人不活跃）→ 只剩 curious 议程。
    percepts["memory"] = {"priors": {}, "facts": [{"text": "主人在写代码"}]}
    out = choice_tick(None, percepts, now=_NOW)
    picked = _info_actions(out)
    assert picked and picked[0]["action"] == "info.window.list"
    assert picked[0]["permission_allowed"] is True


# ── 10. A2：每日次数用满也不再否决巡视 ───────────────────────────────－
def test_daily_count_no_longer_blocks_collection(tmp_path):
    shots, _ = pb.read_switches(_write(tmp_path, _all_on()))
    state = {"info": {"day": pb.day_key(_NOW), "count": 999,
                      "last_at": 0.0, "tasks": {}, "log": []}}
    out = choice_tick(state, _percepts(shots), now=_NOW)
    picked = _info_actions(out)
    assert picked and picked[0]["type"] == "do", "count 用满后仍必须继续巡视"


# ── 11. A3：没有情绪源 → 中性倾向 0.5 兜底，不抛异常 ─────────────────－
def test_enrich_mood_neutral_fallback_without_source():
    plugin = _host_class_with_shim()
    fake = types.SimpleNamespace(_persona="", _weather_condition=lambda: "晴")
    enrich = types.MethodType(plugin._enrich_mood, fake)
    mood = enrich(None, now=_NOW, gap=0.0, owner_returned=False, activity_hint="")
    assert mood["tendencies"] == {
        "talkative": 0.5, "curious": 0.5, "patience": 0.5, "daring": 0.5,
    }
