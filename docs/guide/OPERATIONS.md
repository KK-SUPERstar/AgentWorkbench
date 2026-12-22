# AgentWorkbench 运维与维护说明

> 面向维护者/接手者。覆盖启动、数据与备份、升级迁移、健康检查、日志与安全。开发流程见 [DEVELOPER-GUIDE.md](DEVELOPER-GUIDE.md)。

## 1. 运行形态

- 单机单后端进程：`agent_workbench.api.server` 同时提供 REST、WebSocket 与可选 Web SPA 静态托管；
- Web 模式仅允许监听 loopback（`127.0.0.1` / `localhost` / `::1`）；多用户/公网暴露不在当前设计内；
- 默认端口可自定（0 表示系统分配空闲端口）；对外验收建议固定端口，例如 `8766`；
- Flutter 桌面壳（`start-gui.cmd`）只是可选外壳，会自行拉起并托管后端；当前主要交付/验证入口是 Web UI。

## 2. 标准启动与健康检查

```powershell
# 1) 如代码有更新，先重建前端（仅后端改动可跳过）
cd G:\aw-merge\web
npm test -- --run
npm run build

# 2) 启动/重启后端（先停旧进程；升级迁移前先备份，见第 4 节）
cd G:\aw-merge
G:\AgentWorkbench\.venv\Scripts\python.exe -m agent_workbench.api.server `
  --host 127.0.0.1 --port 8766 `
  --token <local-token> `
  --data-dir "$env:LOCALAPPDATA\AgentWorkbench" `
  --web-dist G:\aw-merge\web\dist
```

验证：

```powershell
# 健康（替换 token）
curl.exe -H "Authorization: Bearer <local-token>" http://127.0.0.1:8766/system/health

# SPA 首页与构建资产
curl.exe -I http://127.0.0.1:8766/tasks/demo
```

`/system/health` 应包含 `status=ready`、`db_version`、当前后端 PID、`web_dist`/版本信息；确认 PID 是新进程而非残留旧进程。

> **本机活库路径注意**：`config.data_dir()` 会自动在 `--data-dir`（或 `AGENT_WORKBENCH_DATA_DIR`）后面再拼一层 `data/`，而数据库又在 data 目录下再拼 `workbench.db`。通用规则：**传 `--data-dir X` → 库在 `X\data\workbench.db`，不是 `X\workbench.db`**；省略 `--data-dir` → 库在默认数据目录（`%LOCALAPPDATA%\AgentWorkbench`）的 `data\workbench.db`。本机用户的真实数据位于 `C:\Users\admin\AppData\Local\AgentWorkbench\data\data\workbench.db`，因此启动 8766 活服务必须带 `--data-dir "$env:LOCALAPPDATA\AgentWorkbench\data"`；省略 `--data-dir` 会指向 `...\AgentWorkbench\data\workbench.db`（另一个空库），表现为“数据全没了”。启动前先核对 `/system/health` 的 `data_dir` 是否为 `...\AgentWorkbench\data`，并确认 `sessions` 数量正常。

## 3. 端口、进程与日志

- 端口被占用时先确认旧进程 PID 与命令行，再停止并重启；不要同时跑多个进程指向同一个活库；
- 日志目录：`%LOCALAPPDATA%\AgentWorkbench\logs\`（或 `--data-dir` 对应目录下 `logs/`）；
- 注意区分启动日志与崩溃日志；排障时优先看后端进程日志与 `/system/health`，再看 `data/workbench.db` 状态（只读方式）；
- 不把运行日志、数据库、附件提交到 Git；仓库根目录的临时测试产物（`.tmp-*`、`t.db` 等）也不应提交。

## 4. 备份与恢复

### 4.1 备份（任何迁移/升级前必做）

1. **先停后端进程**，确认没有写入；
2. 复制整个数据目录或至少复制 `data/workbench.db`、`data/conversations.db`、`data/memory/`、`data/attachments/`；
3. 备份命名带日期与原因，放到 `backups/` 或数据目录之外的独立位置，例如：
   `backups\workbench_pre_m36_stopped_20261222_070228.db`
4. 记录备份时的 schema 版本、任务/会话数量，便于恢复后核对。

> SQLite 为 WAL 模式；运行中直接复制 `.db` 可能丢失未 checkpoint 的数据，所以要么停服复制，要么使用 SQLite 在线备份方式。最稳妥是停服复制。

### 4.2 恢复

1. 停当前后端；
2. 保存故障现场（不要直接覆盖唯一副本）；
3. 用备份替换 `data/workbench.db`（如有必要一并恢复 conversations/memory/attachments）；
4. 启动**与备份 schema 匹配**的代码版本，先检查 `/system/health` 与页面；
5. 如要升级到新版本，再按第 5 节在恢复后的库上做副本验证和正式迁移。

## 5. 升级与数据库迁移

当前 schema 版本：**38**（Migration 38 为 `tool_calls` 增加 `grant_id` / `grant_revoked_mid_turn` 权限 scope 审计列）。升级流程：

1. 拉取/构建新代码与前端产物，确认测试与门禁通过；
2. **停服**并备份活库（见 4.1）；
3. 在备份副本上演练迁移：用新代码指向副本启动或跑迁移验证脚本，检查 `db_version`、表结构、关键行数与约束（如 `plan_baselines` 不可变触发器、`tasks.approval_policy` 默认值）；
4. 演练通过后再让新代码指向活库启动，自动应用迁移；
5. 验证 `/system/health` 的 `db_version`、SPA 页面、关键任务/群组/规划接口；
6. 在审计文档记录：迁移前后版本、备份路径、验证命令与结果、活服务 PID/资产哈希。

**回滚**：迁移通常只向前推进；如新版本异常，停服后用升级前备份恢复，并回退到旧代码版本。不要依赖手工删列/改 `db_version` 回滚。

## 6. 发布与 Git 注意事项

- 远端：`origin` = `https://github.com/KK-SUPERstar/AgentWorkbench.git`；`new-origin` = AgentWorkbench-V2（未默认同步）；
- 本机曾配置不可用的 HTTP 代理（`127.0.0.1:9674/9676`）。如 `git push` 超时/拒绝连接，可在单次命令中绕过代理：

```powershell
$env:HTTP_PROXY=$null; $env:HTTPS_PROXY=$null; $env:ALL_PROXY=$null
git -c http.proxy= -c https.proxy= push origin main
```

- 构建产物 `web/dist/` 是否需要提交以仓库既有惯例为准；当前活服务直接引用 `G:\aw-merge\web\dist`，更新前端后必须重新构建，否则界面仍是旧资产；
- 不要在活服务正在使用的 `web/dist` 上做半成品构建；先构建并验证测试再切换/重启。

## 7. 安全清单

- [ ] 后端仅监听 `127.0.0.1`（或 `localhost`/`::1`）；
- [ ] 使用强随机本地 token，不提交到仓库、不写进文档/日志；换端口或对外演示后重新生成；
- [ ] 检查会话权限：默认只读；`write`/`terminal`/`dangerous` 仅对必要会话开启；`terminal` 视为任意命令执行；
- [ ] `external_ack_full_history`、`auto_push_on_pass` 保持关闭，除非明确评估；
- [ ] API Key 通过设置页保存（DPAPI 加密），不写入脚本、命令历史或导出配置；
- [ ] Agent 审批者/verifier 保持只读：`write/terminal/dangerous=false`，且与被审对象不是同一会话；
- [ ] 真实库迁移前已停服备份，并在副本演练；
- [ ] 不把 `.env`、token、数据库、备份、日志提交到 Git。

## 8. 故障排查

| 症状 | 处理 |
|---|---|
| 启动失败/端口占用 | 查旧进程 PID 并停止；确认 `--web-dist` 目录存在 `index.html` |
| `web_dist` 404 或页面旧 | 重新 `npm run build`，核对启动参数与 `web/dist/assets` 文件名 |
| 401/Invalid local token | 通过服务 URL 打开页面让后端注入 bootstrap token；核对 API 调用携带的 Bearer |
| 迁移失败 | 停止服务，保留日志与失败库副本；用停服备份恢复后，在副本上定位迁移问题再重试 |
| `uncertain` 操作堆积 | 在恢复界面逐条查看参数/结果，人工选择 accept/discard/requeue；不要批量强制重放 |
| 上下文 90% 阻断/冷却 | 查看 ContextManager 指标；按需暂停自动压缩或降低输入规模，等待冷却结束后重试 |
| Git push 失败 | 见第 6 节代理绕过方法；先确认工作区状态与远端分支 |