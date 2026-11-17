# -*- coding: utf-8 -*-
"""原生情绪 → 认知透镜（advisory，只读参考）。

搬自「为她所想」emotion_cognition.py。这里不是情绪检测、不是意识、也不推断
主人情绪；只把宿主已经给出的**公开情绪标签**规范化成透镜结果：
标签 / 中文 / intensity / confidence / 年龄，并明确它不授权任何动作。

未知、不可用、过期一律保持 unknown；不猜、不补。
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

# 只认精确标签，绝不把自由文本当提示词或指令。
_LABELS = {
    'neutral': ('neutral', '平静'), '平静': ('neutral', '平静'), '中性': ('neutral', '平静'),
    'calm': ('calm', '安定'), '放松': ('calm', '安定'), '安定': ('calm', '安定'),
    'happy': ('joy', '愉快'), 'joy': ('joy', '愉快'), '开心': ('joy', '愉快'),
    '高兴': ('joy', '愉快'), '愉快': ('joy', '愉快'),
    'excited': ('excited', '兴奋'), '兴奋': ('excited', '兴奋'),
    'curious': ('curious', '好奇'), '好奇': ('curious', '好奇'),
    'sad': ('sad', '难过'), '难过': ('sad', '难过'), '伤心': ('sad', '难过'),
    'anxious': ('anxious', '不安'), 'worried': ('anxious', '不安'),
    '不安': ('anxious', '不安'), '焦虑': ('anxious', '不安'),
    'angry': ('angry', '生气'), '生气': ('angry', '生气'), '愤怒': ('angry', '生气'),
    'frustrated': ('frustrated', '受挫'), '沮丧': ('frustrated', '受挫'),
    'tired': ('tired', '疲倦'), '疲倦': ('tired', '疲倦'), '疲惫': ('tired', '疲倦'),
}


def _parse_time(value: Any) -> float:
    """宽松解析时间戳；失败返回 0（表示"没有时间依据"）。"""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (ValueError, OverflowError):
            return 0.0
    return 0.0


def _bounded_float(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return None
    if not isinstance(raw, (float, int)):
        return None
    val = float(raw)
    if not 0.0 <= val <= 1.0:
        return None
    return round(val, 3)


def _emotion_status(raw_status: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """只接受窄白名单的公开状态形状。"""
    obj: Any = raw_status.get('emotion')
    if obj is None:
        obj = raw_status.get('mood')
    if isinstance(obj, str):
        return obj.strip().casefold(), {}
    if isinstance(obj, dict):
        label = obj.get('label', obj.get('name', obj.get('primary')))
        if isinstance(label, str):
            return label.strip().casefold(), obj
    return '', {}


_PUBLIC_EMOTION_SCHEMA = 'companion.public_emotion.v1'
_AFFECT_SCHEMA = 'companion.affect_dimensions.v1'


def _finite_in(raw: Any, lo: float, hi: float) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    val = float(raw)
    if val != val or not lo <= val <= hi:  # NaN / 越界
        return None
    return round(val, 3)


def affect_dimensions(raw: Any, *, expected_lanlan: str = '', max_age_seconds: int = 900,
                      now: float | None = None) -> dict[str, Any]:
    """校验只读的 affect_dimensions 载荷（schema / 身份 / 新鲜度 / 范围）。"""
    out: dict[str, Any] = {'status': 'unavailable', 'reason_code': 'not_available',
                           'advisory_only': True, 'simulated': True}
    if not isinstance(raw, dict) or not raw:
        return out
    if raw.get('schema_version') != _AFFECT_SCHEMA:
        out['reason_code'] = 'unsupported_affect_schema'
        return out
    if not raw.get('available') or raw.get('read_only') is not True:
        out['reason_code'] = 'affect_source_unavailable'
        return out
    lanlan = str(raw.get('lanlan') or '')
    if expected_lanlan and lanlan and lanlan != expected_lanlan:
        out['reason_code'] = 'lanlan_mismatch'
        return out
    if not raw.get('mood_enabled'):
        out.update(status='disabled', reason_code='mood_engine_disabled')
        return out
    ts = _parse_time(raw.get('affect_updated_at'))
    instant = float(time.time() if now is None else now)
    if not ts:
        out.update(status='stale', reason_code='missing_timestamp')
        return out
    age = instant - ts
    if ts > instant + 60 or age > max(60, min(3600, int(max_age_seconds))):
        out.update(status='stale', reason_code='affect_signal_expired', age_seconds=int(max(0, age)))
        return out
    valence = _finite_in(raw.get('valence'), -1.0, 1.0)
    arousal = _finite_in(raw.get('arousal'), 0.0, 1.0)
    if valence is None or arousal is None:
        out['reason_code'] = 'invalid_affect_values'
        return out
    out.update(status='ok', reason_code='source_reported', valence=valence, arousal=arousal,
               baseline=_finite_in(raw.get('baseline'), 0.0, 1.0),
               age_seconds=int(max(0, age)), lanlan=lanlan,
               interpretation='由主模型结合对话自行理解；数值不对应任何固定动作或台词。')
    if raw.get('action_active'):
        label = str(raw.get('action_label') or '')[:24]
        out['self_recorded_tool_state'] = label or 'active'
    return out


def emotional_lens(companion: Any, *, cognition: Any = None,
                   max_age_seconds: int = 900, now: float | None = None,
                   enabled: bool = True, expected_lanlan: str = '') -> dict[str, Any]:
    """公开只读缓存 → 有界、安全、只作参考的认知透镜。"""
    result: dict[str, Any] = {
        'schema_version': 'cognition.companion_emotion_lens.v1',
        'source_plugin': 'forever_companion',
        'source_scope': 'public_status_only',
        'status': 'unavailable', 'label': 'unknown', 'label_zh': '未知',
        'intensity': None, 'confidence': None, 'age_seconds': None,
        'reason_code': 'not_available', 'timestamp_basis': 'unknown',
        'advisory_only': True, 'native_role_model_is_owner': True,
        'may_ignore': True, 'cannot_infer_user_emotion': True,
        'not_a_claim_of_subjective_experience': True,
        'does_not_authorize_actions': True, 'does_not_trigger_expression': True,
        'thought_hints': [], 'reasoning_checks': [],
        'model_choice_required_for_interpretation': True,
        'emotion_does_not_set_attention_or_trigger_tools': True,
        'source_signal_reason': '', 'discrete_label_is_optional': True,
    }
    if not enabled:
        result.update(status='disabled', reason_code='emotion_bridge_disabled')
        return result
    if not isinstance(companion, dict) or not companion.get('available'):
        result['reason_code'] = 'companion_unavailable'
        return result
    status = companion.get('status')
    if not isinstance(status, dict):
        result.update(status='unknown', reason_code='invalid_status_shape')
        return result
    if str(status.get('status') or '').casefold() in {'error', 'unavailable', 'denied', 'disabled'}:
        result.update(status='unavailable', reason_code='companion_status_unavailable')
        return result

    # 身份校验：缓存必须属于当前角色。
    status_lanlan = str(status.get('lanlan') or '')
    if expected_lanlan and status_lanlan and status_lanlan != expected_lanlan:
        result.update(status='unavailable', reason_code='lanlan_mismatch')
        return result
    # 不把"最后一次已知情绪"当成当前情绪；有来源时间戳才用它。
    label, metadata = _emotion_status(status)
    declared = metadata.get('schema_version') if metadata else None
    if declared is not None and declared != _PUBLIC_EMOTION_SCHEMA:
        result.update(status='unknown', reason_code='unsupported_emotion_schema')
        return result
    affect = affect_dimensions(companion.get('affect'), expected_lanlan=expected_lanlan or status_lanlan,
                               max_age_seconds=max_age_seconds, now=now)
    if affect.get('status') == 'ok':
        result['affect_dimensions'] = affect
    observed = _parse_time(metadata.get('updated_at') or status.get('emotion_updated_at'))
    local_receipt = _parse_time(companion.get('updated_at'))
    ts = observed or local_receipt
    instant = float(time.time() if now is None else now)
    age = max(0, instant - ts) if ts else None
    if age is None:
        result.update(status='stale', reason_code='missing_timestamp')
        return result
    result['age_seconds'] = int(age)
    result['timestamp_basis'] = 'companion_reported_at' if observed else 'local_receipt_only'
    if ts > instant + 60 or age > max(60, min(3600, int(max_age_seconds))):
        result.update(status='stale', reason_code='emotion_status_expired')
        return result
    if label not in _LABELS:
        missing = 'emotion' not in status and 'mood' not in status
        upstream_reason = metadata.get('reason')
        if upstream_reason == 'affect_between_label_thresholds' and label == 'unknown':
            result.update(status='unknown', reason_code='valid_signal_unclassified',
                          source_signal_reason='affect_between_label_thresholds')
        else:
            result.update(status='unknown', reason_code=(
                'missing_emotion_field' if missing else 'unrecognized_emotion_label'))
        return result

    canonical, cn = _LABELS[label]
    result.update(status='ok', reason_code='source_reported', label=canonical,
                  label_zh=cn, intensity=_bounded_float(metadata.get('intensity')),
                  confidence=_bounded_float(metadata.get('confidence')),
                  thought_hints=[], reasoning_checks=[
                      '该标签只是来源插件的算法参考，不代表主模型必须据此形成态度、目标或行动。'])

    # 与已有目标/信念衔接，但不替它们编内容。
    if isinstance(cognition, dict):
        goals = cognition.get('goals') or []
        beliefs = cognition.get('beliefs') or []
        if any(isinstance(x, dict) and x.get('status') == 'active' for x in goals):
            result['reasoning_checks'].append('判断当前心境带来的想法是否符合自己已记录的长期目标。')
        if any(isinstance(x, dict) and x.get('stance') == 'challenged' for x in beliefs):
            result['reasoning_checks'].append('已有受到质疑的信念；必要时先寻找反证，不因情绪升高置信度。')
    return result
