# -*- coding: utf-8 -*-
"""她的心 · 心流层（六层：情绪片段 / 心思流 / 行为谱 / 冲突弧线 / 话语形态 / 为他着想）。

纯函数包：不读文件、不联网、不读时钟、不用全局随机。设计见 her_heart/DESIGN_心流_v1.md，
实施顺序见 her_heart/PLAN_心流_实施_v1.md。
"""
from .schema import empty_frame, normalize_heart, rng_for  # noqa: F401
from .signals import build_signals  # noqa: F401
from .step import heart_step  # noqa: F401
