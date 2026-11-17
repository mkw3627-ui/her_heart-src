# -*- coding: utf-8 -*-
"""表达出口单测：一切都走宿主原生管线（离线，不发网络）。

新契约（对应「不是主人物说的话」投诉）：
- 发言 = 私密（visibility=[]）+ ai_behavior="respond" + 内部参考文本，
  由主人物模型用自己的话说；插件不再发可见气泡、不再发模板台词。
- 没有原生执行器的动作不出声（练歌 / 整理 / 理心情 / 计划）。
- music.play 走宿主原生 ``music_play_url`` 播放消息。
"""

import os
import sys

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

from outlet import build_pushes, deliver, intent_note  # noqa: E402


def act(kind, action, message=None, redline=False, reason="test", **extra):
    item = {"type": kind, "action": action, "message": message, "redline": redline, "reason": reason}
    item.update(extra)
    return item


# ── 人格出口：私密参考，不是可见气泡、不是台词 ──
def test_do_speech_goes_through_persona_note():
    plans = build_pushes([act("do", "speak.greet")])
    assert len(plans) == 1
    plan = plans[0]
    assert plan["kind"] == "do_voice"
    kwargs = plan["kwargs"]
    assert kwargs["visibility"] == []          # 不再出现 her_heart 可见气泡
    assert kwargs["ai_behavior"] == "respond"  # 交给主人物模型生成台词
    text = kwargs["parts"][0]["text"]
    assert "不是台词" in text and "不要照读" in text
    assert "打个招呼" in text


def test_non_executable_do_is_silent():
    for action in ("music.practice", "memory.organize", "mood.reflect", "goal.plan"):
        assert build_pushes([act("do", action)]) == []


def test_ask_is_voiced_by_persona_to_user():
    plans = build_pushes([act("ask", "music.play", message="主人，我可以放一首歌吗？")])
    assert plans[0]["kind"] == "ask_voice"
    kwargs = plans[0]["kwargs"]
    assert kwargs["visibility"] == []
    assert kwargs["ai_behavior"] == "respond"
    assert "想先问主人" in kwargs["parts"][0]["text"]
    # 引擎的模板 message 不得原样外发
    assert "我可以放一首歌吗" not in kwargs["parts"][0]["text"]


def test_redline_only_asks_never_executes():
    plans = build_pushes([act("ask", "cost.purchase", redline=True)])
    assert len(plans) == 1
    assert plans[0]["kind"] == "ask_voice"
    assert "只能问" in plans[0]["kwargs"]["parts"][0]["text"]
    assert all(not plan["kind"].startswith("do") for plan in plans)


def test_log_actions_are_silent():
    assert build_pushes([act("log", "memory.organize", message="（心里记下）")]) == []


def test_voice_is_capped_per_tick():
    plans = build_pushes([act("ask", "music.play"), act("do", "speak.greet")])
    assert [plan["kind"] for plan in plans] == ["ask_voice"]


def test_target_lanlan_is_bounded():
    plans = build_pushes([act("do", "speak.greet")], target_lanlan="示例角色")
    assert plans[0]["kwargs"]["target_lanlan"] == "示例角色"
    plans = build_pushes([act("do", "speak.greet")], target_lanlan="x" * 81)
    assert "target_lanlan" not in plans[0]["kwargs"]


def test_intent_note_has_no_template_sentence():
    note = intent_note("speak.greet", "事件 user_return 触发", asking=False)
    assert "主人，我在这儿" not in note
    assert "插件内部参考" in note


# 宿主记忆入库没有逐条排除标记；插件侧唯一能做到的「排除」是：
# 永远不把插件写的句子放进 chat 可见流（只有主人物自己的话会进入对话/记忆）。
def test_plugin_text_never_enters_chat_visible_stream():
    plans = build_pushes(
        [
            act("ask", "music.play", message="主人，我可以放一首歌吗？"),
            act("do", "speak.greet"),
            act("do", "music.play"),
            act("log", "memory.organize", message="（心里记下）"),
        ]
    )
    assert plans  # 有发声与播放计划
    for plan in plans:
        kwargs = plan.get("kwargs") or {}
        assert "chat" not in (kwargs.get("visibility") or [])


# ── music.play：宿主原生播放消息 ──
def test_music_play_uses_native_executor():
    plans = build_pushes([act("do", "music.play")])
    assert plans[0]["kind"] == "music_play"

    used = {}

    def executor(plan):
        used["plan"] = plan
        return {"ok": True, "submitted": True, "track": {"name": "Remember", "artist": "yuigot"}}

    receipts = deliver(lambda **kwargs: {"submitted": True}, plans, executor=executor)
    assert used["plan"]["action"] == "music.play"
    assert receipts[0]["ok"] is True


def test_deliver_parses_receipts_and_failures():
    plans = build_pushes([act("ask", "file.delete", redline=True), act("do", "music.play")])
    assert [plan["kind"] for plan in plans] == ["ask_voice", "music_play"]

    def ok_push(**kwargs):
        return {"submitted": True}

    receipts = deliver(ok_push, plans, executor=lambda plan: {"ok": False, "error": "no query"})
    assert receipts[0]["ok"] is True
    assert receipts[1]["ok"] is False

    def bad_push(**kwargs):
        raise RuntimeError("host refused")

    receipts = deliver(bad_push, plans, executor=lambda plan: {"ok": True})
    assert receipts[0]["ok"] is False
    assert "host refused" in str(receipts[0]["receipt"])


# ── 出口语义升级：从「提一句」到「评价 / 吐槽 / 说缘由」（2026-11-11）──
def test_comment_actions_are_evaluations_not_mentions():
    music = intent_note("speak.comment.music", "主人正在听《晴天》— 周杰伦：约 96 BPM",
                        asking=False)
    assert "评价" in music
    assert "提一句" not in music
    video = intent_note("speak.comment.video", "主人正在看视频《离谱实验》", asking=False)
    assert "评价" in video
    assert "提一句" not in video
    assert "热评" in video          # 描述里点名可用的深素材
    # 有素材也不许编：没写到的细节不准补
    assert "不许编" in music and "不许编" in video


def test_evaluation_hint_is_scoped_to_comment_actions():
    greet = intent_note("speak.greet", "test", asking=False)
    assert "评价" not in greet
    assert "不许编" not in greet
    ask = intent_note("speak.ask.context", "test", asking=True)
    assert "评价" not in ask
