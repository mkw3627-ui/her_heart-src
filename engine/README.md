# 她的心 · 选择引擎（engine/choice.py）

纯函数式选择引擎：不联网、不读宿主、不 `print`、不写文件。同一 `(state, perceptions, now)`
必得同一输出。插件骨架（`plugin.toml`、`__init__.py` 等）由并行任务负责，本目录自包含。

```python
from engine.choice import choice_tick

result = choice_tick(state, perceptions, now=1234.0)
# result == {"actions": [...], "state": {...}}
```

## 1. 接口

### `choice_tick(state, perceptions, now=None) -> dict`

- `state`：上一次返回的持久化 state（旧值 / 脏值 / `None` / 缺字段都会被规范化，不抛异常）。
  返回的 `state` 是**全量替换值**，调用方原样存回、下次原样传入即可。
- `perceptions` 固定 schema：

```json
{
  "user_active": true,
  "user_busy": false,
  "quiet_hours": false,
  "mood": {"valence": 0.6, "arousal": 0.7},
  "events": [{"type": "praise", "text": "这段唱得好", "ts": 1000.0}],
  "memory": {
    "priors": {"music.practice": 0.18},
    "facts": [{"text": "她练了三遍才压住气", "score": 0.83, "tier": "fact", "entity": "neko"}]
  }
}
```

  `mood` 可为 `null`；`events` 可为空数组；`memory` 可整块缺省
  （缺省等价于 `{"priors": {}, "facts": []}`，行为与旧版完全一致）。
- `now`：时间戳（秒）。`None` 时取 `time.time()`；生产环境建议显式传入，测试必须传固定值。
- 返回：

```json
{
  "actions": [
    {"type": "do", "action": "music.practice", "message": null,
     "reason": "事件 praise 触发（这段唱得好）；日常动作直接做（不打扰原则）；score=0.600"}
  ],
  "state": { "...": "见第 2 节，全量状态" }
}
```

  `type` 三种语义：
  - `do`：直接执行（宿主按 `action` 标签落地，`message` 为 `None`）；
  - `ask`：**必须先问主人**（`message` 为问句），宿主执行前要向用户确认；
  - `log`：只在心里记账，不外显（`message` 为内心独白文本）。

  每个 tick 最多返回 `MAX_ACTIONS_PER_TICK = 3` 条 `actions`，其余留在 `state.intents` 等下个 tick。

## 2. 持久化 state schema

```json
{
  "version": 1,
  "tier": "mid",
  "whitelist": ["music"],
  "rejects": {"music.practice": 1},
  "ledger": {"music.practice": {"success": 2, "fail": 1}},
  "cooldowns": {"music.practice": 1300.0},
  "pending_asks": {"music.play": {"asked_at": 1000.0, "count": 1, "next_at": 2800.0}},
  "last_speech_at": 1000.0,
  "intents": [
    {"id": "music.practice#a1b2c3d4e5f6", "action": "music.practice",
     "source": "event:praise", "strength": 0.6, "score": 0.6,
     "reason": "事件 praise 触发", "status": "deferred",
     "created_at": 1000.0, "updated_at": 1000.0, "defer_count": 1}
  ],
  "last_tick": 1000.0,
  "tick": 7
}
```

| 字段 | 含义 |
|---|---|
| `tier` | 自主度档位：`low` / `mid` / `high`，非法值回落 `mid` |
| `whitelist` | 免询问的动作类型；支持精确标签（`music.practice`）、家族（`music` 覆盖 `music.*`）、`*` |
| `rejects` | 被拒动作 → 连续被拒次数。宿主**接受后必须删除该键**（或发 `accept` 事件） |
| `ledger` | 成长账本先验：每个动作的历史 `success` / `fail` 次数 |
| `cooldowns` | 动作 → 冷却截止时间戳；到点自动清除 |
| `pending_asks` | 问过还没回应的动作 → `{asked_at, count, next_at}`；`next_at` 前不再重复问 |
| `last_speech_at` | 上次开口（`speak.*`）时间；15 分钟内不重复开口 |
| `intents` | 意图队列（上限 24 条），未执行的 `desire` / `deferred` / `cooling` 都在这里 |
| `last_tick` / `tick` | 上次心跳时间 / 心跳计数 |

**mood 只从 `perceptions` 读，永不写入 state。** 心境是瞬时感知，不是她的记忆。

## 3. 四环节与优先级

1. **候选意图生成**：`events` 按表映射成候选（`praise → music.practice` 等），
   另有两类反思候选：心境偏低 → `memory.organize`、心境明亮 → `music.practice`、
   账本里失败过的动作 → 想再试。候选合并按 action 去重取最强。
2. **BDI 欲望→意图过滤**：`score = 基础强度 + 心境调制 + 账本先验 + 被拒惩罚`；
   `speak.*` 要求 `user_active`（信念条件），不成立只留作 `desire`。
   过 `COMMIT_THRESHOLD = 0.30`（被拒过的动作降为 `0.15`）才成为承诺。
3. **时机判定**：`user_busy` 或 `quiet_hours` 为真 → 承诺降级为 `deferred` 落库；
   时机恢复 → 下一 tick 自动 `deferred → committed` 并执行。同类动作有冷却。
4. **自主度执行门**，优先级严格按此顺序：

| 优先级 | 条件 | 结果 |
|---|---|---|
| 1 | 红线类（`cost` / `delete` / `send` / `external` 等语义） | **`ask`（任何档位，白名单也不豁免，永不 `do`）** |
| 2 | `tier == "low"` | `log`（非红线动作全部只记账） |
| 3 | 命中 `whitelist` | `do` |
| 4 | 该动作在 `rejects` 中 | `ask`（被拒降级） |
| 5 | 敏感类（`play` / `plan` / `perform` 等）且 `tier == "mid"` | `ask` |
| 6 | 其余 | `do`（不打扰原则） |

> 两个刻意的取舍，写在这里避免歧义：
> - “low 档一切只 log” 与 “红线任何档位只 ask” 在低档冲突时，**红线安全优先**：
>   低档红线动作仍出 `ask`，其余动作出 `log`。
> - “日常动作绝不产生 ask” 的唯一例外是**被拒过的同类动作降级为先问**
>   （学习用户边界）；用户可用白名单重新豁免。

## 4. 反馈闭环（不改接口，走 events 通道）

宿主把用户/执行结果反馈当成特殊事件塞进 `perceptions.events`，引擎在打分前先落库：

| 事件 | `text` 示例 | 效果 |
|---|---|---|
| `reject` | `"music.practice"` | `state.rejects[action] += 1` |
| `accept` | `"music.practice"` | 删除 `state.rejects[action]`（恢复正常） |
| `outcome` / `result` | `"music.practice:ok"` / `":fail"` | `state.ledger[action].success/fail += 1` |

另有两种注入候选的方式：事件 `{"type": "intent", "text": "<action 标签>"}`，
或事件类型本身就是点分 action 标签（如 `{"type": "music.practice"}`）。

## 5. 开源拼接映射

四个环节分别对应一个开源思路，**均为照设计自实现**（未复制任何项目代码、未引入依赖）：

| 环节 | 开源来源 | 本实现对应 |
|---|---|---|
| ① 候选意图生成 | `joonspk-research/generative_agents`（Apache-2.0）的议程 + 反思流 | `_collect_candidates`：事件议程 + 心境/账本反思 |
| ② 欲望→意图过滤 | `jason-lang/jason`（LGPL-3.0）的 BDI 过滤器 | `_score` / `_belief_ok`：信念条件 + 心境调制 + 账本先验；**只重写过滤逻辑，不引 Java 引擎** |
| ③ 时机判定 | Proactive Agent（arXiv 2410.12361）的“何时主动出手” | `_timing_ok` + `deferred → committed` 恢复 + 冷却 |
| ④ 自主度执行门 | `autonomy_tier` 三档 + 白名单 + 被拒降级（本项目设计） | `_gate`：红线 > 低档 > 白名单 > 被拒 > 档位 |

许可证注意：生成式 agent 与 BDI 两条线均只取设计思路；不复制 LGPL 代码，无传染风险。

## 6. 测试

```bash
cd .neko-plugin-installations/plugins/her_heart/engine/tests
python -m pytest . -q        # 56 passed
```

> 必须在 `engine/tests/` 目录里跑：插件根目录带 `__init__.py`（宿主插件包），
> 从 `her_heart/` 根目录启动 pytest 会尝试导入宿主骨架 `her_heart/__init__.py` 而报
> `ModuleNotFoundError: No module named 'plugin'`。这是宿主包问题，与引擎无关。

覆盖：a 日常动作不问、b 红线全档位必问、c 低档全 log、d busy/quiet 延迟与恢复、
e 被拒降级与恢复、f 心境改变排序，另加确定性、冷却、白名单、反馈闭环、入参不变
五项守卫；以及「同一问句挂起 + 指数退避」「开口 15 分钟间隔」「红线 redline 标记」
三项防刷屏守卫。全部固定 `now`，不依赖真实时间。`test_memory.py` / `test_outlet.py`
另覆盖记忆只读白名单、先验换算、心境换算（含低置信度留空）、私密人格出口
（无可见气泡 / 无模板台词 / 无执行器的动作不发声）、音乐原生执行器（离线，不碰真记忆库）；
`test_innerlog.py` 覆盖内心日志的每路径写入、字段完整、异常不抛出、退避状态变化、
被拦下原因（7 项）。

## 7. 向量记忆对接（engine/memory.py）

### 数据源与检索方式

对接的是宿主**现有记忆库**，不复制、不重建、不加索引。全部走宿主自己的 HTTP 接口：

| 接口 | 端口 | 用途 |
|---|---|---|
| `POST /query_memory/<角色>` | `config.MEMORY_SERVER_PORT`（默认 48912） | **原生检索**：返回带 `score` 的 facts / reflections |
| `GET /last_conversation_gap/<角色>` | 同上 | 距上次对话秒数 → 主人在不在 |
| `GET /api/characters/current_catgirl` | `config.MAIN_SERVER_PORT`（默认 48911） | 当前角色 = 记忆库 persona |
| `GET /api/memory/recent_file?filename=recent_<角色>.json` | 同上 | 最近消息（提取人类发言当查询词） |
| `GET /api/proactive/mode` | 同上 | 宿主 `focus` 模式 → `user_busy` |
| `GET /api/storage/location/status` | 同上 | 数据根目录（诊断用） |
| `POST /api/emotion/analysis` | 同上 | **原生心境**：文本 → emotion/confidence（宿主自带，语义只读、不落库） |

端口不写死：先读宿主 `config` 常量，读不到就按邻近端口用**特征路径**探测
（记忆服 `/last_conversation_gap/<probe>`、主服 `/api/characters/current_catgirl`），
重启换端口可自愈。

检索由宿主完成（宿主自带 embedding 模型 `data/embedding_models/local-text-retrieval-v1`），
本插件**不自建向量索引、不计算 embedding**，只消费原生排序结果。接口不可用时
如实返回 `ok: False`，不伪造记忆。

### 记忆如何进入选择

`derive_priors()` 是唯一换算点：按排名加权（`1/(1+rank)`）把命中文本里的
关键词映射成动作先验（封顶 0.20），例如「唱 / 副歌 / 音轨」→ `music.practice`、
「累 / 难过 / 心情」→ `mood.reflect`、「计划 / 明天」→ `goal.plan`。

- 阶段①：先验 ≥ 0.04 的动作直接生成候选（`source="memory:recall"`）；
- 阶段②：`score` 追加 `clamp(0.5 * prior, 0, 0.10)`，只加分不扣分，
  不会压掉实时事件与账本先验。

### 只读保证（三重）

1. **路径白名单**：`MemoryClient` / `HostReadOnlyClient` 只允许上表路径；写接口
   （`scoped_facts` / `scoped_forget` / `process` / `reflect` …）在发网络前就抛
   `ValueError`，单元测试逐条覆盖。
2. **不碰记忆库文件**：插件不打开记忆库任何文件，不写、不删、不建索引；
   检索游标只写在 `her_heart/data/perception_cursor.json`。
3. **实测证明**：动手前把记忆库全部文件（路径/大小/sha256/mtime）记到
   `her_heart/data/memory_inventory_before_task4_20261108.json`，完工后复查到
   `memory_inventory_after_task4_20261108.json` 并逐字节比对：95 → 95 个文件，
   0 增 0 删；变化项均为主人自己聊天/宿主游标维护（见完工报告）。

### 已知缺口与限制（如实标注）

- **心境要一句话才测得准**：`/api/emotion/analysis` 是宿主原生接口，但它是 POST 且
  要 CSRF，所以 `MoodClient` 是唯一被允许 POST 的非检索客户端（白名单里只有这一条，
  单测覆盖「其它 POST 一律 ValueError」）。令牌从插件服 `/security/csrf-token` 取，
  并带 `Origin` / `Referer`。周期 tick 用最近一句人类发言去测：拿到标签就按
  `emotion_to_mood()` 换成 `valence/arousal`（置信度 < 0.5 视为读不准 → `None`），
  接口不可用同样 `None`——**不猜、不伪造**。实测 `happy 0.93 / sad 0.97 / angry 0.97`
  都能正常返回。
- 记忆检索返回的是宿主侧 `score`，不是重新计算的余弦相似度；本插件不重排。

## 8. 表达出口（engine/outlet.py）

宿主原生接口是 `push_message(source, visibility, ai_behavior, parts, priority, target_lanlan)`
（v2 契约，见宿主自带插件 `browser_history_insights/quiet_autonomy_bridge.py`）。
**不合成音频、不自建 TTS、不借任何其他插件代打、不写模板台词。**

关键教训（用户投诉「不是主人物说的话」）：`visibility=["chat"]` 的插件推送会渲染成
一条**独立于人物**的插件气泡（宿主日志 `[MESSAGE FORWARD] Plugin: her_heart`），
读起来就是「另一个人在说话」。所以现在**所有发言都用私密参考**：

| 引擎动作 | 表达方式 | 发送内容 |
|---|---|---|
| `ask` | `visibility=[]` + `ai_behavior="respond"` | 「她想问一句……用你自己的语气问」内部参考 |
| `do` + `speak.greet` | 同上 | 「她想打个招呼……用你自己的话」内部参考 |
| `do` + `music.play` | 宿主原生 `message_type="music_play_url"` | 搜歌结果交给宿主播放器 |
| `do` + `music.practice` / `memory.*` / `mood.*` / `goal.*` | **不发送**（无原生执行器） | 无 |
| `log` | 不发送，只写 decision_log | 无 |
| 红线动作 | 只会是 `ask`，参考文本强调「只能问，绝不能自己动手」 | 只问，永不执行 |

- 宿主收到私密 `respond` 推送后，交给**主人物模型**用自己的话生成台词（实测日志：
  `[EventBus] agent_notification suppressed by visibility=[]` →
  `[示例角色] trigger_agent_callbacks` → `[示例角色] send_lanlan_response`）。
  插件不再产生任何可见句子，所以「另一个说话的人」从源头消失。
- 每 tick 至多 1 条出声（多余的本 tick 直接丢弃，不排队、不复读）。
- 回执只能证明「宿主已接收」，不能证明模型确实开口 —— 这一点如实承认。

## 9. 内心日志（engine/innerlog.py）

**明面只有一句台词，私底下的全部动静都落在这里。** 用户可随时打开
`her_heart/data/inner_log.jsonl` 检查她这一轮观察到了什么、心里想了什么、
为什么开口 / 为什么沉默、私密参考原文是什么。

### 9.1 一行一条，字段固定

```json
{"ts": 1794140794.6, "at": "2026-11-08T20:26:34", "cycle": 95, "trigger": "periodic",
 "persona": "示例角色", "note": "开口/执行 1 条（music.play）；沉默 2 条（music.practice、speak.greet）",
 "observation": {"user_active": true, "user_busy": false, "quiet_hours": false,
                 "gap_seconds": 183.3, "last_human_text": "我想听歌",
                 "events": [{"type": "music_request", "text": "我想听歌"}],
                 "event_types": ["music_request"], "memory_query": "我想听歌",
                 "memory_hits": 6, "errors": []},
 "mood": {"ok": true, "source": "native://api/emotion/analysis", "emotion": "happy",
          "confidence": 0.93, "mood": {"valence": 0.72, "arousal": 0.62}},
 "memory": {"ok": true, "query": "我想听歌", "hits": 6,
            "priors": {"music.play": 0.09}, "top": ["…"]},
 "thoughts": [{"action": "music.play", "source": "event:music_request", "status": "executed",
               "score": 0.858, "reason": "事件 music_request 触发"}],
 "decision": {"actions": ["…"], "silent": [{"action": "music.practice", "reason": "宿主没有「练歌」执行器…"}],
              "blocked": [{"action": "music.play", "reason": "问过还没回应，挂起中，1800 秒后才允许再问"}]},
 "outlet": {"voices": [{"action": "music.play", "kind": "ask_voice", "ok": true,
                        "intent_text": "【插件内部参考：不是主人说的话…】", "receipt": {"submitted": true}}],
            "silent": [], "private_note": "【插件内部参考…】", "delivered_count": 1},
 "pending_asks": {"added": [{"action": "music.play", "count": 1, "next_at": 2800.0}],
                  "extended": [], "cleared": [], "active_count": 1, "last_speech_at": 1000.0},
 "error": "", "links": {"decision_log": "decision_log.jsonl", "cycle": 95}}
```

| 字段 | 含义 |
|---|---|
| `note` | 一句话中文摘要，扫日志先看它 |
| `observation` | 主人在不在 / 忙不忙 / 安静时段 / 事件 / 最近发言 / 检索词与命中 / 感知错误 |
| `mood` | 原生心境原文（emotion、confidence、换算后的 valence/arousal、来源） |
| `memory` | 原生检索的命中数、先验、Top 片段（只读结果，不是写记忆） |
| `thoughts` | 候选念头（`state.intents`）与本 tick 动作，含来源 / 状态 / 分数 / 理由 |
| `decision` | 本 tick 执行了哪些动作、每条没出口的动作为什么沉默（`silent`），以及已承诺却被挂起 / 间隔 / 上限拦下的真实原因（`blocked`） |
| `outlet` | 投递回执 + **发给主人物 LLM 的内部参考全文**（`private_note`） |
| `pending_asks` | 本轮挂起 / 退避 / 解除的问句状态变化 |
| `growth` | 本轮抉择写进成长账本的经验 / 决策 / 自动倾向摘要（无动作时为 `{}`） |
| `heart` | 本拍心流层摘要：`dominant` / `blend` / `behavior` / `shape` / `traits` / `tier` / `arc` / `inner`；心层缺席或旧调用方时为 `{}`（见 §16） |
| `error` | 引擎异常、感知失败都在这里；成功为 `""` |
| `trigger` | `periodic`（周期心跳）/ `entry`（手动 choose）/ `backfill`（旧日志回填） |

### 9.2 使用约定（以后所有新功能都必须遵守）

```python
from engine.innerlog import log_inner, make_record

record = make_record(now=time.time(), cycle=cycle, trigger="periodic", persona=name,
                     perceptions=perceptions, mood=mood, memory=memory,
                     state=state, actions=actions, delivered=delivered,
                     outlet_detail=outlet_detail, state_before=before,
                     error="", decision_log="decision_log.jsonl")
log_inner(inner_log_path, record)   # 永不抛异常；写失败只返回 False
```

- **任何新增的内心活动（观察、念头、试探、失败、异常）都必须调 `log_inner` 记一条**，
  并在 `README` 对应章节补上字段说明；
- 只 append，不修改旧行、不删除文件；日志写失败不得影响决策主流程；
- 文件在插件 `data/` 下，绝不写记忆库。

### 9.3 与 decision_log 的关系

`decision_log.jsonl` 保留（旧工具链还用），记录机器可读的 actions / delivered；
`inner_log.jsonl` 是**给人看的全量视角**，两者用 `links.cycle` / `links.decision_log`
互相关联。`data/backfill_inner_log.py` 可把历史 decision_log 只读回填成 inner 条目
（按 `cycle+at` 去重，重复运行安全）。

## 10. 原生执行器（engine/music.py）

`music.play` 是唯一真正「能做事」的动作，走宿主自己的播放链路：

```
GET  /api/music/search?query=...   # HostReadOnlyClient.search_music（只读 GET）
push_message(message_type="music_play_url",
             metadata={"url","name","artist","event_id"}, priority=9)
```

前端 `app-websocket.js` 的 `handleMusicPlayUrlResponse` 会消费该消息。插件不下载、
不合成、不自己播；宿主播放器是否出声由宿主决定。没有查询词 / 搜不到 / 宿主拒收
都返回 `ok: False` 并写进 decision_log，不假装执行成功。

## 11. 重复刷屏抑制与记忆污染路径

**复读的三层原因与修法**：

1. 每 60s 一次 tick，宿主事件窗口会跨 tick 重复投递同一批事件 → 同一问句每轮都出。
   现在 `ask` 发出后写入 `state.pending_asks`：30 分钟起、每次翻倍、最长 6 小时；
   收到 `accept` / `reject` / `outcome` 立即解除。**同一意图问过一次就不再问**。
2. `speak.*` 同类开口有 15 分钟最小间隔（`last_speech_at`）。
3. 出口层每 tick 最多 1 句；没有执行器的动作直接沉默。

**记忆污染的真实路径**（已核实）：插件模板问句（旧版 `visibility=["chat"]`）被宿主当成
正常交流，主人物对它的回复以 `origin="agent"` 写入记忆库（`recent.json` / `facts.json` /
`time_indexed.db` / `outbox.ndjson`，样本：「听到了，一直问一直问的。放吧……」）。
修掉模板推送后这条污染源即断。

**已知缺口（宿主接口限制，如实标注）**：记忆服务的 `/process/<角色>` 只接收整段
`input_history` 字符串 + 幂等键，**没有逐条消息的排除标记**，插件也无法给某条回复打
「不要入库」的 metadata。因此插件侧能做到的是「不产生模板话、不制造需要回复的推送」；
一旦主人物用自己的话回应了主动动作，这条**她自己的话**仍会按宿主正常逻辑入库。
若要彻底排除，需要宿主在记忆入库协议上增加插件来源/`ai_behavior` 过滤字段——目前没有。

## 12. 情感建模（engine/mood_engine.py、soul_state.py、emotion_cognition.py、salience.py）

从「为她所想」复制并适配，全部是**纯函数**：不读文件、不联网、不写台词；
同一组入参 + 同一 `now` 必得同一结果。

| 模块 | 作用 | 关键接口 |
|---|---|---|
| `soul_state.py` | valence/arousal（或公开标签）→ 四倾向 `talkative / curious / patience / daring`，另有 `reminder_multiplier / silent_mood / plain` | `tendencies(*, valence, arousal, label, action, baseline)`、`mood_choice_for_interval(base, tend)` |
| `mood_engine.py` | 多来源合成心境：原生情绪 + 时段 + 主人在做什么 + 被冷落 / 回来 + 天气 + 她的喜好；每一来源都写进 `sources` | `compute(*, affect, situation, now, since_user_chat_seconds, owner_returned, weather, tastes, activity_hint)` |
| `emotion_cognition.py` | 宿主公开情绪标签 → 只读认知透镜（标签 / 强度 / 置信度 / 年龄）；未知、过期一律 `unknown` / `stale`，不猜 | `emotional_lens(companion, now=..., expected_lanlan=...)`、`affect_dimensions(raw)` |
| `salience.py` | 注意力路由：按事件类别、证据强度、节奏、话题命中、新鲜度、跨模态同时出现打分 | `score(observation, attention=..., peers=..., now=...)`、`ranked(items, limit=..., now=...)` |

### 12.1 perceptions["mood"] 的兼容扩展

`choice_tick(state, perceptions, now)` 的**签名和 perceptions schema 不变**；只是 `mood`
可以多带字段（旧调用方只传 `{"valence","arousal"}` 时行为完全不变）：

```json
{
  "valence": 0.71,              // 仍是 her_heart 旧约定 0..1（中性 0.5）
  "valence_signed": 0.42,       // -1..1，仅供读数
  "arousal": 0.62,
  "mood": "happy", "mood_zh": "开心", "strength": 0.6,
  "attitude_to_owner": "你回来了，她挺高兴",
  "tone_hint": "轻快、自然",
  "tendencies": {"talkative": 0.74, "curious": 0.63, "patience": 0.66, "daring": 0.58},
  "reminder_multiplier": 1.12, "silent_mood": false,
  "sources": [{"source": "原生情绪", "text": "情绪维度 愉悦+0.42 / 活跃0.62"},
              {"source": "你回来了", "text": "离开电脑一阵后又回来了"}],
  "lens": {"status": "ok", "label": "joy", "label_zh": "愉快", "confidence": 0.8},
  "advisory_only": true, "does_not_write_her_words": true
}
```

- 插件侧（`__init__._enrich_mood`）把原生 0..1 的 valence 换算成 -1..1 交给 `mood_engine`
  合成，**输出再换回 0..1**，所以 `engine/choice.py` 的旧阈值/打分不需要改；
- `sources` 就是「这个心境从哪来的」的可核对出处；没有真实来源（天气、情绪）时**绝不编**；
- 只有原生情绪可用时才合成；读不到就保持 `mood=None`，不猜。

### 12.2 四倾向怎样影响选择（engine/choice.py）

`_normalize_perceptions` 只从 `mood.tendencies` 读四个 0..1 的值（缺失 / 脏值一律忽略），
`_score` 新增可选参数 `tendencies`，按 `TENDENCY_AFFINITY` 做**细微调制**：

```
tendency_boost = weight * (value - 0.5) * 2      # 权重 0.05~0.08，最多 ±0.08
```

中性 0.5 时恒为 0，因此旧 perceptions 的分数、排序、state 与改动前完全一致；
倾向只调频率，不决定说什么，也不能盖过实时事件（事件基础分远大于 0.08）。

## 13. 成长账本（her_heart/growth.py）

**修好「她的抉择 → 她的成长经验」这条断掉的链路。**
`growth_ledger.py` 搬自「为她所想」，IO 层放在 `her_heart/growth.py`（不在纯函数 `engine/` 里）。

- 状态文件：`her_heart/data/experience_growth_v1.json`（**与 `state.json` /
  `decision_log.jsonl` / `inner_log.jsonl` 完全分离，绝不覆盖或删除它们**）；
- schema 沿用 `wtsx.experience_growth.v1`，原子写入（临时文件 + `os.replace`），
  append-only 经验、软撤回、证据门槛（数量 / 不同天数 / 可靠度 / 反证）、成长限速；
- `record_choice_tick(ledger, cycle=..., trigger=..., actions=..., delivered=..., now=...)`：
  - 每个 `do/ask/log` 动作写一条经验（同一天同一动作按指纹去重，跨天累计）；
  - 一条决策引用本轮全部经验，结果如实汇总 `succeeded / failed / deferred / abandoned`；
    `abandoned` 专指「生成了 ask、但本 tick 的开口配额没让它出声」——这类问句的
    `pending_asks` 记账会被回滚（否则白占 30min–6h 退避窗口），和「宿主没有执行器」的
    `deferred` 分开记账；
  - 同一动作 **≥3 次、跨 ≥2 天** 时自动提出一个 `growable` 倾向（状态仍由证据门槛算）；
  - **永不抛异常**：单条失败只进 `errors`，绝不影响决策主流程；
- 每轮结果同时写进 `decision_log.jsonl`（`growth` 字段）与 `inner_log.jsonl`（`growth` 字段），
  用户可以在内心日志里直接看到「她这轮决定了什么 → 记成了哪条经验」；
- 只写本地账本，**不写记忆库、不联网**。

## 14. 测试

```bash
cd her_heart/engine/tests
python -m pytest . -q
```

覆盖：`test_choice.py`（选择引擎原 56 项基线）、`test_innerlog.py`、`test_memory.py`、
`test_outlet.py`、`test_emotion_modules.py`（四倾向 / 心境出处 / 认知透镜 / 注意力路由 /
引擎纯净性）、`test_choice_tendency.py`（倾向接入与向后兼容）、`test_growth.py`
（账本 / 门槛 / 去重 / 决策 / 抉择→经验链路）、`test_growth_innerlog.py`（日志衔接）、
`test_choice_runtime.py`（tick 串行门 / 脏输入消毒 / ask 记账回滚 / 反馈事件）。

## 15. 反馈闭环：谁在往引擎里送 accept / reject / outcome

`engine/choice.py` 早就有 `_apply_feedback`（处理 `FEEDBACK_EVENTS = ("reject","accept","outcome","result")`），
但一直**没有生产者**，等于死代码。现在两条真实通道接上了，都在宿主侧
（`her_heart/choice_runtime.py`，不在 `engine/` 里，避免把 IO 带进纯函数层）：

### 15.1 已接线：主人的明确回答 → accept / reject

- 来源：宿主原生 `recent_<角色>.json` 里**新增**的人类发言（`_new_human_texts` 用 fingerprint 游标）；
- 条件：当时确实有挂起的 `pending_asks`，且短句（≤24 字）里出现明确表态词；
- 判定顺序：**拒绝优先**（"不好"不会被误判成"好"）；只回答最近一次被问的那个动作；
- 产出：`{"type": "accept"|"reject", "text": <action>, "ts": now}` 直接进本 tick 的 `events`；
- 局限：这是**语义猜测**，不是宿主给的标准回执；所以只在"有挂起问句 + 短句明确表态"
  时触发，普通聊天不会被当成回答。

### 15.2 已接线：原生执行回执 → outcome（仅 `music.play`）

- 来源：`engine/outlet.py` 的 `deliver()` 回执（`{"kind","action","ok","receipt"}`）；
- 只认 `kind == "music_play"`：这是唯一有真执行器的动作；
- 产出：`{"type": "outcome", "text": "music.play:ok|fail"}`，**下一轮**才回灌引擎
  （存 `data/perception_cursor.json` 的 `pending_outcomes`，最多 8 条），避免同轮自我反馈；
- 口径：回执只证明「宿主已接收播放消息 / 已找到并推送音轨」，**不**证明她真的开口说了话。

### 15.3 未接线：宿主「她说了什么」的台词回执

宿主的 `push_message` 只返回"已提交"，不返回"主人物模型最终说了什么"。因此：

- 问句类（`ask_voice`）与一般说话类（`do_voice`）回执**不生成** outcome，也不伪造成功；
- 如果以后宿主提供真正的台词/播放完成回执，需要在 `choice_runtime.outcome_events` 里
  按新的 `kind` 增加映射——**该通道需外部注入、当前未接线**；
- `_classify_text` 侧已预留：任何 `type` 为 `accept/reject/outcome/result` 的事件都会
  被 `choice.py` 当成反馈消费（`_collect_candidates` 会跳过它们，不会当成新话题）。

## 16. 心流层（engine/heart/）

心流层是「她的心」里独立于旧选择引擎的一层：**纯函数**、每拍现算，输入是持久
状态 `state["heart"]` + 本拍 `signals`，输出是一个「心帧」`heart_frame` 与一份
新的 `heart` 状态。旧引擎照常跑，心层只通过 `choice.py` 的 `heart_mod` 接线读帧，
不改旧动作的语义。

### 16.1 入口与文件

| 文件 | 职责 |
|---|---|
| `heart/schema.py` | 常量、脏值规范化、带种子随机源、空心帧（只定形状，不产生行为） |
| `heart/signals.py` | `build_signals(percepts, raw_percepts, state, now, markers=, situation_card=)`：把感知压成心层能读的东西 |
| `heart/step.py` | `heart_step(heart, signals, now)`：按 `[S0]`–`[S11]` 插槽走完一拍 |
| `heart/episodes.py` | 情绪片段的生成、衰减、阶段转移、心思结果回灌（H04/H05/H15） |
| `heart/repertoire.py` | 行为谱：speak / quiet / silence 家族与效果学习（H07/H08） |
| `heart/shape.py` | 话语形态：mono / short / outpour / quote / evidence / burst / retract / afterthought（H09/H10/H15） |
| `heart/arc.py` | 冲突弧线：tension / momentum / pride / need，阶段名与「不理你」三条件（H11/H12） |
| `heart/companion.py` | 陪伴联动：陪伴动作 → 约束与建议（H13） |
| `heart/thoughts.py` | 心思流请求：recall / replay / imagine / self.check（H14） |
| `heart/care.py` | 为他着想：需求推断、关心计划、憋着与破防（H16/H17） |
| `heart/traits.py` | 性格参数与强度档（H03） |

### 16.2 持久状态（`her_heart.heart.v1`）

`normalize_heart()` 负责洗字段，默认值见 PLAN 2.2。顶层字段：

- `episodes`：情绪片段（最多 6 段，按强度降序）；每段含 `id/emotion/cause/target/kind/
  evidence/intensity/peak/phase/born_at/last_fed_at/phase_since/half_life_s/residue/synthetic`。
- `arc`：冲突弧线 `tension/momentum/pride/need/last_reply_kind/updated_at/opened_at`。
- `beats`：多拍形态排队（最多 4 拍，H10）。
- `thought_requests`：心思流请求（最多 4 条，H14）。
- `behavior_ledger`：行为效果账本（`{行为: {ok, bad, last_at}}`，H08）。
- `last_behavior`：上一次被抽中的行为，供下一拍判效果（H08）。
- `care_held`：冷战里憋着没说出口的关心（最多 8 条，H17）。
- `care_break_at`：本段冷战已经破过一次防的结构标记（值 = `arc.opened_at`，H17）。
- `last_step_at`：上一次心层步进的时刻。
- `schema` / `v`：形状与版本戳。

### 16.3 心帧（`her_heart.heart_frame.v1`，每拍现算，不入 state）

`empty_frame()` 列全键：`schema/dominant/blend/traits/tier/behavior/shape/
suppress_initiative/companion_hint/evidence/residue_requests/specs/
thought_requests/inner`。宿主与出口只读这张帧；`inner` 是给人看的中文说明。

### 16.4 插槽

`[S0]` 探针清理 → `[S1]` 性格/强度档 → `[S2]` 弧线 → `[S3]` 片段生成 →
`[S4]` 心思回灌 → `[S5]` 片段推进 → `[S6]` 行为谱 → `[S7]` 为他着想 →
`[S8]` 形态与多拍 → `[S9]` 陪伴映射 → `[S10]` 心思请求 → `[S11]` 组装帧与合成隔离。

### 16.5 inner_log 里的 `heart` 字段

每轮 `inner_log.jsonl` 的 `heart` 块（`engine/innerlog.py::_heart_block`）只放摘要：

- `dominant` / `blend`：这一拍最强的那段情绪与全部片段；
- `behavior`：行为谱选中的那条（`id/family/describe/outward`）；
- `shape`：话语形态（`id/instruction/beats` 等）；
- `traits` / `tier`：性格参数与强度档；
- `arc`：`tension/momentum/pride/need/last_reply_kind`（从 state 取，不是帧字段）；
- `inner`：心层这一拍写下的中文说明。

心层缺席（旧调用方 / 心层异常）时整个 `heart` 为 `{}`，日志其余字段形状不变。

### 16.6 测试与剧本

```bash
cd her_heart/engine/tests
python -m pytest . -q                     # 全量单测
python scenarios/heart_scenarios.py all --assert   # 离线剧本全层断言
python scenarios/dead_links.py -v         # H18 断层扫描：字段写入/读取点
```

`heart_scenarios.py` 的 `LAYER_CHECKS` 是逐剧本断言，`GLOBAL_CHECKS` 是整轮只跑
一次的断言；`LAYER_COVERAGE` 登记 H01–H17 每层在哪里被检查（空元组 = 由单测覆盖）。
