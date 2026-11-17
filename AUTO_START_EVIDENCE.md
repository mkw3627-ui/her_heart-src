# 重启后不自动启动：证据与结论（2026-11-09）

## 结论

**插件侧无法修复。** `plugin.toml` 已经写的是 `auto_start = true`，但宿主有一份
更权威的**运行时覆盖表**，重启时由它决定 autostart 名单；这份表里 `her_heart`
是 `auto_start: false`。

所以修复动作必须发生在宿主侧（由 Commander 做，我在本次任务里被要求不碰宿主端口）：

```http
PUT http://127.0.0.1:48916/plugin/her_heart/auto-start
X-CSRF-Token: <GET /security/csrf-token>
{"auto_start": true}
```

或者在宿主关闭时，把
`D:\ruanjian\N.E.K.O\config\plugin_runtime_overrides.json` 里
`"her_heart": {"enabled": true, "auto_start": false}` 改成 `true`。

## 证据

1. **权威覆盖表**：`D:\ruanjian\N.E.K.O\config\plugin_runtime_overrides.json`
   （1749 B，LastWriteTime = CreationTime = 2026-11-09 13:52:22）末项：

   ```json
   "her_heart": { "enabled": true, "auto_start": false }
   ```

2. **插件自己的配置是对的**（两份都是）：
   - `.neko-plugin-installations\plugins\her_heart\plugin.toml` → `enabled = true / auto_start = true`
   - `D:\ruanjian\N.E.K.O\plugins\her_heart\config\plugin.toml`（宿主安装时复制的 config 副本）→ 同样是 `true`

3. **宿主日志证明那一次启动批次没有包含她**（`logs\N.E.K.O_Plugin_20261109.log`）：

   ```
   2026-11-09 13:52:13 - ...lifecycle - INFO - autostart batch finished: started=8, failed=0, concurrency_limit=8
   2026-11-09 14:21:30 - ...monitoring.query - INFO - No metrics for plugin her_heart: running=False,
                          process_alive=False, running_plugins=['yuilock','proactive_controller','sys_monitor',
                          'web_search','coyote_control','browser_history_insights','music_synth']
   ```

   13:52:13 自动启动 8 个插件后 9 秒（13:52:22），宿主把生效状态写回覆盖表 ——
   也就是 `auto_start: false` 是那次启动**之前**就已经生效的配置，不是启动失败造成的。

4. **不是插件加载失败**：同一天 02:59:17、14:21:32、14:57:41 宿主都能正常拉起她
   （`Plugin her_heart process is alive and running`），`startup_failure = "warn"` 也不是原因。

## 插件侧已做的兜底

- `startup` 里的周期线程每次启动都会重新建（`if self._thread is None or not is_alive()`），
  只要宿主肯启动她，自动运行必然恢复；
- `her_heart_status` 的 `tick_gate` / `cycles` / `running` 可直接用于在线验收；
- `engine/README.md` §15 记录了反馈闭环哪条已接线、哪条需要外部注入。

## 邻接发现（需要 Commander 复核，我未改动）

同一个覆盖表里：

```json
"wei_ta_suo_xiang": { "enabled": true, "auto_start": false }
```

而我们停用「为她所想」时改的是 **installation** 副本的 `plugin.toml`
（`enabled = false`）。宿主另外保存了一份安装期 config 副本
`D:\ruanjian\N.E.K.O\plugins\wei_ta_suo_xiang\config\plugin.toml`，其中仍是
`enabled = true / auto_start = true`。

也就是说：**停用只在安装副本生效，宿主侧仍认为它是启用的**（当前没跑只是因为
`auto_start=false`）。重启后若被手动 start 或覆盖表被重置，它会回来。
建议 Commander 用 `PUT /plugin/wei_ta_suo_xiang/auto-start` +
`PUT /plugin/wei_ta_suo_xiang/enabled`（或宿主插件管理页）把它真正关掉，再复核 `/plugin/status`。
我没有改这两份宿主文件。
