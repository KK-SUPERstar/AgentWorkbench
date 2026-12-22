# AgentWorkbench 使用说明

> 本文面向使用者与运营人员。接口/字段细节见 [PLANNING-APPROVAL.md](PLANNING-APPROVAL.md)，部署与备份见 [OPERATIONS.md](OPERATIONS.md)。

## 1. 启动与访问

### 1.1 本地 Web 模式（推荐）

```powershell
# 后端目录（仓库根）
G:\AgentWorkbench\.venv\Scripts\python.exe -m agent_workbench.api.server `
  --host 127.0.0.1 --port 8766 `
  --token <local-token> `
  --web-dist G:\aw-merge\web\dist
```

- 浏览器访问 `http://127.0.0.1:8766/`；页面启动时由后端注入本地 bootstrap token，无需手动填写。
- 健康检查：`GET /system/health`（带 `Authorization: Bearer <local-token>`），返回 `status=ready`、`db_version` 与当前进程信息。
- 构建前端：`cd web; npm test -- --run; npm run build`，产物在 `web/dist`。

### 1.2 前端开发模式

```powershell
cd web
npm install
npm run dev     # http://127.0.0.1:5173，/api 代理到 AW_BACKEND_URL（默认 http://127.0.0.1:8765）
```

后端若换端口，设置环境变量 `AW_BACKEND_URL`；开发模式默认使用 `dev-token`，请只在本机使用。

### 1.3 数据目录

默认 `%LOCALAPPDATA%\AgentWorkbench`，可用 `--data-dir` 或环境变量 `AGENT_WORKBENCH_DATA_DIR` 重定向。目录下包括：

- `data/workbench.db`：主数据库（SQLite WAL）
- `data/conversations.db`：会话历史存储
- `data/attachments/`、`data/memory/`、`data/index/`
- `logs/`：后端/运行日志
- `backups/`：人工备份（不在代码仓库内）

## 2. 首次使用流程

1. **配置模型**：在「设置 / 模型」中添加供应商（OpenAI/Anthropic/DeepSeek 等）、Base URL、模型 ID 与 API Key；密钥加密保存。
2. **创建 Agent / 会话**：选择模型、工作区（项目目录）、系统提示词与权限。默认只读；需要写文件/终端时再显式开启对应权限。
3. **单聊验证**：在工作台发送消息，确认流式输出、工具调用、上下文与停止按钮正常。
4. **建任务（可选）**：为复杂目标创建 Task，关联参与会话，配置预算与完成判据。
5. **建群组（可选）**：在「群组」中添加成员、设置发言顺序、目标、最大轮次与自动接力；群组用于多 Agent 协作，不等于 Task。
6. **配置规划与审批**：在任务规划面板设置基线、`approval_policy`，必要时指定只读审批者（见第 4 节）。
7. **执行与验收**：生成 stage、由 producer 提交 artifact、由独立 verifier 审核；通过后可手动 push 或按开关自动 push。

## 3. 会话、群组与成员意图

### 3.1 会话权限

- 权限项：`read`（默认开）、`write`、`terminal`、`dangerous`；
- 默认只读。开启 `write`/`terminal` 前必须先绑定工作区；
- `terminal` 可执行任意命令，属于高风险能力；不要以为路径守卫能约束 shell 内部行为；
- 权限变更会记审计事件（`session_permission_granted` / `session_permission_revoked`）。
- 权限申请（Web「权限审批」页）：可填写申请会话、权限、理由与 scope 路径（逗号/换行分隔的工作区相对路径，如 `docs/**, src/app.py`；留空=全 workspace）。人工批准后授权原样复制 scope，不扩大。
- scope 生效规则（Phase 1b）：受限 scope 的 `write` 授权只允许 `write_file`/`apply_patch` 在列路径内写入；`apply_patch` 会逐个校验 diff 目标路径，任一越界整包拒绝。`read` 授权若带受限 scope，`read_file` 也按路径拦截（默认无 read scope 为全 workspace）。受限 scope 的 `terminal` 授权会直接拒绝 `run_command`（命令可写任意路径，无法可靠约束）；需要跑命令时请申请全 workspace terminal（scope 留空）。`scope_json=NULL` 的旧授权保持全 workspace 兼容。
- 撤销与过期立即生效：下一次工具调用会实时检查 DB；同一回合中途被撤销时，工具结果与 `tool_calls.grant_revoked_mid_turn` 会标记，`tool_calls.grant_id` 用于追溯本次调用由哪条授权覆盖。授权列表显示 scope 与过期状态。

### 3.1.1 API Agent 配置与角色

Web 界面只管理 API 创建的 Agent（`adapter_type=pydantic_ai`）；Codex/Web 等其他方式创建的 Agent 仍可由底层接口管理，但不在设置页的 Agent 列表中编辑。

- 设置 / Agent 对话框可选择角色：`worker / researcher / architect / engineer / reviewer / verifier / coordinator`（已有未知角色显示为「自定义」）；`worker` 不额外注入指令，其余角色在运行时 instructions 中注入角色职责提示。
- 同一对话框可设置默认权限（`read/write/terminal/dangerous`），创建时显式写入 `adapter_type=pydantic_ai`。注意：后端仍兼容保存 `memory_scope` 字段，但运行时记忆注入由「记忆空间 + grant」决定，该字段暂不提供界面配置。
- Guard 设置中的「重复阈值/重复时间窗口（秒）」必须是正整数（阈值 1–1000、窗口 1–86400），非法值前端禁用保存、后端也会拒绝。
- 控制台「API Agent」页签可直接输入目标创建会话+任务并跳转任务详情；群组模式只跳群组页（群组任务在群组内事件任务表创建）。任务页头部也提供「新建任务」入口，可绑定已有会话作为 owner。

### 3.2 群组编辑中的两类角色

在「编辑群组」对话框中，每个成员同时有两类正交配置：

| 配置 | 位置 | 含义 | 是否参与门禁/权限 |
|---|---|---|---|
| 业务角色 `role` | 成员意图编辑区第一行「业务角色」 | 人设与视角，例如「架构师 / 产品经理」；注入模型 instructions 和本轮 ask | 否，纯提示性自由文本（trim，最长 2000 字符） |
| 阶段角色 `stage_roles` | 右侧阶段角色下拉（Producer / Reviewer / Verifier / Auditor） | 只读隔离、门禁角色元数据；实际 stage 绑定仍以阶段计划为准 | 是，用于只读隔离/冲突校验 |

业务角色只是告诉模型「你是谁、从什么视角看」；真正决定权限与审核关系的是阶段计划里的 `producer_session_id` / `reviewer_session_id` / `verifier_session_id` 与 `stage_roles`。新阶段要求三者互不相同（Worker、审核员 A、审核员 B）；旧阶段 `verifier_session_id` 为空继续兼容两角色模式。两者不需要填成同一个值。

成员意图其余字段：`goal`（目标）、`scope`（范围与边界）、`done_criteria`（完成判据）、`handoff_rule`（交接规则）。修改业务角色不会清空其他字段。

### 3.2.1 成员级深度思考（升级行为说明）

- 设置页的模型配置新增「支持深度思考」开关；只有明确标记为支持的模型，群组成员才能勾选「深度思考」。
- **升级后现有模型默认都没有标记支持深度思考，因此成员级深度思考暂时不可用，这是预期路径。启用步骤：** 先到设置页 → 模型配置填写模型并勾选「支持深度思考」→ 保存后回到群组编辑 → 为成员勾选「深度思考」。模型标记为支持后，成员意图保存 `thinking=high` 才会通过保存校验并在运行时生效。
- 群组成员意图中的深度思考为显式二态：**勾选 = `high`，不勾 = `off`**。**升级后，旧群组成员未配置过深度思考的，一律按显式关闭处理，不再继承模型配置里的默认思考参数**（模型默认的 `params.thinking` 仅用于非群组会话）；如需深度思考，请在编辑群组时为成员重新勾选。
- 成员尚未绑定模型、或模型标记为不支持时，编辑群组中的开关会被禁用并显示原因；若保存后模型能力被改为不支持，运行时会自动降级为普通模式并提示一次，不会让本轮直接失败，审计中会记录配置值与实际生效值。
- Codex 原生会话的推理强度由 Codex 自身配置管理；首版成员级深度思考开关仅作用于标准模型适配器，不跨机制接管 Codex 的推理配置。

### 3.3 群组运行

- 群组状态：`active` / `paused` / `stopped` / `ended`；`archived` 是独立标记。
- 暂停只停止新投递，不取消当前执行；停止会取消当前轮次并落 `stopped`。
- 成员可调用 `report_intent(status=blocked|need_info|handoff, reason, details)`；`blocked/need_info` 会暂停自动接力，等待人工处理。
- 只有数据库 `completed` 轮次触发接力；失败/中断/取消/不确定不接力。
- `@成员` 可定向投递；用户消息优先于自动接力。

### 3.4 群组内事件级任务表

- 带任务（`task_id`）的群组在时间线上方展示「事件级任务表」，不再只有一个聊天输入框。
- 可直接粘贴任务清单到任务表输入框：每行一项，支持 `1.`/`2、`/`-` 编号列表、Markdown 表格或制表符分隔（首列为任务、其余列为判据/备注）；粘贴后立即按表格预览，点击「保存为任务表」写入任务规划基线。
- 点击「生成事件阶段」后，每个任务条目对应一个阶段：`passed` 显示为「已通过」，阶段解锁/执行/评审中显示为「进行中」，「pending」或尚无阶段显示为「未执行」，驳回/升级显示为「阻塞」；状态由 `stage_events` 投影实时驱动，不从粘贴文本推断。
- 已有阶段计划后不可在群组面板覆盖任务表；需要改任务清单请在任务页新建基线版本（历史阶段保持可追溯）。

## 4. 任务规划与审批操作

入口：任务页 → 规划面板（双栏：基线/条目 + 阶段执行时间线）；任务模式群组内也可直接维护事件级任务表（见 3.4）。

### 4.1 人类建/改基线

- 编辑基线 → 保存为新版本。基线只追加版本，旧版本保留且内容不可变（数据库触发器保护）。
- 基线锁定后人类也不能直接覆盖；需要先解锁，再保存新版本。
- 如果当前有待审批的 Agent 基线，人类保存新版本会先驳回该 Agent 提案（事件记录 `superseded_by_human_baseline`），再创建人类基线；历史保留。

### 4.2 Agent 提案

- 无基线时，Agent 可用 `create_task_plan` 创建自主 v1 提案；有生效基线后只能 `propose_plan_update` 提增量提案（add/revise/drop）。
- 基线锁定或有待审批提案时，Agent 提案不会直接生效，进入 `pending_approval`。
- 待审批面板展示整份提案条目与判据，可按策略由人或指定 Agent 审批。

### 4.3 审批策略设置

顶栏设置区：

- **基线审批策略**（`approval_policy`）：
  - `human_only`（默认）：必须人工批准；
  - `agent_reviewer`：投递给指定的只读审批会话，审批者可 accept / reject / escalate；
  - `auto`：可信场景直接生效，事件 `approved_by=auto`（旧 `auto_approve_agent_plan=true` 兼容为 auto）。
- **审批会话**：选择任务/群组范围内的只读会话；不能是提案者本人；群组成员须具备 reviewer/verifier/auditor 审计角色。
- **基线必须人工批准（veto 白名单）**：勾选 `requires_human_approval=["baseline"]` 后，即使策略是 `agent_reviewer` 或 `auto`，有效策略仍强制 `human_only`。
- 这些规则配置只有人类 API/UI 可写，Agent 没有设置工具；Agent 只能读当前策略。

### 4.4 pending 面板提示

- 普通：等待人工批准；
- `agent_reviewer` 且已指定审批者：显示「已投递给只读审批者 X」；
- 审批者调用 `decide_task_baseline(decision="escalate")`：显示「已被审批者升级人工裁决」，Agent 不能再决定，人类仍可批准或驳回。

### 4.5 生成阶段与执行

- 只有 approved 基线才能生成 stage；**生成由人在 UI/API 手动触发**，幂等（已存在阶段计划时重复生成会报错）。
- 每个 plan item 对应一个 stage；`stage.plan_item_id` 是稳定引用；`exit_criteria` 在生成时快照，之后修改计划条目不会改已生成 stage 的审核标准。
- stage 流程（三角色 / 两道独立关口）：Worker(producer) 提交 artifact → 审核员 A（Reviewer，跑基线/白名单测试并审 Worker 结论，`report_review`）→ 审核员 B（Verifier，只读对照 stage events/commit diff/exit criteria/审核员 A 报告审完成度，`report_completion_review`，不重复跑测试）；任一否决回 producer，两道都 pass 才 `passed` 并解锁下一关。
- 旧两角色阶段（生成时未绑定 `verifier_session_id`）继续兼容 reviewer 兼任 verifier 的单关口模式与 `report_verification`。
- `substantive_change_required=false` 可用于确认/审核类 stage（由规划者显式指定，producer 不能自报）。
- push 门禁通过后可手动 push；`auto_push_on_pass` 默认关闭，开启后才自动 push；失败会回落为末阶段 rework 并留事件，修复后可重试。

### 4.6 人工 veto

- 人类随时可以：
  - 解锁基线并保存新的人类版本；
  - 在 pending 面板批准/驳回 Agent 基线（包括已 escalate 的）；
  - 对已 push 的 commit 执行 revert（需填写原因）；
  - 修改审批策略、白名单、仓库映射与 `auto_push_on_pass`（均记审计日志）。
- Agent 审批者只读，不能写文件/跑终端/commit/push，也不能审批自己的提案。

## 5. 记忆与上下文

- 项目记忆、共享任务记忆、会话记忆均可在界面查看/编辑/删除；每轮注入项目记忆与当前任务共享记忆。
- 记忆页支持归档空间、空间继承/迁移（inherit/merge/transfer）、workgroup 成员增删、`auto_record` 设置、全局搜索、归档空间导入与彻底清理；授权模式对应后端 `once/timed/persistent`（限时需填秒数），并支持一键清理过期授权。
- 会话记忆默认关闭，需在会话设置显式开启。
- ContextManager 支持自动压缩、pinned facts、90% 保护与阻断冷却；设置页可切换 Builtin / External 执行器、暂停自动压缩、调整 pinned token 预算。
- 设置 / Runtime 页可编辑并保存 Guard 策略（启用、检查点、重复工具阈值与窗口）；只有 `guard` 引擎配置当前有运行时消费者，其他 engine 键仅作扩展存档。
- 会话工作台展示订阅整体状态及 watching/paused/blocked 计数。
- External 执行器要求显式确认 `external_ack_full_history`；默认剥离工具消息/结果，该开关属于高风险配置，应由人确认。

## 6. 常见问题

| 现象 | 排查 |
|---|---|
| 页面提示 `Invalid local token` | 确认通过服务地址访问（bootstrap token 由后端注入），不要用旧标签页或手工拼 URL |
| 服务 `ready` 但 `db_version` 不是最新 | 旧进程未重启；停服备份后重启新代码 |
| 写权限无法开启 | 会话未绑定工作区；先选择项目目录 |
| Agent 提案一直 pending | 查看审批策略：默认 `human_only` 需人批；`agent_reviewer` 检查是否指定了合法只读审批者 |
| Agent 审批者无法调用 `decide_task_baseline` | 仅当策略为 `agent_reviewer`、当前会话是指定审批者、基线 pending 且未被 escalate 时可用 |
| 「生成阶段计划」不可用 | 基线未批准 / pending / rejected，或当前无可用三角色（Worker、审核员 A、审核员 B 三者互不相同） |
| 自动化 push 没发生 | `auto_push_on_pass` 默认关闭，或 push 门禁未通过（看时间线 `gate.blocked` 原因） |
| 需要恢复被中断的执行 | 按界面提示人工核验 `uncertain` 外部副作用；不会自动重放，确认后再接受/放弃/强制重排队 |