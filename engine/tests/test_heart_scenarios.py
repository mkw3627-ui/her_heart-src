# -*- coding: utf-8 -*-
"""离线三剧本 + 分层断言（H01 起；后续片只加 LAYER_CHECKS）。"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = os.path.abspath(os.path.join(_HERE, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))
_SCENARIOS = os.path.join(_HERE, "scenarios")
for p in (_PLUGIN, _ENGINE, _SCENARIOS):
    if p not in sys.path:
        sys.path.insert(0, p)

import heart_scenarios  # noqa: E402


def test_all_scenarios_run():
    runs = heart_scenarios.run("all")
    assert set(runs) == set(heart_scenarios.SCENARIOS)
    for name, steps in runs.items():
        assert steps, name
        for step in steps:
            assert step["inner"], (name, step["i"])


def test_all_layer_checks_pass():
    assert heart_scenarios.run_checks() == []
