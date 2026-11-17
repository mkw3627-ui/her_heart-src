# 她的心 · 对外接口（3 个 plugin_entry）

主程序 / 其它插件通过宿主入参调用，均**只读或只写自己的 data/**，不改记忆库。

## 1. her_heart_mood —— 她此刻的心境（只读）

入参：`{}`。不跑 tick 也能调（没有快照就返回空 dict，不报错）。

```json
{"ok": true, "tick": 12,
 "mood": {"mood": "worried", "mood_zh": "担心", "strength": 0.8,
          "valence": 0.42, "arousal": 0.6, "tone_hint": "轻声、带点担心",
          "attitude_to_owner": "担心你：这么晚了还没睡",
          "sources": [{"source": "owner_chat", "text": "..."}],
          "mixed_phrase": "", "tendencies": {"talkative": 0.4}},
 "ts": 1762700000.0, "mood_source": "merged", "advisory_only": true}
```

## 3. her_heart_action_outcome —— 回传执行结果

入参：`{"action": "music.practice", "ok": true, "detail": "宿主已执行"}`（`action`、`ok` 必填）。
挂到最近一条同名且**无回执**的决策记录上（近 80 行内）；找不到就追加独立回执条目；同时写一条 `validity=tool_result` 的成长经验。

```json
{"ok": true, "recorded": {"action": "music.practice", "executed": true,
 "detail": "宿主已执行", "attached_cycle": 12, "standalone": false,
 "growth": {"id": "exp_...", "outcome": "succeeded"}}}
```

## HTTP 调用方式

```
POST /runs   {"plugin_id": "her_heart", "entry_id": "her_heart_mood", "args": {}}
             → {"run_id": "..."}
GET  /runs/{run_id}/export   → 上面的返回 JSON（Ok 的 payload）
```
