# AGENTS.md — 接手与开发纪律

## 0. 当前阶段

- 阶段：P0–P9 通过；Flutter 迁移 R1 + R2 通过并冻结（`r2-freeze-20261201` → `920360e`）；R3 群组会话与统一消息（R3-MSG 一期）已入库，前端已复核并完成统一消息接入。
- 工作树与分支（截至 2026-12-02）：验收线为 `main`；主树 `G:\AgentWorkbench` 可能被 Web 迁移线切到 `feature/web-frontend`（有未提交改动时不要切换/清理）；需在 `main` 写入时用独立 worktree。已有 `G:\AW-LEGACY-IA`（`verify/flutter-legacy-ia-20261202`）、`G:\AW-UIA`（detached）为历史 worktree，不动。
- 当前虚拟环境：`G:\AgentWorkbench\.venv`（Python 3.12.16）。
- 运行数据：`%LOCALAPPDATA%\AgentWorkbench`（不要提交）。
- 架构：事件驱动多会话 Runtime + 统一 `AgentAdapter` + 有向通信拓扑 + 外部副作用幂等边界；见 `docs/ARCHITECTURE-V2.md`、`docs/RELIABILITY-P1.md`。
- 边界：V1.0 只验收 API Agent；Web Agent 仅完成机制 P0，不得显示为可用；Supervisor 冻结。
- 数据库：真实库已迁移到 Migration 15（群组轮次/验收/插话）；迁移前备份在 `.acceptance/workbench_pre_migration5.db`（不要提交）。

任何接手者先读：

1. `docs/plan/PARALLEL-DEV-PROTOCOL.md`（双线所有权、准入、节奏；**先读这一份**）
2. `PROGRESS.md`（阶段状态、已完成、下一步）
3. `docs/audit/R2.6-ACCEPTANCE.md`、`docs/audit/R3-GROUP-FRONTEND-VERIFY.md`（最近两次验收的真实数字与边界）
4. `docs/audit/FEATURE-PARITY-GATE.md`（能力对齐门禁怎么判）
5. `docs/README.md` 与 `docs/guide/`（当前说明文档：产品、使用、规划审批、开发、运维）
6. 本文件

## 1. 不可违反的纪律

- 由主 Agent 独立完成开发，禁止创建子 Agent/Organizer。唯一例外：用户显式要求派子 Agent 做只读监督时，监督者不得改源码、不得提交、不得跑真实模型。
- **一棵树只能有一个写入者**（2026-12-02 修订为单树，覆盖旧的双线条款）。
  - 开发与验收都在 `G:\AgentWorkbench` + `main`；`G:\AW-GROUP` 双线已于 2026-12-02 结束，不再是开发树。
  - 原因：R2.6 验收时两边同时写主树，同一 commit 连跑三次得到 3 / 6 / 11 个不同失败，只能靠 `git archive` 快照才验出真结论。
  - 验收一律在**提交快照**上跑，不在活的开发树上跑；禁止在别人正在写的树里 `checkout` / `stash` / 移动文件。
- 优先复用成熟开源 SDK 与官方模块；能直接复用 Pydantic AI Core / Harness 的，禁止重复造轮子。
- 禁止「能编译」冒充「已验收」：界面改动必须真实启动 + 截图，测试必须证明用户操作触发了真实 API。
- 所有功能必须真实实现；禁止模拟数据、伪造验收结果；禁止通过扩大白名单/豁免绕过门禁。
- 每个工作包独立提交、独立回归；功能与 lint 修复不得混在同一提交。
- 不擅自扩大产品范围；不改其他工程文件；不合并旧工程、不发布远端。

## 2. 技术基线（P0 锁定）

| 组件 | 版本 | 用途 |
|---|---|---|
| Python | 3.12.16 | 运行时 |
| pydantic-ai-slim | 2.77.0 | Agent 循环、模型适配、工具执行、流式事件 |
| pydantic-ai-harness | 0.77.0 | FileSystem / Shell / Compaction / Memory / ConversationStore |
| Flutter / Dart | 3.50.1 / 3.14.0 | 桌面外壳（`frontend/`，不再使用 Qt/PySide6） |
| material_ui | ^1.1.0 | 前端组件入口（禁止再用 `package:flutter/material.dart`） |
| http / web_socket_channel | ^1.6.0 / ^3.0.3 | REST 与 WS |
| aiosqlite | 0.22.1 | 异步 SQLite |
| httpx | 0.29.0 | 模型探测/HTTP |

依赖锁定文件：`requirements.lock`（由 `pip freeze` 生成，提交到仓库）。

## 3. 架构约定

- 单进程：Flutter 主 isolate 只负责界面（`frontend/`）；网络与调度在 Python asyncio；阻塞文件操作走线程池；终端走独立子进程。
- 模块边界：
  - `frontend/lib/ui/` 只做展示与用户输入，全部经 `AppStore` → `ApiClient`，不直连后端 HTTP。
  - `application/` 统一用例，协调 runtime/storage/messaging。
  - `runtime/` 每会话一个 `SessionWorker`，同一会话同一时刻只执行一个推理轮次；`runtime/` 不得依赖任何 UI 框架。
  - `adapters/` 统一 `AgentAdapter`（send_message/wait_for_completion/get_output/get_status/cancel）；API Agent 用 Pydantic AI，Web Agent 仅占位且未通过 P0 前不得启用。
  - `providers/` 模型配置 → Pydantic AI Model 的薄适配；禁止把供应商逻辑散落到 runtime。
  - `tools/` 工具注册、权限、路径守卫；优先调用官方 `FileSystem` 与 `Workspace.run`。
  - `messaging/` 持久化投递 + asyncio 唤醒；数据库是事实来源。
  - `storage/` 迁移与仓储；所有写操作事务化。
  - `security/` DPAPI 凭据；密钥不落日志。
- 群组会话（R3）：`runtime/group_ops.py` 只做确定性接力控制，不另建执行器；接力只由数据库 `completed` 终态触发，`failed/interrupted/cancelled/uncertain` 一律不接力；`agent_groups` / `group_members` 为 Migration 13，成员仍是独立 Session。
- 协作拓扑：`collaboration_members` + `collaboration_edges` 有向图；完成事件只按出边投递；relay 模式不注册 `send_message` 工具，active 模式才注册。
- 模型历史使用官方 `SqliteConversationStore` 持久化；UI 消息与工具审计用自有表，两者通过 `turn_id` 关联。
- 上下文压缩使用官方 `TieredCompaction`（ClearToolResults + SummarizingCompaction）；`ContextManager` 是 Runtime 服务（不是 Agent），替换 SummarizingCompaction 的执行者并从原始消息表重建摘要，叠加 pinned facts 注入与审计（`context_manifests` 中 `adapter_id=context_manager_audit`，普通读取默认按 `context_manager%` 排除）；外部执行器须显式确认 `external_ack_full_history`，默认剥离工具消息/结果，API Key 只走环境变量；90% force 阈值压缩失败会阻止本轮模型调用并进入阻断冷却（默认 60s，不重试不重复阻断，保存设置重置；0 表示禁用冷却），设置页提供「暂停自动压缩」止损开关（暂停/冷却期不挂载自动压缩能力，暂停时 UI 明确提示上下文可能溢出）；冷却期内若仍 ≥90% 仍硬阻断保护窗口但不重复 emit 事件；pinned 静态预算 ≤窗口 12.5%（与 R-03 memory 25% 分离；1000 小窗口下 R-03 绝对下限 500 优先于 37.5% 比例，ContextManager 实际把窗口钳到 ≥8000，注释见 `context_budget.py`）；pinned 的 tool_states 按 uncertain > denied > error，uncertain 独立上限 24、denied/error 共享上限 12 且排在预算截断最前（超限时较老 uncertain 被省略并提示人工核查，见 `context_budget.py`），success/cancelled 有意不进 pinned；阻断/冷却放行/冷却继续阻断/冷却重置/暂停计数进入 `/system/metrics.compaction`；设置页可切换 Builtin/External 执行器；RAG/Retriever 不在此链路。
- 验证角色（Migration 32）：verifier 是 Stage-Gate reviewer 的 `role=verifier` 只读专门化，不新增 runtime；运行时只暴露 `read_file` + `run_verification` + `report_verification`（无写/终端/规划提交工具），命令白名单仅 pytest/ruff/mypy/tsc/eslint，禁止 `npm test`/`npm run <任意脚本>`。`verification_reports` + `stage_baselines` 落库；`report_verification` 以退出码为权威（任一 check 失败禁止 pass，自动降级 rework），`rework` 必须带可执行 suggestions（failed_criteria/reason/expected_change/scope_limit）并注入 producer 返工投递；基线测试由首次 `review.requested` 快照哈希，每次报告校验篡改；`report_verification` 事件仍走 `review.decided` → pass/rework/reject 的 Stage-Gate 派生。方案 B 因果审维度：verifier 额外提交 `causal_consistency`，其中仅 `responds_to_ask` 由 LLM 判断，`within_scope`/`intent_ref_correct`/`no_decision_conflict` 由 `stage_events` 切片确定性计算且不可被 LLM 覆盖（覆盖尝试记 `override_attempts`）；`within_scope` 只认系统从 producer commit 提取的 git diff（producer 自报 changed_paths 仅参考，无 commit diff 时 fail closed）；`substantive_change` 规则默认要求权威 git diff 非空，合法空 commit 或不可解析 diff 均 fail-closed 并强制 pass 降级 rework（空提交不能靠 LLM responds_to_ask 放行）；规划者可在 stage 级显式设置 `substantive_change_required=false` 豁免审核/确认类阶段（`plan_stages` 的 stage payload 或 `plan_stages_from_baseline` 的 `no_diff_plan_item_ids`，前端基线段勾选并显示「确认/审核类阶段」徽章；producer 不可自报），豁免后仍需独立 verifier 的 responds_to_ask、exit_criteria 与客观检查，push 门禁不要求该 stage 绑定 commit（若绑定仍校验 commit 存在/祖先）；`plan_stages` 强制 producer ≠ reviewer/verifier，`report_verification` 拒绝 producer 提交报告；push 自动触发默认关闭：Migration 34 的 `tasks.auto_push_on_pass` 需显式开启才会在门禁通过后自动 push；门禁结论始终以 `gate.passed`/`gate.blocked` 事件入时间线，去重签名只含排序后的稳定 reason_codes（`reasons` 仅展示不进签名，同 commit 相同 codes 幂等——含 `gate.passed`；原因 codes 变化或新 commit 才发新事件），失败 payload 带 `reason_codes`；自动 push 失败复用 `artifact.push_failed` + 末阶段 `rework.requested`（stage 回到 reworking，不静默停在 completed），修复后新 revision pass 会再次自动 `maybe_auto_push`（无需人工点重试）；前端 Push 门禁徽章区分「门禁通过 · 待推送」「已推送」「未满足」；`plan_stages`/`plan_stages_from_baseline` 共用 `validate_stage_role_assignment` 校验 producer≠reviewer/verifier 且双方 session 存在并属于本任务/群组（外部审计 session 必须显式加入任务或群成员集合，当前无任意 session 直授 API），历史扫描脚本同时覆盖缺 actor 的 verification report（`verifier_actor_missing`）；ContextManager 冷却期内仍超限时返回错误需带原因+剩余秒数；因果 `within_scope` 区分合法空提交（empty_diff）与无法计算 diff（fail-closed）；历史冲突用 `scripts/scan_producer_reviewer_conflicts.py` 只读扫描；verifier 身份权威是 `stage_projection.reviewer_session_id`（reviewer 的专门化只读 mode），`group_member_policy.stage_roles` 仅作只读隔离元数据（写前校验同成员不得兼 producer 与审阅角色），前端任务规划与群组编辑必须同步展示/校验这些冲突；pass 遇因果失败强制降级 rework，reject 不受限，因果字段写入 `verification_reports.report_json` 与 `review.decided` payload；verifier 是事件级同步骨架上的专门化执行者，不是事件机制本身。
- 记忆使用官方 `Memory(SqliteMemoryStore)`，namespace 按会话隔离，默认关闭、会话设置显式开启。
- 终端在 Windows 上使用官方 `Workspace.run`（`WindowsWorkspaceBackend`），不要自己实现 PowerShell 执行器。
- 外部副作用统一经 `runtime/side_effects.py`：稳定键 `v2:<scope>:<tool>:<canonical_args_hash>`；只有 `write_file`/`apply_patch`/只读命令可 `local_cache` 复用，非只读命令必须 `uncertain_only`，不得统一套用缓存。
- Task 预算统一经 `runtime/budget.py`：Token/模型调用/工具调用/墙钟四类硬上限；超限暂停写 `budget_blocked` 与 `budget_events`，人工 `force_budget` 才能继续。
- 禁止宣称所有外部副作用绝对幂等；没有 HTTP/API 工具时，`server_idempotent` 只是预留分支。
- `apply_patch` 是唯一需要自实现的工具（官方无 unified diff 工具），执行前后仍走官方 `Workspace.read_text/write_text`。

## 4. 开发命令

```powershell
cd G:\AgentWorkbench
.\.venv\Scripts\python.exe scripts\check_boundaries.py --strict-size   # 规模 + 能力对齐
.\.venv\Scripts\python.exe -m pytest -q                                # 需独立数据目录
.\.venv\Scripts\python.exe -m pip freeze > requirements.lock
```

`pytest` 必须带独立数据目录，避免碰真实库：

```powershell
$env:AGENT_WORKBENCH_DATA_DIR="$env:TEMP\aw-dev"; .\.venv\Scripts\python.exe -m pytest -q
```

前端（Flutter 3.50.1 在 `G:\AgentWorkbench\.tools\flutter`）：

```powershell
cd G:\AgentWorkbench\frontend
& "G:\AgentWorkbench\.tools\flutter\bin\flutter.bat" analyze
& "G:\AgentWorkbench\.tools\flutter\bin\flutter.bat" test
& "G:\AgentWorkbench\.tools\flutter\bin\flutter.bat" build windows --release
```

Release 产物：`frontend\build\windows\x64\runner\Release\agent_workbench_ui.exe`。真实运行验收用 `--page=<0..6>`、`--capture=<dir>`、`--probe=font` 等探针（页序：0 工作台 / 1 拓扑 / 2 任务 / 3 监督 / 4 记忆中心 / 5 群组 / 6 设置）。

## 5. 会话中断恢复清单

1. `git status` / `git log --oneline -10` 看最后提交。
2. 读 `PROGRESS.md` 的“当前阶段 / 下一步”。
3. 若在阶段中间：读该阶段小节与 `docs/` 下对应报告；不要重跑已完成的真实请求（会重复计费）。
4. 检查 `artifacts/` 是否有本轮证据；没有则补跑。
5. 继续开发前先跑 `pytest -q`，确认基线绿。

## 6. 验收红线

- 不允许把 Mock 结果当作端到端验收依据；Mock 仅用于单元测试。
- 不允许把 HTTP 200 当作模型能力验证；必须验证文本流、工具调用、错误返回。
- 不允许把“服务可用”显示为“模型正在执行”；状态必须来自真实 turn 状态。
- 不允许静默重放 `uncertain` 的外部操作。
- 不允许把本地缓存当作所有外部操作的幂等证明；必须按策略说明保证边界。
- 不允许在日志、数据库明文、导出配置中出现 API Key。

## 7. 双层任务规划 + 事件级阶段同步（2026-12-22）

- 迁移 31 + 35 + 36：`plan_baselines`（版本不可变，`trg_plan_baselines_immutable`；Migration 35 增 `source`(human/agent)、`approval_status`、`approved_by` 与 `trg_plan_baselines_source_immutable`）、`plan_items`、`plan_events`、`stage_events`、`stage_projection`、`stage_artifacts`、`stage_reviews`、`stream_versions`；`tasks.auto_approve_agent_plan` 默认 0；Migration 36 增 `tasks.approval_policy`（human_only 默认 / agent_reviewer / auto，CHECK 约束，旧 auto_approve_agent_plan=1 回填 auto）、`approver_session_id`、`requires_human_approval`（JSON 数组）。planning/stage 的 SQL 全部在 `storage/task_planning_repo.py`（任务字段 setter 在 `repositories.py`），`runtime/` 不写裸 SQL。
- 迁移 37（Phase 1a 权限申请/审批）：`permission_requests`（pending/granted/denied/escalated/expired，24h 过期，`scope_json`）；重建 `permission_grants`（去掉 `UNIQUE(session_id, permission)`，新增 `scope_json/risk_tier/legacy_broad_grant/source_request_id/approver_session_id/grant_event_id/revoked_at`，旧行回填 `scope_json=NULL, risk_tier='high', legacy_broad_grant=1, approver_session_id=NULL` 并保留 `granted_by`）。工具 `request_permission(permission, reason, scope=None)` 的 ToolSpec 权限为 `read`（`read` 申请被拒且不落库；`write/terminal/dangerous` 统一 high risk 强制人工，`agent_reviewer` 不生效，自批拒绝）。审批 API 严格 schema（`extra="forbid"`），批准原样复制 `permission`；`escalate` 仅为状态占位且 reason 必填；`revoke` 仅人可调、幂等返回 `already_revoked`、用 `revoked_at` 标记；读取/审批懒过期 + `ObservabilityMixin._watchdog_loop` 兜底扫描；请求过期幂等发 `permission.expired`。事件 `permission.requested/granted/denied/escalated/expired/revoked` 已登记。
- 迁移 38 / Phase 1b（权限 scope 生效）：`permission_grants.scope_json` 非空时生效、NULL 保持全 workspace 兼容。scope 规范化为 `{"paths": ["docs/**", "src/app.py"], "workspace_path"?: "..."}`（`runtime/permission_scope.py`）：拒绝绝对路径/盘符/`..`/空数组/未知字段/工作区不一致，校验失败 fail-closed；无通配符路径覆盖目录子树，`*` 不跨 `/`，`**` 跨目录。工具层：`write_file`/`apply_patch` 按目标路径校验（`apply_patch` 校验显式目标 + unified diff `---/+++` 头里的全部路径，任一越界整包拒，不写文件）；`read_file`/`list_files`/`search_files` 经 Hooks `tool_execute` 实时按 read scope 拦截（受限 read scope 下拒绝目录列举/搜索）；`run_command` 在受限 terminal scope 下直接拒绝（不解析命令写路径），仅全 workspace/legacy terminal 放行，verifier 白名单命令保持原特例。每次工具调用实时查询 DB 有效授权（排除 `revoked_at` 与过期 `expires_at`），故 revoke/过期在下一调用立即生效；中途撤销返回 `grant_revoked_mid_turn`，`tool_calls.grant_id` 与 `tool_calls.grant_revoked_mid_turn` 记录覆盖授权与中途撤销。审批批准原样复制请求 scope（不扩大），`permission.granted` 事件带真实 scope；`permission_grants.expires_at` 走同一懒检查/兜底扫描，清空 session 布尔标记且工具层本身不信任布尔（无有效 grant 拒绝）。Web「权限审批」页新增 scope 申请表单（路径输入）与 grant scope/过期展示，Phase 1a 的「scope 仅存档」文案已更新。
- 规划是双层：人类基线只追加新版本并保留旧行；agent 的 add/revise/drop 走提案；基线锁定时提案强制 `pending_approval`。`get_task_plan` 返回 active approved 条目 + proposals + superseded + locked + 基线来源/审批字段 + plan_events。
- agent 自主规划入口：无生效/待审批基线时可用工具 `create_task_plan` 创建 source=agent 的 v1 基线（`plan.created_by_agent`），审批按任务级 `approval_policy`：`human_only`（默认，pending 待人批）、`agent_reviewer`（必须配置任务范围内、非提案者、只读审计会话 `approver_session_id`；pending + 写 `plan.baseline_review_requested` 并投递 `<plan-review-ask>` 给审批者）、`auto`（直接 approved 且 `approved_by=auto`，写 system 事件；兼容旧 `auto_approve_agent_plan`）。审批者工具 `decide_task_baseline(accept|reject|escalate)` 仅指定审批者可调用，`accept/reject` 写 `source=agent/actor=approver`、payload 含 `approved_by=agent|'' / approver_session_id / proposer_session_id / approval_policy / reason`；`escalate` 不改基线状态、写 `plan.baseline_escalated` 并禁止 agent 再决定（人类仍可 accept/reject）。`requires_human_approval=["baseline"]` 强制有效策略为 `human_only`。人随时可新建 v2 覆盖（pending agent 基线先 rejected(reason=superseded_by_human_baseline)，历史保留），保留最终 veto。有 approved 基线后 agent 只能走 `propose_plan_update`。整份 agent 基线在 `TaskPlanningPanel` 的 `baseline-pending-panel` 审批，设置区提供策略/审批者/白名单控件；规则配置只由人类 API/UI 写（agent 无设置工具）。设置 `PUT /tasks/{id}/plan/settings`，审批 `POST /tasks/{id}/plan/baseline/decision`。
- 审批者只读隔离：`execution_pipeline` 对 `is_plan_baseline_approver` 的会话强制 read-only 权限与 deny write/terminal 工具（`plan_approver_mode`，SessionDeps/agent_builder 注入 `<plan-approver-role>`，只允许只读审计工具 + `decide_task_baseline`）；审批事件的可追溯字段与证据输入（提案+理由，不看提案者推理链）为后续人工抽检留痕。`agent_consensus` / `agent_arbitrator` 后置不在本轮实现。
- stage 生成仅允许 approved 基线、**人工手动触发**且幂等（重复调用报 `StageStateError`）；`stage.plan_item_id` 稳定引用 item，`stage.planned`/projection/`review.requested.exit_criteria_snapshot` 保存 criteria 快照，后续 plan item revise/drop 不覆盖已生成 stage。`stage.planned` 投影同事务为每个有 `plan_item_id` 的 stage 写 `plan.stage_generated`（system、`caused_by=stage.planned event_id`、payload 含 stage_id/plan_item_id/baseline_id/version），作为两事件账本的桥接。无 stage 任务也会注入 `<task-plan>` 规划引导（无基线→create_task_plan；pending→等待批准；approved→propose_plan_update）。
- 阶段同步是事件溯源：`stage_events` 为唯一真相，`stream_id=task-<task_id>`、单调 `seq`、`event_id` 幂等；乐观并发 `expected_stream_version` 冲突由 API 映射 409；`stage_projection/stage_artifacts/stage_reviews` 是投影，`rebuild_projection` 可从事件流重建。
- 服务入口：`runtime/task_planning.py::TaskPlanningService`；运行时接入在 `runtime/task_planning_ops.py`、`runtime/manager.py`；工具在 `tools/task_planning_tools.py`；API 在 `api/routers/tasks.py` 的 11 条 `/tasks/{id}/plan|stages...` 路由；前端入口 `web/src/features/tasks/TaskPlanningPanel.tsx`，事件消费在 `web/src/events/dispatcher.ts`。
- 兼容约束：无阶段投影任务走旧任务/群组/relay/D-1；有阶段投影的群组在 `group_ops.py` 跳过旧 relay；`done_criteria` 仅合流 artifact/review，不覆盖现有 D-1；`EventBus.emit` 调用必须过滤 payload 中的 `kind/session_id/event_id`，`test_task_planning.py` 有真实 EventBus 回归。
- 群组成员业务角色 `role` 与阶段角色 `stage_roles` 正交：`role` 属于 `StructuredMemberIntent` 对象字段（后端注入 instructions / intent_ask），`EditGroupDialog` 在目标/范围/完成判据/交接规则之前提供显式输入行（`member-intent-role-<session_id>`）；`stage_roles`（producer/reviewer/verifier/auditor）仅作只读隔离元数据。
- 验收要求：功能提交后用干净快照全量 `pytest`；真实库迁移前必须停服务并备份；仅显式设置基线锁/stages 才启用规划，不自动改旧任务。

## 8. 群组成员级深度思考（2026-12-22）

- 模型能力不新增表列/迁移：沿用 `model_configs.capabilities_json` 的 `supports_thinking`；设置页模型表单提供「支持深度思考」开关。`PUT /models/{id}` 按 `model_fields_set` 合并字段：`params`/`capabilities` 未传或传 `null` 保留原值，显式传 `{}` 才清空；`api_key` 未填保留原 `credential_ref` 并复用凭据槽位，避免保存模型时清空旧配置或产生孤儿密钥。
- 能力判定三值：`model_supports_thinking(config)` 在无 session/model_config 时返回 `None`；`codex`/`web` 路由占位（provider 为 `codex`/`web` 或 `capabilities.route` 为 `native`/`web`）或未显式标记时返回 `False`；仅 `capabilities.supports_thinking is True` 返回 `True`。`resolve_member_thinking` 仅在配置 `high` 且模型支持时为 `high`，其余为 `off`，不支持时带 `downgraded_reason="model_unsupported"`。
- 群组成员意图 `StructuredMemberIntent.thinking` 为二态 `off|high`（存 `agent_groups.member_intents_json`，不新增 Migration）。**行为变化：旧群组未设置 `thinking` 的成员现在按显式 `off` 执行，不再继承 `model_configs.params["thinking"]`；`params["thinking"]` 仅用于非群组会话。** 归一化时省略 `off`、只保留 `high`，因此旧成员意图内容哈希不变；成员意图 `intent_ref` 与 stage 的 `trigger_intent_ref`（来自事件 payload/事件 id）分离，`thinking` 变更不会中断已生成 stage 的引用。
- 保存校验分级：`set_member_intents` 仅在成员已绑定模型且明确不支持时拒绝（API 400）；成员尚未建 session/未绑模型（`None`）允许先保存，运行期兜底。运行期不阻断 turn：降级为 `off`，`intent_audit_json` 写入 `thinking`（配置值）、`effective_thinking`（AW 解析降级后准备交给模型适配器的生效档位）、`downgraded_reason`。**`effective_thinking` 不是仅配置意图**：在标准 Pydantic AI OpenAI-compatible 路径必须与出站请求的 `reasoning_effort` 一致；若适配器/供应商不使用该字段（Codex 原生、非 OpenAI 思考协议等），以实际出站参数为准，不能仅凭该字段判断模型内部是否思考。
- Pydantic AI 2.77 的 `OpenAIChatModel` 默认按 `model_id` 名称前缀 profile 判定 `supports_thinking`（未知 OpenAI-compatible 名称如 `doubao-*`、`fake-think` 会解析为不支持），`Model.prepare_request` 会静默剥离 `ModelSettings.thinking`。`providers/factory.py::build_model` 仅对 `openai` / `openai_compatible` 分支、且 AW `capabilities.supports_thinking is True` 时传入 `profile={"supports_thinking": True}`，确保成员 `high` 实际下发为 OpenAI-compatible 的 `reasoning_effort="high"`；Pydantic AI 对 partial dict profile 是**合并**到 provider/默认 profile 之上（保留 `context_window`、`openai_supports_reasoning` 等已知模型推断）；未标记模型保持默认 profile（不发送推理参数）。Anthropic 分支不注入任何 OpenAI profile 字段，继续使用其自身 provider profile 与 unified thinking 映射；Pydantic AI 2.77 的 `anthropic_model_profile()` 对所有模型名（包括未知/新模型名）都无条件返回 `supports_thinking=True`，不会按 Claude 名称前缀剥离 thinking，因此 Anthropic 侧不存在该镜像缺口（已用未知模型名回归测试覆盖）。其他非 OpenAI 思考字段需单独接对应 provider/profile。
- 现有模型默认未标记 `capabilities.supports_thinking`，升级后成员级深度思考对旧模型/旧群组暂不可用属预期路径：需先在设置页模型配置勾选「支持深度思考」，再回群组编辑为成员勾选；`USER-GUIDE.md` 3.2.1 已写明。
- `thinking_downgraded` 群组状态事件按 `(group.id, session.id)` 的配置/模型能力签名去重（仅配置或模型能力变化时重置），避免长对话每轮刷屏。
- `adapters/pydantic_ai.py::usage_dict` 额外记录 `reasoning_tokens`（取 `Usage.output_reasoning_tokens`，缺失为 0）。Pydantic AI 2.77 的 usage 约定 `output_reasoning_tokens` 已包含在 `output_tokens` 内，任务预算 `total_tokens = input_tokens + output_tokens` 不再重复加 `reasoning_tokens`；使用其他 provider 或 Codex native 时需观察实际 `output_tokens` 与 `reasoning_tokens` 数值确认该包含关系。
- Codex 原生适配器（provider `codex`/`capabilities.route="native"`）的 reasoning effort 由 Codex 自身配置（`codex.json` / Codex config）管理，不经过 Pydantic AI `ModelSettings.thinking`；成员意图的深度思考开关首版只作用于 Pydantic AI 路径，对 Codex 成员标记为不支持（保存 400 / 运行期降级），不会改动或误关 Codex 自身 reasoning 配置。
- 前端：编辑群组每个成员增加深度思考开关（`member-thinking-<session_id>`；`true` 可勾选，`false`/`null` 禁用并分别提示模型不支持/未绑定模型），成员状态栏显示「深思 / Thinking」徽章，设置页模型对话框增加「支持深度思考」开关。测试见 `tests/test_member_thinking.py` 与前端 `SettingsPage.test.tsx` 等。
