# 任务规划、阶段门禁与审批策略

> 适用版本：`0.1.0` + Migration 36（2026-12-22）。本文区分「当前已实现」与「后续规划」，避免把设计当现状。

## 1. 为什么是双层

复杂任务需要两本独立的账：

1. **Plan（基线）**：做什么、为什么做、按什么标准验收——产出稳定条目与 `exit_criteria`；
2. **Stage（阶段执行）**：谁在什么时候做、交了什么 artifact、审核结论如何——事件溯源，可重建投影。

两者通过 `stage.plan_item_id` 关联：生成 stage 时复制 `exit_criteria_snapshot`，之后修改/删除 plan item 不会改变已生成 stage 的验收标准。

## 2. 当前已实现的数据模型

| 表 | 作用 | 关键约束 |
|---|---|---|
| `plan_baselines` | 基线版本 | 版本不可变（`trg_plan_baselines_immutable`）；`source`（human/agent）、`approval_status`、`approved_by`；source 不可改写（`trg_plan_baselines_source_immutable`） |
| `plan_items` | 基线条目 | 稳定 `plan_item_id`；支持 add/revise/drop 提案状态 |
| `plan_events` | 规划事件账本 | 基线创建、提交提案、审批、决策、阶段生成桥接 |
| `stage_events` | 阶段事件账本 | `stream_id=task-<id>`，单调 `seq`，`event_id` 幂等；乐观并发 `expected_stream_version` |
| `stage_projection` | 阶段当前投影 | 可从事件流重建；`reviewer_session_id` 是 verifier 身份权威 |
| `stage_artifacts` / `stage_reviews` | 交付与审核 | artifact、review、verification report 关联 |
| `verification_reports` | verifier 报告 | 以退出码为权威；含因果一致性字段与基线篡改校验 |
| `tasks` 规划字段 | 任务级设置 | `auto_approve_agent_plan`（旧，兼容）、`approval_policy`、`approver_session_id`、`requires_human_approval`、`auto_push_on_pass` |
| `stream_versions` | 阶段事件流版本 | 乐观并发控制，冲突 API 返回 409 |

## 3. 版本与锁定语义

- 人类保存基线 → 追加新版本；旧行保留，不原地改。
- 基线锁定后，Agent 的 add/revise/drop 全部强制进入 pending 提案，不可直接生效；人类也需先解锁再建新版本。
- 有生效（approved）基线时，Agent **只能**通过 `propose_plan_update` 提增量提案，不能再用 `create_task_plan` 覆盖整份基线。
- 无生效/待审批基线时，Agent 可用 `create_task_plan` 创建 `source=agent` 的 v1 提案，审批结果取决于任务级策略。
- 人类新建 v2 时若存在 pending Agent 基线：先将该 Agent 基线标记 `rejected`（`reason=superseded_by_human_baseline`），再创建人类基线；历史完整保留。

## 4. 审批策略（Migration 36，当前实现）

`tasks.approval_policy` 三选一，默认 `human_only`：

| 策略 | 行为 |
|---|---|
| `human_only` | Agent 基线保持 `pending_approval`，等待人类在任务规划面板批准/驳回 |
| `agent_reviewer` | 要求配置合法的 `approver_session_id`；创建时写 `plan.baseline_review_requested` 并投递 `<plan-review-ask>` 给审批者；审批者可用 `decide_task_baseline(accept|reject|escalate)` |
| `auto` | 直接 `approved`、`approved_by=auto`，写 system 事件；旧开关 `auto_approve_agent_plan=1` 迁移时回填为此策略 |

有效策略计算（`runtime/task_planning.py::_effective_approval_policy`）：

1. 若 `requires_human_approval` 包含 `"baseline"` → 强制 `human_only`（人工 veto 白名单）；
2. 否则读取任务 `approval_policy`；
3. 兼容旧字段 `auto_approve_agent_plan=true` → 视为 `auto`。

### 4.1 审批者资格

`_validate_plan_approver` 要求：

- 审批者 Session 存在，且属于当前任务或群组范围；
- 不能是本次基线提案者本人（身份隔离 `proposer ≠ approver`）；
- 基础权限 `read=true`，且 `write / terminal / dangerous` 均不得为 true；
- 若是群组成员，其 `stage_roles` 必须包含 reviewer / verifier / auditor 之一（只读审计成员校验）。

运行时对审批者强制 `plan_approver_mode` 与 `audit_readonly`：deny 写/终端工具，只允许只读审计工具 + `decide_task_baseline`，并在 instructions 注入 `<plan-approver-role>`。审批者不读取提案者的内部推理链，只读取提案条目、理由与证据。

### 4.2 审批事件与可追溯字段

- `plan.baseline_review_requested`：请求审批（含提案与审批者）；
- Agent 决定事件 payload 包含：`approved_by=agent|''`、`approver_session_id`、`proposer_session_id`、`approval_policy`、`reason`；
- 人类决定同样写入决定与原因；
- `plan.baseline_escalated`：审批者选择升级人工；**不改变基线状态**，但阻断后续 Agent 决定；人类仍可批准/驳回。

### 4.3 审批者工具与 API

- Agent 工具：`decide_task_baseline(decision="accept" | "reject" | "escalate", reason)`；仅当前任务指定审批者可调用，且需基线处于待审批、未被 escalate。
- 人类 API：
  - `GET /tasks/{task_id}/plan`
  - `PUT /tasks/{task_id}/plan/baseline`
  - `POST /tasks/{task_id}/plan/baseline/decision`
  - `PUT /tasks/{task_id}/plan/settings`（策略、审批者、人工白名单）
  - `POST /tasks/{task_id}/plan/lock`
  - `POST /tasks/{task_id}/plan/proposals/{item_id}/decision`
- 规则设置只能由人类 API/UI 写入；Agent 没有修改策略/审批者/白名单的工具。

## 5. Stage 生成与门禁

- 仅允许从 approved 基线生成；**手动触发**、幂等；重复生成报 `StageStateError`。
- 每个 stage 绑定稳定 `plan_item_id` 与 `producer_session_id` / `reviewer_session_id`（producer ≠ reviewer/verifier），并在同一事务写 `stage.planned` 与 `plan.stage_generated`（`caused_by=stage.planned event_id`）。
- verifier 是 reviewer 的只读专门化：只暴露 `read_file` + `run_verification` + `report_verification`；命令仅允许 pytest / ruff / mypy / tsc / eslint，禁止 `npm test` / `npm run <script>`。
- 以退出码为权威：任一 check 失败禁止 pass 并自动降级 rework；rework 必须带可执行建议并投递给 producer。
- 因果一致性：`within_scope`（系统从 git diff 提取，不信任 producer 自报）、`intent_ref_correct`、`no_decision_conflict` 确定性计算，LLM 只能判断 `responds_to_ask`；无 commit diff/不可解析 diff 默认 fail-closed。
- verifier commit 绑定（Option B，fail-closed）：被审 artifact 必须带 `commit_sha`；`run_verification` 与 `report_verification` 入口都校验 verifier 工作区 `HEAD == artifact.commit_sha` 且跟踪文件无未提交改动（`git status --porcelain --untracked-files=no` 为空）；缺少 `commit_sha`、非 git 工作区、HEAD 不一致或有跟踪文件改动时一律拒绝并返回 `VERIFIER_WORKSPACE_NOT_AT_COMMIT`。这要求 **verification 期间 producer 保持 idle**（不提交、不改工作区）；隔离 worktree + 依赖挂载是下一步演进，不改变本约束的语义。**untracked 文件不参与 dirty 判定**（构建产物、缓存不阻塞验证）；但若测试依赖 workspace 内的 untracked fixture/本地配置，它不在 commit 里，迁移到隔离 worktree 前应先显式纳入 git 或加入需要拷贝的路径白名单。`verification_binding` 只有 `commit` 才能通过工具层 guard；即使直接调用 `TaskPlanningService.report_verification`，显式传 `replay` 时非豁免阶段的 `pass` 也会因 `verification_binding != commit` 被拒（`rework`/`reject` 不受限；`substantive_change_required=false` 的豁免阶段例外）。
- 基线防篡改改为按**被审 commit 内容**校验（`git show <commit_sha>:<path>`）而非工作区当前文件；`verification_reports` 的 `replay.commit` 固定为被审 artifact 的 `commit_sha`（`baseline_commit` 单独字段），并记录 `verified_commit` / `workspace_head_at_verify` / `dirty` 供审计核对。Windows `core.autocrlf` 兼容仅做行尾桥接：先与 commit blob 原始 SHA-256 比对，不一致时才尝试把 blob 规范成 CRLF 后的 SHA-256 与锁定哈希比对；任何正文/字符改动都会改变哈希而失败，只有纯行尾差异（CRLF↔LF）会被视为等价。
- 确认/审核类阶段可由规划者显式设置 `substantive_change_required=false`（`plan_stages` payload 或 `plan_stages_from_baseline` 的 `no_diff_plan_item_ids`），producer 不可自报。
- push 门禁：`gate.passed` / `gate.blocked` 进时间线；去重签名只含排序后的稳定 `reason_codes`；`auto_push_on_pass` 默认关闭，失败回落末阶段 rework。

## 6. 历史兼容与迁移

- Migration 36 把旧 `auto_approve_agent_plan=1` 的任务回填 `approval_policy=auto`；其他任务保持 `human_only`；
- 新增 `approver_session_id`、`requires_human_approval`（JSON 数组），不改旧表已有语义；
- 旧 API/前端字段 `auto_approve_agent_plan` 仍兼容读写，但新代码以 `approval_policy` 为准；
- 迁移前必须停服务并备份真实库，先在副本演练；仅显式设置基线锁/阶段的旧任务才启用规划，不会自动改旧任务。

## 7. 角色边界：业务角色 vs 阶段角色

- **业务角色 `role`**：群组成员意图的纯提示性自由文本（`normalize_intent` 仅 strip + 截断 2000）。只用于 `render_member_intent` 注入 instructions、`build_intent_ask` 拼「以「X」身份」、`intent_ref` 哈希、审计回溯；**不参与**权限、只读隔离、门禁、过滤、阶段绑定、状态机。历史库中无 `role` 脏数据。
- **阶段角色 `stage_roles`**：群组成员上的 producer/reviewer/verifier/auditor 元数据，用于只读隔离和写前冲突校验（同成员不得兼 producer 与审阅角色）。实际 stage 绑定以阶段计划里的 `producer_session_id` / `reviewer_session_id` 为准，verifier 身份权威是 `stage_projection.reviewer_session_id`。
- UI 文案已明确区分：「业务角色（role：人设与视角，区别于右边的阶段角色）」与「阶段角色仅用于只读隔离等策略；实际 stage 绑定以阶段计划中的 producer/reviewer(verifier mode) 为准」。

## 8. 权限审批（Phase 1a + Phase 1b scope 生效已实现）

- 不把 `boss_agent` 加入现有 task 级 `approval_policy`；权限审批是 session/workspace/group 级、跨任务，使用独立 `permission_approval_policy`（Phase 1a 默认 `human_only`）。
- Migration 37 新增 `permission_requests`（`pending/granted/denied/escalated/expired`，带 `scope_json` 预留、`risk_tier`、`reason`、`evidence_json`、`expires_at`、`grant_id` 等）并重建 `permission_grants`：去掉 `UNIQUE(session_id, permission)`，增加 `scope_json/risk_tier/legacy_broad_grant/source_request_id/approver_session_id/grant_event_id/revoked_at`。旧行回填 `scope_json=NULL`、`risk_tier='high'`、`legacy_broad_grant=1`、`approver_session_id=NULL`，保留原 `granted_by`。
- 工具 `request_permission(permission, reason, scope=None)` 声明 `permission="read"` 且不桥接 `report_intent`。`read` 默认开启、不接受申请（返回明确错误且不落库）；`write / terminal / dangerous` 统一按 `high` 风险处理并强制人工审批，`agent_reviewer` 无批准入口。审批 API 使用严格 schema（`extra="forbid"`），批准时服务端原样复制申请中的 `permission` 与 `scope_json`；Phase 1a 曾先只存档 scope，Phase 1b 起工具层按 scope 实际拦截。
- 申请 24 小时过期：读取队列/审批时懒检查 + `ObservabilityMixin._watchdog_loop` 兜底扫描，幂等发出 `permission.expired`。`POST /permissions/requests/{id}/approve|deny|escalate`；`escalate` 在 Phase 1a 只是状态占位（必须带非空 reason），不引入更高审批者层级。自批拒绝（审批 session 与申请 session 相同即拒）。Web 审批页将 `pending` 与 `escalated` 分栏显示，已升级项展示升级说明。
- 批准在单个事务内完成 `request CAS pending|escalated -> granted` 与 `INSERT permission_grants`；批准时原样复制申请的 `scope_json`（空=全 workspace），CAS 失败或插入失败整体回滚，不会留下孤儿授权。人工审批入口（REST + token）写 `granted_by='user'`、`approver_session_id=NULL`；Phase 2 agent 审批才填审批者 session。`Database.execute()` 返回 `lastrowid` 而非受影响行数，所有状态迁移/CAS/撤销判断统一用 `Database.execute_count()`。
- `POST /permissions/grants/{id}/revoke` 仅允许人类操作，幂等（已撤销返回 `already_revoked` 且不重复发事件），用 `revoked_at` 标记撤销；无剩余有效 grant 时清 `sessions.permissions` 缓存。`granted_by` 记录“谁授予的（人/agent/system）”，新行可用 `approver_session_id` 记录审批 session，二者不冲突。
- 事件：`permission.requested / permission.granted / permission.denied / permission.escalated / permission.expired / permission.revoked`。`EventBus.emit(kind, session_id, /, **data)` 的 `kind/session_id` 为位置参数，payload 中同名键不再与信封参数撞参；`event_id` 关键字作为信封 id 消费（不进入 `event.data`）。
- Phase 1b scope 生效：文件类工具（`write_file` / `apply_patch` / `read_file`）按 `permission_grants.scope_json` 校验；`apply_patch` 逐个目标路径校验，任一越界整包拒绝；`run_command` 对受限 scope 直接拒绝（命令可写任意路径，无法可靠约束），仅全 workspace 或人工批准的 terminal 放行；`canvas_patch` 继续走独立 `canvas_edit` 开关。旧行 `scope_json=NULL` 按全 workspace 兼容。撤销与过期在下一次工具调用实时检查，`tool_calls` 记录 `grant_id` 与 `grant_revoked_mid_turn`，授权列表展示 scope/过期状态，`POST /permissions/grants/prune` 兜底清理过期授权。
- 后续：Phase 2 低风险白名单内只读 Agent 审批（白名单静态配置、人维护，`risk_tier` 由系统推导不由申请者填）；Phase 3 抽检与审计统计；`grant_id` 写入 `tool_calls` 闭合审计链。

## 9. 后置项

- `agent_consensus` / `agent_arbitrator`（多审批者共识/仲裁）；
- RAG / Context Retriever / Embedding；
- D-3 跨轮写冲突与 scope 重叠启发式；
- 混合路线（API + Codex/Web）协作取证。