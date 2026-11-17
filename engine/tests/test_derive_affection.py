# -*- coding: utf-8 -*-
"""derive 情感互动闸门（DERIVE_GATE_STEPS 第1层 + 第2层）单测。

只测纯逻辑：情感 / 夸赞词表命中 → 不 derive、不调模型；
普通信息陈述不受影响；提示词里带「纯情感表达必须 false」的场景判断。
不真调 API、不写 recent.json、不做键鼠注入。
"""

import json
import os
import sys

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

import derive  # noqa: E402


class Model:
    """假模型：只记录被调了几次。"""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = 0

    def __call__(self, prompt):
        self.calls += 1
        if not self.replies:
            return None
        return self.replies.pop(0)


# ── 第 1 层：情感互动 / 夸赞 → affection，不接 ──

def test_affection_praise_blocked():
    """用户实际触发的例子：「还是宝宝好~」→ affection。"""
    assert derive.coarse_gate("还是宝宝好~") == (False, "affection")


def test_affection_intimacy_blocked():
    for text in ("老婆最好了", "mua mua", "我想你了", "抱抱你呀", "蹭蹭你呀"):
        assert derive.coarse_gate(text) == (False, "affection"), text


def test_praise_blocked():
    for text in ("你真好呀", "今天真乖", "好棒啊你", "真厉害啊你"):
        assert derive.coarse_gate(text) == (False, "affection"), text


# ── 不命中：信息分享 / 陈述仍可进入模型判断 ──

def test_informative_statement_not_affection():
    assert derive.coarse_gate("数据对好了") == (True, "ok")
    assert derive.coarse_gate("今天下午去了一趟超市") == (True, "ok")


# ── 不调模型：命中的话直接 fail closed ──

def test_affection_does_not_call_model():
    model = Model(json.dumps({"should_derive": True, "reply_hint": "接一句"}))
    spec = derive.derive_candidate(text="还是宝宝好~", event_type="user_message",
                                   model_fn=model)
    assert spec is None
    assert model.calls == 0


# ── 第 2 层：提示词加入场景判断 ──

def test_prompt_has_affection_rule():
    prompt = derive.build_prompt("数据对好了")
    assert "纯情感表达" in prompt
    assert "should_derive 必须为 false" in prompt
    # 明确了只有信息 / 陈述 / 值得延续的话题才可 true
    assert "信息 / 陈述 / 值得延续的话题" in prompt
