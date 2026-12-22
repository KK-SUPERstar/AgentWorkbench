# 前端接线审计：协作 / 群组 / 任务 / 监督（2026-12-21）

- 审阅对象：`G:\aw-merge` 的 Web SPA（`web/src`，114 文件 / 20,056 行）与桌面壳 Flutter（`frontend/lib`，53 文件 / 19,658 行）
- 对照基线：活服务 OpenAPI（145 path / 167 操作）、`events/catalog.py`（66 条 spec，去重后 63 种）、`api/routers/{groups,collab,tasks,supervisors,conversations}.py`
- 方法：静态核对。① `web/src/api/endpoints.ts` 定义的 185 个 API 方法逐个查 UI 调用点（142 个被引用、43 个未被引用）；② 后端事件 catalog 与 `web/src/events/dispatcher.ts` 逐 kind 对照；③ 群组/拓扑/任务/监督/对话五个功能域逐组件读源码；④ 与 Flutter 壳同能力对照。
- 范围声明：本次**未改任何代码**；结论来自源码与现有 e2e 清单（`web/e2e` 14 个 spec）。

## 0. 结论摘要

**主干接线是完善的**：Web 端已把群组（创建/编辑/成员/分工/权限/人工线路/暂停恢复停止/插话 safe·interrupt/@点名/验收徽标/失败重试提示）、拓扑协作（多人建协作/自定义边/四类预算/pause·resume·stop·finish）、任务与恢复（预算快照/预算审批/检查点/uncertain 投递处置/待核验 turn）、监督（增删改/告警/摘要/提问）都用真实 REST + WS 事件失效刷新接上了，没有假数据占位。

**但存在 4 处 P1 断线 + 5 处 P2 缺线**，集中在"群组预算入口、失败/人工介入信号消费、事件载荷契约、Web 与 Flutter 功能不对等"：

| 级别 | 编号 | 问题一句话 |
| --- | --- | --- |
| P1 | F-01 | 群组创建表单没有接 `budget` 字段 → Web 建的群组没有四类硬上限（API 本身支持） |
| P1 | F-02 | 后端 `retry_blocked` / `budget_paused` 群组信号前端无消费 → 重试被闸门挡住、预算暂停时界面静默 |
| P1 | F-03 | `group.round_advanced / group.paused / group.task_completed`（编排器路径）载荷只有 `group_session_id`，前端按 `group_id` 取 → 群详情/进度不刷新 |
| P1 | F-04 | Web 端完全没有"会话订阅（subscriptions / inbox）"界面（API 与 WS 失效逻辑都在，Flutter 有对话框） |
| P2 | F-05 | 群组工作区创建后在 Web 不可改（`groupWorkspace` 未调用；Flutter 支持） |
| P2 | F-06 | 协作信号 `/sessions/{id}/signals` 在 Web 无任何展示（Flutter 诊断对话框有"协作信号"页签） |
| P2 | F-07 | `turn_verification` 事件前端未处理；dispatcher 里写了 8 个后端根本不发的事件名（契约漂移） |
| P2 | F-08 | 两个 UI 都没有"直接创建任务"入口（`createTask` 未被调用；Console 的 Create task 实为建会话/跳群组） |
| P2 | F-09 | 群组验收 `verdict` 只读展示、无人工裁决入口（设计如此，但没有人工兜底） |
| P3 | F-10~F-12 | 死代码/未消费的低风险事件/事件目录重复登记 |

---

## 1. 已接线且完整的部分（核对通过）

| 能力 | Web 入口 | 证据（文件） |
| --- | --- | --- |
| 群组创建：成员选 Agent、角色、目标、工作区、handoff(task/message)、max_rounds、auto_relay | `/groups` → CreateGroupDialog | `features/groups/CreateGroupDialog.tsx`（调用 `api.createGroup`） |
| 群组编辑：名称/目标/max_rounds/auto_relay + 成员分工 intents + 成员工具权限 policy（permissions/allow/deny/expires_at） | GroupDetail → EditGroupDialog | `EditGroupDialog.tsx`（`api.updateGroup` + `api.setMemberIntents` + `api.setMemberPolicy`） |
| 成员管理：加/移成员、发言顺序（speak-order） | MemberManagerDialog | `MemberManagerDialog.tsx`（`addGroupMember/removeGroupMember/reorderGroup`） |
| 人工传递线路 routes（source→target、header/footer 文本） | GroupRoutingDialog | `GroupRoutingDialog.tsx`（`api.updateGroup({routes})` → 后端 `set_group_routes`，发 `routes_updated` 事件并有 notice） |
| 运行控制：pause / resume / stop / archive / delete | GroupDetail 顶栏与菜单 | `GroupDetail.tsx::runControl` |
| 群组时间线 + 实时流式 + 成员状态栏 + 当前/下一发言者 | GroupTimeline / GroupMemberStatusRail / liveMap | `GroupTimeline.tsx`、`GroupMemberStatusRail.tsx` |
| 用户插话：safe（轮次边界排队）/ interrupt（立即打断）/ @点名 | GroupComposer | `GroupComposer.tsx`（`api.sendGroupMessage`，处理 `queued_interjection/duplicate/denied/interrupted` 回执） |
| 群组事件提示：interjection_*, relay_skipped, mention, mention_return, retry_backoff, retry_skipped, relay_waiting, routes_updated | dispatcher notice | `web/src/events/dispatcher.ts:94-125` |
| 验收结论展示（accepted/rejected + 原因 + verdict 分隔线） | GroupDetail 徽标 + GroupTimeline divider | `GroupDetail.tsx`、`group-utils.ts::isDivider/dividerTone` |
| 协作创建：成员、发起/协作方、relay/active、one_way/two_way、自定义边、max_deliveries、四类预算、objective | `/topology` → CollaborationDialog | `features/topology/CollaborationDialog.tsx` |
| 协作控制：pause / resume / stop / finish、节点 stop、布局持久化 | TopologyPage | `TopologyPage.tsx`（`api.pause/resume/stop/finishCollaboration`、`setSetting`） |
| 任务台：列表、预算快照/用量/turns/deliveries/budget-events、暂停/恢复/取消、预算审批（approve/reject）、execution-control + checkpoints、resumeTaskControl | `/tasks` → TasksPage | `features/tasks/TasksPage.tsx`、`TaskDetailPage.tsx` |
| 人工核验恢复：uncertain 投递列表 + effects + actions + resolve（accept/discard/requeue，带 force） | `/tasks` → RecoveryTab | `TasksPage.tsx:627-660`（`api.uncertainDeliveries/resolveDelivery/recoveryActions/recoveryEffects`） |
| 崩溃中断 turn 核验：pending 列表 + resolve | RecoveryTab | `useVerifications` + `api.resolveVerification` |
| 监督：supervisor 增删改、告警列表、摘要 digest、提问 | `/supervision` | `SupervisionPage.tsx`（`useSupervisors/useAllAlerts/useDigest/api.askSupervisor`） |
| 事件失效刷新：turn/tool/stream、message.*、group/task/collaboration/delivery/subscription/supervisor/verification、canvas/codegraph、harness index、budget/execution.* 等 | WS → dispatcher | `web/src/events/dispatcher.ts`（56 个 catalog kind 直接命中 + 前缀处理） |
| 断线重连：`resync` / `reconnected` 触发全量 invalidate，不依赖事件重放 | socket + dispatcher | `web/src/app/socket.ts`、`dispatcher.ts::invalidateAll` |

> 既有自动化覆盖：`web/e2e/groups.spec.ts`（S5：创建→接力→safe 插话→pause/resume→interrupt→mention→stop→delete；群组二：末位成员 `report_verdict` 验收通过）、`topology.spec.ts`（S6）、`tasks.spec.ts`（S7）、`supervision.spec.ts`。这些属于仓库既有 spec，**不在本轮 `qa/reports` 回归里**（本轮只重跑了 `qa-chat`、`qa-canvas`）。

---

## 2. 断线 / 缺线清单

### P1-1（F-01）群组创建未接线预算字段

- **现象**：后端 `POST /groups` 接受 `budget`（`api/schemas.py:146-157`），`create_group_v3` 将其透传给 `start_collaboration(budget=budget)` 并落到 Task 预算（`runtime/group_ops.py:182-192, 313-323`）；但 `CreateGroupDialog.tsx` 提交体只有 `name/objective/member_agent_ids/roles/workspace_path/max_rounds/handoff`，`EditGroupDialog.tsx` 也没有预算编辑。`features/groups/*.tsx` 中 `budget` 零出现。
- **影响**：从 Web UI 创建的群组**没有 `max_tokens / max_model_calls / max_tool_calls / max_wall_seconds` 硬上限**，只剩 `max_deliveries`（默认 20）、`max_rounds`、`retry_limit`。对照：拓扑页的 `CollaborationDialog` 是提供四个预算输入的——同一后端能力在两个入口不一致。
- **修复建议**：把 `CollaborationDialog.tsx` 的四个预算 `Field` 抽成共享组件，加到 `CreateGroupDialog`，提交体带 `budget: {max_tokens, max_model_calls, max_tool_calls, max_wall_seconds}`（留空则省略）。约 0.5 天。

### P1-2（F-02）`retry_blocked` / `budget_paused` 信号前端无消费

- **现象**：
  - `runtime/group_ops.py:1472` 发出 `group status="retry_blocked"`（存在未核验外部副作用时禁止自动重试，转人工），并直接 `return "blocked:..."`，**不写系统消息**；
  - `runtime/group_outcome.py::_notify_group_budget_paused` 发出 `group status="budget_paused"`，同样没有系统消息；
  - `web/src/events/dispatcher.ts:94-125` 的 `notices` 映射表只有 10 个 status：`interjection_queued / interjection_interrupt / interjection_deferred / relay_skipped / mention / mention_return / retry_backoff / retry_skipped / relay_waiting / routes_updated`——**不包含 `retry_blocked` 与 `budget_paused`**；Flutter 壳同样没有处理这两个 status。
- **影响**：群组因不确定副作用被挡在人工核验闸门、或因预算暂停时，群组页面只发生一次列表失效，用户看不到任何原因提示，也拿不到"去哪处理"的指引（需自己去 `/tasks` 的恢复页找 uncertain 投递）。这正是"信号到干预之间是断的"在前端的具体落点。
- **修复建议**：dispatcher `notices` 增两条映射（带 `reason` 与跳转提示：`retry_blocked → '存在未核验副作用，自动重试已暂停，请到任务恢复页处理'`；`budget_paused → '任务预算已触发暂停，待人工审批恢复'`），并把 notice 关联到 `groupId`（两条事件都带 `group_id`，可直接用）。约 0.5 天。

### P1-3（F-03）三个群组事件的载荷用 `group_session_id`，前端按 `group_id` 取

- **现象**：
  - 后端 `group_ops.py:494 / 505 / 515` 分别发 `group.round_advanced`、`group.paused`、`group.task_completed`，载荷只有 `group_session_id`（没有 `group_id`）；仅 `group_ops.py:1684` 的 `group.task_completed` 带 `group_id`；
  - `web/src/events/dispatcher.ts:360-368` 对这三个 kind 取 `asString(data.group_id)`，取不到就只做了 `handleGroupEvent` 里的 `invalidate(qk.groups)`（`:94-98`），**不会失效 `qk.group(groupId)` 与 `qk.groupProgress(groupId)`**。
- **影响**：编排器推进轮次（`round_advanced`）、编排器暂停（`group.paused`）、编排器任务终态（`task_completed`）这三条路径下，打开的群组详情页轮次/下一发言者/状态徽标不会即时刷新，靠后续 `relay/round_completed/verdict` 事件或手动刷新兜底；暂停终态场景下可能长时间显示旧状态。
- **修复建议**（二选一，推荐前者同时做）：① 后端三处 emit 补 `group_id=group.id`（一行级）；② 前端 `handleGroupEvent` 兼容 `data.group_session_id`——若只有 session id，则失效 `qk.groups` 并在当前选中群组上无条件失效详情/进度，或按已加载的 `groupSessions` 映射。约 0.25 天。

### P1-4（F-04）Web 端缺少"会话订阅（subscriptions / inbox）"整套 UI

- **现象**：后端 `api/routers/collab.py:55-84` 提供 6 个订阅/收件箱端点；`web/src/api/endpoints.ts:204-212` 定义了 6 个方法，`queries.ts:29` 定义了 `qk.subscriptions`，`dispatcher.ts:383-389` 还会在 `subscription / subscription_blocked` 事件上失效 `qk.subscriptions(sessionId)` 与 `qk.inbox(sessionId)`——但 `web/src` 里没有任何组件调用 `api.subscriptions / createSubscription / setSubscriptionEnabled / deleteSubscription / subscriptionStatus / subscriptionInbox`，也没有订阅对话框。**Flutter 壳有完整的 `ui/dialogs/subscription_dialog.dart`**（列/增/启停/删 + inbox + status）。
- **影响**：Web 用户无法创建或管理会话订阅（observe/wake、事件预设、限流），无法查看收件箱；WS 失效逻辑成为空转。若产品口径是"Web 为主 UI"，这是功能缺失而非小缺口。
- **修复建议**：在 Web 会话菜单/检查器接入订阅面板（可直接照搬 Flutter 对话框字段与 6 个 API 调用），或明确声明订阅管理仅桌面壳提供并在 Web 隐藏入口。约 1-1.5 天。

### P2-5（F-05）群组工作区创建后不可修改

- **现象**：`web/src/api/endpoints.ts:171` 定义了 `groupWorkspace`（`POST /groups/{id}/workspace`），但无任何组件调用；`EditGroupDialog.tsx` 没有工作区字段；Flutter `frontend/lib/core/api_client.dart:445` 有 `setGroupWorkspace` 并在 `groups_page.dart:153` 使用。
- **影响**：Web 创建的群组工作区只在创建时定一次；`handoff=task` 群组要换工作区只能重建群组或直调 API。后端 `set_group_workspace` 会同步下发成员会话（G2），能力是现成的。
- **修复建议**：GroupDetail → EditGroupDialog 增加"共享工作区"输入 + 调用 `api.groupWorkspace`。约 0.25 天。

### P2-6（F-06）协作信号（SignalHub）在 Web 无展示

- **现象**：`/sessions/{id}/signals` 与 `/sessions/{id}/context` 的 `signals` 字段在 Web 只有 `endpoints.ts:108`、`queries.ts:28`、`types.ts:355` 的声明，无组件消费（`useSessionSignals` 未实现）；Flutter `session_diagnostics_dialog.dart:141,481` 有"协作信号"页签、`inspector.dart:38` 也读 `signals`。
- **影响**：CollaborationSignalHub 的成员状态、age/stale 告警在 Web 不可见；也解释了为什么"信号没有消费者"——Web 端确实没有。
- **修复建议**：Inspector 增加"协作信号"小节（数据已在 `/sessions/{id}/context` 返回），或在拓扑页选中节点时展示 `api.sessionSignals(id)`。约 0.25-0.5 天。

### P2-7（F-07）`turn_verification` 事件未处理 + dispatcher 存在 8 个后端不发的事件名

- **现象**：
  - 后端 `application/services/session.py:495` 在人工处置后发 `turn_verification`（catalog 已登记），`dispatcher.ts` 无此 case；
  - `dispatcher.ts:390-394` 处理的是 `verification / verification_pending / verification_resolved`——**这三个 kind 不在 `events/catalog.py` 里，也没有任何 emit**（死代码）；
  - 同类死分支还有：`budget_blocked`、`budget_event`、`budget.warning`、`budget.exhausted`、`budget.grant_approved`、`budget.grant_rejected`、`progress.updated`、`progress.stalled`、`progress.advanced`、`supervisor.budget_request.created`、`session_restored`、`model_created/updated/deleted`。后端实际走的是 `execution.paused_budget / execution.checkpoint.created / execution.recovering / execution.resumed / task / supervisor_alert` 等，这些 dispatcher 已覆盖。
  - 另：`useVerifications()`（`queries.ts:413`）没有 `refetchInterval`，所以崩溃恢复产生的待核验项只能靠重新打开任务页。
- **影响**：① 多标签页或他人处置后，本页"待核验"计数不刷新（单页内 UI 自己调用后会手动 invalidate，所以可感知度低）；② 契约漂移让后续维护者误以为这些事件存在。
- **修复建议**：dispatcher 把 `verification*` 三个 case 改成 `turn_verification`，删除不存在的 kind；`useVerifications` 补 10s 轮询或依赖 `task`/`runtime` 事件失效。约 0.25 天。

### P2-8（F-08）无"手动创建任务"入口

- **现象**：`api.createTask`（`endpoints.ts:218`）在 Web 与 Flutter 都未被调用；Console 的 `CreateTaskDock.tsx` 名为"创建任务"，实际是 `openDialog('new-session', …)` 建会话或 `navigate('/groups')`。任务只能由 `handoff=task` 的群组或协作创建时产生（或直调 `POST /tasks`）。
- **影响**：若产品预期"Task 是一等公民、可由用户直接创建"，这是缺线；若预期"任务只由群组/协作派生"，则应收敛文案（避免"Create task"名不副实）。
- **修复建议**：先确认产品口径；需要的话给 Console 加一个直接建任务表单（`title/goal/session_ids/budget/acceptance`，API 已具备）。约 0.5 天。

### P2-9（F-09）群组验收结论只读，无人工裁决 / 兜底入口

- **现象**：`verdict` 由末位成员通过 `report_verdict` 工具提交（`execution_pipeline.py:246-251` → `group_ops.record_group_verdict`），Web（GroupDetail 徽标）与 Flutter（`groups_page.dart:560-576`，注释明写"只读展示，不提供人工按钮"）都只展示。没有"人工判定通过/驳回"的接口与按钮；如果末位成员始终不调用 `report_verdict`，任务模式下群组不会以 accepted 收敛，用户只能停组或发消息催。
- **影响**：不是接线 bug（前后端一致），但意味着协作收敛在 UI 侧没有人工兜底。与"协作语义三件事"中的收敛判定直接相关。
- **修复建议**：待语义拍板后，如选择"人工可裁决"，加 `POST /groups/{id}/verdict`（user）+ UI 按钮；否则在群组头部把"待验收"状态与依赖条件写清楚（如"等待末位成员提交验收结论"）。

### P3（F-10~F-12）低风险项

- **F-10 未使用的 API / 钩子**：`groupSessions` + `useGroupSessions`（`queries.ts:350`，定义了 `['group-sessions', id]` 键但无组件挂载，`dispatcher.ts:365` 还在失效它）；`startGroup`（创建即 `active`，`POST /groups/{id}/start` 仅残余/兼容）；`cancelContext`；`supervisorForSession`；`sendConversationMessage`；`messageDeliveries`（被 `messageDetail` 覆盖）。建议清理或标注保留原因。
- **F-11 未消费的非关键事件**（8 个）：`session_connection`、`session_permission_granted/revoked`（多标签页下权限对话框不自动刷新，低）、`turn_verification`（见 F-07）、`message_added`、`tool_effect`、`codex_approval`（审批决定已由 `on_codex_approval` 写成系统 note 落库，会随消息刷新出现，无需独立 UI）、`adapter_retry`（重试无提示，低）。
- **F-12 事件目录重复登记**：`events/catalog.py` 中 `group.task_completed` 在 148 与 184 行、`group.paused` 与 `group.round_advanced` 在 180-184 行重复 `_spec`；`CATALOG` dict 会去重所以运行无影响，但 `_SPECS` 长度虚高（66 vs 63），建议去重。
- **F-13 `retry_limit` 不可配置**：实体默认 5（`domain/entities.py:398`），DB 迁移默认 1（`migrations.py:855`），`GroupCreatePayload / GroupUpdatePayload` 均无此字段，Web/Flutter 都改不了；目前 Web 建组走实体默认 5。建议把 `retry_limit` 放进 `GroupCreatePayload/GroupUpdatePayload` 并在编辑框暴露（与失败策略拍板一并做）。

---

## 3. 对"协作评估"的核对与修正（读源码后的准确版）

| 评估中的说法 | 源码事实 | 修正建议 |
| --- | --- | --- |
| "relay 遇到 failed/interrupted/cancelled/uncertain 一律不接力——安全，但协作链静默停止，没有补偿/降级/重分配，也没有主动通知发起者" | 对**群组**不准确：`group_ops.py:1408 on_group_turn_failed`（G5）会对失败轮次**原地重试同一发言者**，指数退避 2s→30s（`RETRY_BACKOFF_BASE_S=2.0`，上限 30s），上限 `retry_limit`（实体默认 5），并写系统消息"第 N/M 次重试"；额度耗尽终止整组（`status=stopped`、`reason=retry_exhausted`、task=failed）+ 时间线系统消息"停止接力，请人工处理"。重试前还会过不确定副作用闸门（`retry_blocked`）。**但**：① 普通协作（非群组）没有重试，`skipped:no_group`；② 没有补偿/降级/改派给其他成员；③ 没有点对点通知发起者，只有事件 + 群时间线。 | 把"静默停止"改为"群组有原地重试+耗尽终止，缺的是降级/改派/发起者通知，以及普通协作无重试" |
| "`group_outcome` 是结果裁决，不是过程收敛" | `runtime/group_outcome.py` 是失败终态通知（把异常交给 `on_group_turn_failed` 决定重试/终止/跳过），不是结果裁决；验收结论在 `group_ops.record_group_verdict`（`report_verdict` 工具提交）。 | 术语更正：`group_outcome` = 失败收敛钩子；`verdict` = 目标验收 |
| "协作级没有目标达成判定" | 成立：`CollaborationPayload.stop_condition` 只在 `schemas.py:142 → collaboration.py:182 → collaboration_ops.py:88` 落库并拷进 task 的 `acceptance`，**运行期没有任何代码读取它**。`verdict` 只在 `handoff=task` 的群组里由末位 Agent 主动调用 `report_verdict` 产生，且前端只读。 | 保持不变；可补"stop_condition 仅存储未生效"的代码证据 |
| "前端 groups spec 是既有 e2e、不在本轮 qa 回归里" | 成立：`web/e2e/groups.spec.ts`（S5，178 行）确实覆盖创建/接力/safe 插话/暂停恢复/打断/@点名/验收/停止/删除，但本轮 `qa/reports/回归报告.md` 只跑了 `qa-chat`、`qa-canvas` 两个 spec。 | 保持不变；建议下一轮 `qa/run-all.ps1` 把 S5/S6/S7 纳入或作为前置套件跑 |
| "SignalHub 信号无消费者" | 部分成立：Flutter 壳 `session_diagnostics_dialog.dart` 消费 `/sessions/{id}/signals`；**Web 端无消费者**。Supervisor 冻结只读属实。 | 修正为"Flutter 有只读诊断消费；Web 无；无任何自动干预消费者" |
| "active 模式有 send_message，但没有任务分配/协商/仲裁协议" | 成立；补充：群组有 `group_routes`（人工传递线路）与 `group_member_policy`（工具权限）/`member_intents`（分工），但是静态人工配置。 | 保持 |
| "一张图只能选 relay 或 active 一种模式" | 成立（`start_collaboration(mode=...)` 二选一）。 | 保持 |

---

## 4. Flutter 壳 vs Web SPA 接线对照（协作相关）

| 能力 | Web SPA | Flutter 壳 |
| --- | --- | --- |
| 群组创建/编辑/成员/线路/分工/权限 | ✅ | ✅（基础） |
| 群组插话 safe/interrupt + @点名 | ✅ | ✅ |
| 群组创建时设置四类预算 | ❌（F-01） | ❌ |
| 群组工作区创建后修改 | ❌（F-05） | ✅ `setGroupWorkspace` |
| 会话订阅 / inbox 管理 | ❌（F-04） | ✅ `subscription_dialog.dart` |
| 协作信号（SignalHub）诊断展示 | ❌（F-06，`context.signals` 未用） | ✅ 诊断对话框"协作信号"页签 |
| 拓扑协作创建/边/控制/预算 | ✅ | ✅（collaboration_dialog / topology_page） |
| 任务台 / 预算审批 / 检查点 | ✅ | ✅ |
| uncertain 投递恢复 / 待核验 | ✅ RecoveryTab | ✅ tasks_page |
| 监督（告警/摘要/提问） | ✅ | ✅ |
| 群组验收 verdict | 只读展示 | 只读展示（注释明确不提供人工按钮） |

**结论**：Web 与 Flutter 各有缺口，二者互补；若以 Web 为主界面，需补 F-01/F-04/F-05/F-06；若以 Flutter 为主，需补预算入口（F-01）与失败信号提示（F-02/F-03）。

---

## 5. 建议修复顺序（按投入产出）

1. **F-03**：后端 3 处 group 事件补 `group_id`（`group_ops.py:494,505,515`）——1 行级，立刻消除群详情不刷新；同时 F-12 catalog 去重。
2. **F-02**：dispatcher `notices` 加 `retry_blocked`、`budget_paused` 两条 + 指引文案——失败/人工介入信号闭环（与协作语义无关，可先做）。
3. **F-01**：抽共享预算字段组件，接到 `CreateGroupDialog`——让 Web 建群组具备四类硬上限，与"预算"卖点对齐。
4. **F-07**：dispatcher 修正 `turn_verification` + 清理 8 个死 kind；`useVerifications` 加轮询。
5. **F-05 / F-06**：EditGroupDialog 加工作区；Inspector 加协作信号小节。
6. **F-04**：Web 订阅面板（或明确声明仅桌面壳提供）。
7. **F-08 / F-09 / F-13**：随"协作语义三件事"拍板一起定（任务创建入口、人工裁决、retry_limit）。

---

## 附录 A：Web 端定义了但 UI 未引用的 43 个 API 方法（核对清单）

`shutdown, fsRoots, sessionMessages, sessionPending, sessionSignals, sendConversationMessage, messageDeliveries, groupWorkspace, startGroup, createSubscription, setSubscriptionEnabled, deleteSubscription, subscriptionStatus, subscriptionInbox, createTask, cancelContext, supervisorForSession, memorySpace, archiveMemorySpace, memoryEntry, searchMemory, pruneMemoryGrants, inheritMemory, addMemoryMember, removeMemoryMember, updateMemorySettings, importMemoryArchive, purgeMemoryArchive, model, ensureCodexModel, ensureWebModel, agent, createWebAccount, webAccountBusy, codexLoginWait, codexLogout, harnessBudget, harnessUsage, updateGuardSettings, harnessSettings, setHarnessSetting, createBudgetRequest, executionPolicy`

说明：其中一批属于"被另一接口覆盖/对话框内部自取"（如 `memoryEntry/memorySpace` 由列表数据渲染，`harnessBudget/harnessUsage` 被 `taskBudget/taskUsage` 取代，`createBudgetRequest` 由监督/系统侧发起），**真正构成功能缺口的已在 F-01~F-09 单列**；其余为可清理项。

## 附录 B：事件对照结果

- catalog 登记种类（去重）：63；Web dispatcher 直接命中 56，前缀命中 `group.*` / `message.*`。
- 后端发而 Web 未处理（8）：`session_connection`、`session_permission_granted`、`session_permission_revoked`、`turn_verification`、`message_added`、`tool_effect`、`codex_approval`、`adapter_retry`。
- Web 处理而后端从不发（死分支）：`verification`、`verification_pending`、`verification_resolved`、`budget_blocked`、`budget_event`、`budget.warning`、`budget.exhausted`、`budget.grant_approved`、`budget.grant_rejected`、`progress.updated/stalled/advanced`、`supervisor.budget_request.created`、`session_restored`、`model_created/updated/deleted`。
---

## 2026-12-22 补线与 API Agent 范围收口

- 范围约束：前端只管理 API 创建的 Agent（`adapter_type=pydantic_ai`）；Codex/Web 创建入口按用户要求不做，旧 Codex/Web 数据仍保留在库中但不在设置列表编辑。
- 已修复：`POST /groups` V3 嵌套响应解包（`unwrapCreatedGroup`），创建群组不再跳 `/groups/undefined`；成员徽标统一为 speaker。
- API Agent：设置对话框支持角色预设、API 类型徽标、默认权限与 `memory_scope`，创建时显式 `adapter_type=pydantic_ai`；后端对非 `worker` 的 API Agent 注入角色 instructions。
- 任务入口：Console 的 API Agent 页签真正调用 `createSession + createTask` 并跳任务详情；任务页头部新增「新建任务」对话框（可绑定 owner 会话）。
- 记忆页：补齐归档空间、继承/迁移、workgroup 成员管理、`auto_record` 设置、归档导入/清理、全局搜索、过期授权清理；修正授权模式为后端 `once/timed/persistent`（并支持 `ttl_seconds`）。
- 运行时：Guard 策略可编辑保存；移除前端不存在的 `executionPolicy` 调用；会话订阅面板展示整体状态与计数；修复预算申请创建字段与人工批准 `approved_budget` 落库/任务归属校验。
- 文档：`PRODUCT.md`、`PLANNING-APPROVAL.md` 与 `USER-GUIDE.md` 已同步 Phase 1b scope 生效、API Agent 角色/权限、任务与记忆页新入口。


## 2026-12-22 审计回归修复补记

- 预算审批：`decide_grant` 改为单事务 pending-only CAS，账户扩容与 grant 决定原子提交；重复审批/已批改拒返回无变更并报错；批准预算仅允许账户已有维度且必须为有限正数；申请 `reason`/`evidence_refs` 落库；前端审批按钮 busy 防重。
- Guard：后端强制 threshold（1–1000）/window（1–86400）为正整数并拒绝未知键；运行时对遗留 0 值 clamp 到 1；前端非法输入禁用保存；文案明确 `repeat_window` 单位为秒。
- 记忆：前端改读 `status`/`archived_at` 判断归档；继承接口拒绝归档目标；新增 `GET /memory/archives/import-targets` 作为归档导入目标唯一来源（未删除会话 + Agent），前端导入下拉改用该接口。
- 订阅：`subscription`/`subscription_blocked` 事件同步失效 `subscription-status`，状态查询增加 10s 轮询。
- 控制台：右侧可用 Agent 列表与下拉统一过滤 `pydantic_ai`；新建任务缓存失效改 `['tasks']` 前缀。
- Agent 配置：移除无运行时消费者的 `memory_scope` 界面选项（后端字段保留兼容）。
- 回归：新增 `tests/test_audit_regressions_20261222.py`、预算 CAS 用例、归档目标/导入白名单用例、前端 Guard 解析/订阅失效/记忆归档用例。
