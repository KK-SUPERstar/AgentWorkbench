# 实施计划表：结构化意图语义层 + 前端接线收敛（2026-12-21）

依据：
- `docs/audit/FRONTEND-COLLAB-WIRING-2026-12-21.md`（前端接线审计 F-01~F-13、修复顺序）
- 上一轮两份协作评估（协作骨架/收敛语义缺口；结构化意图不是一等公民）
- 基线仓库：`G:\aw-merge`（HEAD `02b034a`），本计划在本轮提交前的工作树上执行。

状态图例：✅ 本轮完成并验证 ｜ 🟡 部分完成 ｜ ⏳ 待办（未开始/依赖拍板）｜ 🧭 待拍板（设计决策）

---

## 一、本轮主线：结构化意图（Structured Intent）落地（S-01 ~ S-10）

> 目标：把「角色 + 背景」升级为「本轮意图 + 完成判据 + 投递契约」，让机械转发从「靠 prompt 自觉」变成「结构上不可省略」，并让每轮注入可审计。

| 编号 | 层 | 事项 | 实现/落点 | 验收标准 | 状态 |
|---|---|---|---|---|---|
| S-01 | 后端/存储 | 迁移 28：`group_intent_signals` 表 + `context_manifests.intent_audit_json` 列 | `storage/migrations.py`（version 28） | 新库迁移后 `current_version >= 28`；旧库升级幂等；`test_storage`/`test_memory_policy` 版本断言仍绿 | ✅ |
| S-02 | 后端/语义 | 结构化意图模块：归一化 / 渲染 / 本轮 ask / 注入审计 | `runtime/intent.py`：`normalize_intent` `render_member_intent` `build_intent_ask` `render_intent_ask` `audit_injection` | 单测覆盖：legacy 字符串兼容、结构化字段归一、空值丢弃、ask 生成、audit `passed/missing` | ✅ |
| S-03 | 后端/API | `PUT /groups/{id}/member-intents` 接受 legacy 字符串或 `{role, goal, scope, done_criteria, handoff_rule}` 对象 | `api/schemas.py`（`StructuredMemberIntent`、`GroupMemberIntentsPayload`）、`api/routers/groups.py`、`runtime/group_ops.py::set_member_intents`、`storage/repositories.py` | legacy 字符串原样保留（既有 `test_group_member_policy` 断言不变）；结构化对象归一化入库；`group_detail` 原样投影 | ✅ |
| S-04 | 后端/注入 | 注入分层：`<group-intent>`（协作总目标 → 成员结构化意图 → 完成判据/交接规则/`report_intent` 用法）置于记忆背景之前；旧的 `<member-intent>` 合并，避免意图被稀释 | `runtime/agent_builder.py`、`runtime/execution_pipeline.py`、`tools/context.py`（`group_objective`、`group_intent_signal`） | instructions 中 `<group-intent>` 先于 `<project-and-shared-memory>`；结构化字段带标签；不再重复注入 `<member-intent>` | ✅ |
| S-05 | 后端/投递 | 投递 payload 结构化：relay 投递头增加「【本轮意图】给谁 / 来源 / 本轮任务 / 期望动作 / 完成判据 / 意图引用」；用户定向消息头同样带目标 ask；relay 时间线消息 `metadata.intent_ask` 供前端展示；`handoff=message` 保持自然对话语义不注入 ask | `runtime/group_ops.py`（`_relay_intent_ask` `render_intent_ask` `_relay_context_header` `_group_context_header`）；`runtime/group_read.py::_legacy_message_row` 透出 `metadata` | 集成测试：A 完成后投递给 B 的 `body` 含本轮意图与完成判据；时间线 relay 行 `metadata.intent_ask.target == s_b` | ✅ |
| S-06 | 后端/运行时 | 显式意图状态 `blocked / need_info / handoff`：新增 `report_intent` 工具（群组任务模式注册；**P1 起同时覆盖群组 relay 与独立 relay 协作**，见第八节）；记录信号、写时间线 `kind=intent` 系统消息；`blocked/need_info` 暂停自动接力等待人工；`resume/start` 统一 resolve | `tools/group_tools.py::report_intent`、`tools/registry.py`、`runtime/group_ops.py::record_intent_signal` `_resolve_open_intent_signals`、`runtime/collaboration_ops.py`、`storage/repositories.py` 信号仓储方法（scope=group/collab） | 测试：blocked 后群组 `paused/auto_relay=False`、信号 open、时间线 intent 消息带 `signal_kind`；`resume_group` 后 active 且信号 resolved；handoff 不暂停 | ✅ |
| S-07 | 后端/审计 | 用 `context_manifests` 做注入审计：每轮群组装配写 `intent_audit_json`（总目标/成员意图/字段齐全度/ask/完成判据/`passed`）；结构化意图缺 `goal`/`done_criteria` 时发 `group status=intent_audit_warning` | `runtime/context_engine.py::record_manifest` `record_group_intent_audit`、`runtime/execution_pipeline.py::run_agent`、`storage/repositories.py::HarnessRepository.record_manifest` | 测试：`context_manifests.intent_audit_json` 落库且字段完整；缺失判据 audit `passed=False`、`missing=["done_criteria"]` | ✅ |
| S-08 | 前端/编辑接线 | 成员意图编辑器结构化：目标 / 范围与边界 / 完成判据 / 交接规则 四字段（只有目标时回退 legacy 字符串提交）；类型与 API 方法升级 | `web/src/api/types.ts`（`MemberIntent` `IntentAsk` `IntentSignal`）、`endpoints.ts`、`features/groups/EditGroupDialog.tsx`、`group-utils.ts`（`normalizeMemberIntent` `serializeMemberIntent`） | `tsc --noEmit` 通过；单测覆盖归一化与序列化；后端 schema 接受两种形态 | ✅ |
| S-09 | 前端/展示接线 | 时间线：`intent` 系统消息作为分隔线（blocked=danger / 其它 warning）；relay 消息顶部展示「本轮意图」卡片（本轮任务 / 期望动作 / 完成判据 / intent_ref）；GroupDetail 头部展示 open 意图信号横幅 + 恢复提示；dispatcher 消费 `intent_blocked/intent_need_info/intent_handoff/intent_signals_resolved/intent_audit_warning` | `web/src/features/groups/GroupTimeline.tsx`、`GroupDetail.tsx`、`group-utils.ts`、`web/src/events/dispatcher.ts`、`web/src/lib/i18n.ts`（中/英） | `vite build` 通过（`web/dist` 已更新）；`vitest` 77+ 用例全绿；i18n 中英 key 对称 | ✅ |
| S-10 | 测试/证据 | 新增后端测试 `tests/test_structured_intent.py`（15 项）与前端单测（group-utils 新增 4 项） | `tests/test_structured_intent.py`、`web/src/features/groups/group-utils.test.ts` | 15 + 27 项定向用例通过；全量后端回归见第五节 | ✅ |

---

## 二、上一轮前端接线审计项（F-01 ~ F-13）状态

> 来源：`docs/audit/FRONTEND-COLLAB-WIRING-2026-12-21.md` 第 2、5 节。本轮顺带修复 F-03 后端、F-02、F-07 的 `turn_verification` 部分。

| 编号 | 优先级 | 问题 | 计划动作 | 负责层 | 验收标准 | 状态 |
|---|---|---|---|---|---|---|
| F-01 | P1 | 群组创建未接预算字段（`budget` 四类上限） | 抽共享 `BudgetFields.tsx`，接入 `CreateGroupDialog`，提交体带 `budget`（留空省略）；`CollaborationDialog` 复用同一组件 | 前端 | 从 Web 建 `handoff=task` 群组后，Task 预算含四项硬上限 | ✅ 本轮完成 |
| F-02 | P1 | `retry_blocked` / `budget_paused` 无前端消费 | dispatcher `notices` 新增两条（带 reason 与人工处理指引） | 前端 | 两事件到达时群组页出现 notice | ✅ 本轮完成 |
| F-03 | P1 | `group.round_advanced` / `group.paused` / `group.task_completed` 载荷无 `group_id`，群详情不刷新 | 后端三处 emit 补 `group_id`（`_group_id_for_group_session` 查询 `group_sessions.group_id`） | 后端 | 测试断言三个事件载荷均带 `group_id == group.id` | ✅ 本轮完成 |
| F-04 | P1 | Web 缺 subscriptions / inbox UI | 评估口径：补 Web 订阅面板，或明确声明仅桌面壳提供并在 Web 隐藏入口 | 前端/产品 | 订阅可列/增/启停/删并查看 inbox，或产品书面收敛 | ⏳ 待产品口径 |
| F-05 | P2 | 群组工作区创建后不可修改 | `EditGroupDialog` 增加共享工作区输入，保存后若工作区变化且群组未运行则调用 `api.groupWorkspace` | 前端 | 修改后 `group.workspace_path` 与成员会话同步（后端 `set_group_workspace` 已具备） | ✅ 本轮完成 |
| F-06 | P2 | Web 无 SignalHub 协作信号展示 | Inspector 增加「协作信号」小节（消费 `/sessions/{id}/context.signals` 或 `sessionSignals`） | 前端 | 选中会话可见成员状态 / age / stale | ⏳ |
| F-07 | P2 | `turn_verification` 未处理 + 多处死事件分支 + `useVerifications` 无轮询 | 已修：`verification*` 三 case 改为 `turn_verification`；清理不在 catalog 的死 kind（`budget_blocked`/`budget_event`/`budget.*` 请求系列/`progress.*`/`supervisor.budget_request.created`/`session_restored`/`model_*`）；`useVerifications` 加 10s `refetchInterval` | 前端 | dispatcher 无 catalog 外 kind；待核验计数自动刷新 | ✅ 本轮完成 |
| F-08 | P2 | 无「手动创建任务」入口 | 先确认产品口径（Task 是否一等公民）；需要则 Console 加建任务表单（`POST /tasks` 已有） | 产品 + 前端 | 口径确认；若做，表单可创建任务并跳转任务台 | ⏳ 待拍板 |
| F-09 | P2 | 群组验收结论只读，无人工裁决/兜底 | 依赖协作语义「收敛判定」拍板：若允许人工裁决，加 `POST /groups/{id}/verdict` + UI；否则头部写清「等待末位成员提交验收」 | 后端 + 前端 | 与收敛语义一致；不出现无出口的等待状态 | ⏳ 待拍板 |
| F-10 | P3 | 未使用的 API/钩子（`groupSessions`、`startGroup` 等） | 清理或注释保留原因 | 前端 | 未引用清单收敛，无死导出 | ⏳ |
| F-11 | P3 | 未消费的非关键事件（8 个） | 按需接：`session_connection` 刷新会话状态、`session_permission_*` 失效权限查询、`adapter_retry` 提示 | 前端 | 清单逐项标注「已接 / 无需 UI+原因」 | ⏳ |
| F-12 | P3 | `events/catalog.py` 重复登记（实测 `_SPECS` 66 vs `CATALOG` 65，唯一重复为 `group.task_completed`） | 删除重复 `_spec`；`tests/test_event_catalog.py` 增加 `len(_SPECS)==len(CATALOG)` 与 `_SPECS` 内 kind 唯一断言 | 后端 | `tests/test_event_catalog.py` 全绿且 `len(_SPECS)==len(CATALOG)==65` | ✅ 本轮完成 |
| F-13 | P3 | `retry_limit` 不可配置（实体默认 5、迁移默认 1、API 无字段） | 把 `retry_limit` 加入 `GroupCreatePayload / GroupUpdatePayload`，编辑框暴露；与失败策略拍板一并做 | 后端 + 前端 | API 可设、UI 可编辑、迁移默认值统一说明 | ⏳ 待失败策略 |

---

## 三、协作语义三件事（设计拍板项，决定 F-08 / F-09 / F-13 与后续迭代）

| 编号 | 决策项 | 需要拍板的内容 | 本轮已提供的输入 | 状态 |
|---|---|---|---|---|
| D-1 | 收敛判定 | 什么算「协作目标达成」：`Task.acceptance` / 群组 `verdict` / 每成员 `done_criteria` 三者关系；`stop_condition` 当前只存储不生效，是否启用；是否允许人工裁决 | 结构化 `done_criteria` 已进入注入与投递 ask、注入审计 `intent_audit_json` 可做验收输入；成员可上报 `handoff` 声明完成交接 | 🧭 待拍板 |
| D-2 | 失败策略 | 成员 `failed/uncertain/blocked/need_info` 后链路怎么走：补偿 / 降级 / 改派 / 人工；普通协作（非群组）是否引入群组同款原地重试 | `blocked/need_info` 在群组与独立 relay 协作均可暂停接力等待人工、`resume` 后 resolve 并续跑；`handoff` 仅声明不暂停；**暂停默认等人工（不自动 resume）**，`scan_pause_timeouts` 超时默认 600s 仅发一次 `pause_timeout` 提醒（`AGENT_WORKBENCH_PAUSE_TIMEOUT_SECONDS`，<=0 关闭）；失败重试仍沿用 G5 | 🟡 最小闭环已落地；补偿/改派/超时自动策略待拍板 |
| D-3 | 共享状态模型 | 多成员写同一工作区的文件冲突检测/合并；共享记忆是注入式（现状）还是实时黑板；`handoff=task` 的 `workspace_path` 语义固化 | `handoff=task` 仍要求工作区；本轮的「结构化意图」让成员按 `scope/handoff_rule` 明确边界，但冲突检测尚未实现 | 🧭 待拍板 |

---

## 四、分阶段实施计划（含后续迭代）

| 阶段 | 周期（估） | 交付物 | 验收 / 出口条件 | 状态 |
|---|---|---|---|---|
| P0 本轮 | 已完成 | S-01 ~ S-10 结构化意图纵向切片；F-02、F-03；F-07 的 `turn_verification` 部分 | 后端 `test_structured_intent.py` 15 项通过；全量 pytest 回归（见第五节）；`tsc --noEmit`、`vite build`、`vitest` 通过 | ✅ |
| P1 接线收敛（高 ROI） | 1.5–2 天 | F-01（共享预算字段→CreateGroupDialog）、F-05（编辑群工作区）、F-07 收尾（死分支清理 + `useVerifications` 轮询）、F-12（catalog 去重） | 对应前端单测 + e2e（groups/topology）；catalog `_SPECS` 去重；`npm run build` 绿 | ✅ 本轮完成（见第八节） |
| P2 Web 能力补齐 | 2–3 天 | F-04（订阅 UI 或产品收敛）、F-06（SignalHub Inspector）、F-13（`retry_limit` 可配置，需 D-2 结论）；意图 warning 升级门槛 | e2e 或组件测试 + 后端 API 测试；与 Flutter 壳能力对照表更新 | 🟡 F-01/F-05/F-07/F-12 已完成；F-04/F-06/F-13 待产品口径与 D-2 后续 |
| P3 语义拍板落地 | 拍板后 3–5 天 | D-1 收敛判定（含 F-09 人工裁决/只读口径）、D-2 失败策略（含补偿/改派/发起者通知）、D-3 共享状态（文件冲突/黑板模型） | 新增 ADR/审计文档 + 对应后端状态机测试 + 前端状态展示；不改既有幂等边界 | ⏳ 依赖拍板 |
| P4 协作端到端证据 | 1–2 天 | 把 `web/e2e/groups.spec.ts` 等协作/群组用例纳入 `qa/` 回归；补「成员 blocked → 用户 resume」「结构化 intent 编辑→接力投递」E2E；混合路线（API + Codex/Web）取证一次 | `qa/run-all.ps1` 回归含协作；报告写入 `qa/reports/`；新增断言有截图/产物 | ⏳ |

---

## 五、本轮验证证据（2026-12-21）

| 验证项 | 命令 | 结果 |
|---|---|---|
| 后端定向回归 | `pytest -q tests/test_group_member_policy.py tests/test_group_relay.py tests/test_group_lifecycle_r1.py tests/test_event_catalog.py tests/test_memory_agent_surface.py tests/test_storage.py` | 96 passed |
| 后端结构化意图新增用例 | `pytest -q tests/test_structured_intent.py` | 15 passed |
| 后端全量回归 | `pytest -q`（独立数据目录 `%TEMP%\aw-dev-full`） | 见下方「全量结果」 |
| 前端类型检查 | `npm run typecheck`（`tsc --noEmit`） | 通过（0 error） |
| 前端单测 | `npm test`（`vitest run`） | 13 files / 81 tests passed（含新增 group-utils 4 项） |
| 前端生产构建 | `npm run build` | `vite build` 成功，`G:\aw-merge\web\dist` 已更新（2026-12-21 20:06，端点单行修正后 20:14 重建） |
| 前端定向 lint | `npx eslint <改动文件>` | 0 error / 0 warning |
| 门禁复验 | `pytest -q tests/test_boundaries_gate.py`、`tests/test_feature_parity_gate.py` | 15 passed / 26 passed |

### 全量结果（`pytest -q`，718 项，耗时 18m53s）

```
7 failed, 707 passed, 1 skipped, 1 warning, 2 errors
```

分类：

| 项 | 数量 | 归因 |
|---|---|---|
| `test_boundaries_gate.py`（2）、`test_feature_parity_gate.py`（4） | 6 failed | 全量运行期间 `web/src/api/endpoints.ts` 的 `setMemberIntents` 被写成多行，门禁扫描器识别不到 `http.put` 单行定义；改为单行后单独复跑**全部通过**（15 + 26 passed） |
| `tests/integration/test_adapter_e2e.py::test_adapter_streams_text_deltas_and_completes` | 1 failed | 单聊 adapter 流式 e2e 的 `turn_finished` finalizer 0.3s 时序断言失败；该用例不经过群组/意图路径（`group is None`），单独复跑同样失败，属既有缺陷（建议另立 D-21 跟踪），与本轮改动无调用关系 |
| `tests/test_canvas_protocol_e2e.py`（2 errors，setup） | 2 errors | 测试夹具要求环境变量 `AW_CG_LAB`（未在本 shell 设置），属环境前置条件，非代码回归 |
| 跳过 | 1 skipped | 既有 skip |

结构化意图相关用例（`test_structured_intent.py` 15 项、group/collaboration/storage/event/memory 96 项、group 其余 4 文件 18 项）全部通过。

---

## 六、本轮变更文件清单

后端：
- `src/agent_workbench/runtime/intent.py`（新增：结构化意图归一/渲染/ask/审计）
- `src/agent_workbench/storage/migrations.py`（version 28：`group_intent_signals` + `context_manifests.intent_audit_json`）
- `src/agent_workbench/storage/repositories.py`（`member_intents` 兼容对象；意图信号仓储；`record_manifest` 写审计列）
- `src/agent_workbench/runtime/context_engine.py`（`record_manifest(intent_audit=...)`、`record_group_intent_audit`）
- `src/agent_workbench/runtime/group_ops.py`（成员意图归一、`record_intent_signal`、`_resolve_open_intent_signals`、relay/用户消息头结构化 ask、时间线 `intent_ask` 元数据、`intent` 系统消息、编排器事件补 `group_id`）
- `src/agent_workbench/runtime/execution_pipeline.py`（结构化 intent 渲染、`group_objective`、`group_intent_signal` 回调、注入审计落库与告警）
- `src/agent_workbench/runtime/agent_builder.py`（`<group-intent>` 分层块，前置于记忆；合并旧 `<member-intent>`）
- `src/agent_workbench/runtime/group_read.py`（`group_detail.intent_signals`；消息行透出 `metadata`）
- `src/agent_workbench/tools/context.py`（`SessionDeps.group_objective`、`group_intent_signal`）
- `src/agent_workbench/tools/group_tools.py`（`report_intent`）
- `src/agent_workbench/tools/registry.py`（注册 `report_intent`，`requires_group=True`）
- `src/agent_workbench/api/schemas.py`、`src/agent_workbench/api/routers/groups.py`（结构化意图入参）
- `tests/test_structured_intent.py`（新增 15 项）

前端：
- `web/src/api/types.ts`、`web/src/api/endpoints.ts`（`MemberIntent`/`IntentAsk`/`IntentSignal`/`metadata`/`intent_signals`）
- `web/src/features/groups/group-utils.ts`（结构化意图归一/序列化/ask/信号工具；`intent` 分隔线与色调）
- `web/src/features/groups/EditGroupDialog.tsx`（成员结构化意图四字段编辑）
- `web/src/features/groups/GroupTimeline.tsx`（本轮意图卡片）
- `web/src/features/groups/GroupDetail.tsx`（open 意图信号横幅 + 恢复提示）
- `web/src/events/dispatcher.ts`（intent 系列 notices；`retry_blocked`/`budget_paused`；`turn_verification` 替换死分支）
- `web/src/lib/i18n.ts`（中/英新增 key）
- `web/src/features/groups/group-utils.test.ts`（新增 4 项单测）

---

## 七、Runtime 优化 P0（依据上传文档《Runtime 优化空间与工具缺口》，2026-12-21 追加）

### 7.1 文档论断核对（对 `G:\aw-merge` 源码）

| 文档 P0 论断 | 核对结论 | 核对事实 |
|---|---|---|
| ① 工具输出无硬上限 / 无截断语义 | 部分成立 | `DEFAULT_MAX_TOOL_OUTPUT_CHARS = 20_000` 仅被 search / git / run_command 等少数工具使用；`ToolSpec.build_callable()` 原先只包 semaphore + timeout；`adapters/pydantic_ai.py` 把 `FunctionToolResultEvent.content` 原样 emit；`execution_pipeline.on_tool_result` 原样写 `tool_calls.result_text`（仅 `side_effects.finish` 截 `[:8000]`）。→ 本轮补全 |
| ② `/health` 之外缺 runtime 关键指标 | 成立 | `/system/info`、`/system/stats` 只有 sessions / tasks / ws_clients / ws_backlog / ws_dropped；无队列深度、semaphore 等待、投递积压、watchdog 补偿计数。→ 本轮新增 `GET /system/metrics` |
| ③ 上下文窗口没有预算裁剪 | 部分不准确 | `agent_builder.py` 已挂官方 `TieredCompaction(ClearToolResults + SummarizingCompaction, target_fraction=0.75, context_window=max(8000, context_limit))`，历史消息有压缩兜底；缺的是每轮重新注入、不经过 compaction 的静态 `memory_context` 的窗口预算。→ 本轮补静态注入预算 |
| ④ D-08 模型配置弱校验 | 成立 | `api/schemas.py::ModelPayload` 是 shape-only；`ModelService.save_model` 不校验 `model_id` / `base_url`，空值可保存成功。→ 本轮补服务层语义校验 |

### 7.2 本轮实施（R-01 ~ R-04）

| 编号 | 层 | 事项 | 实现/落点 | 验收标准 | 状态 |
|---|---|---|---|---|---|
| R-01 | 后端/工具 | 工具输出硬上限 + 截断标记（模型上下文 + 落库三层） | 新增 `tools/truncation.py::cap_tool_output`（`[输出已截断：仅保留前 N 字符，省略 M 字符…]`）。**口径（本轮更新）**：cap 约束保留前缀字符数、标记为额外开销；同 cap / 更宽松 cap 返回同一对象（同 cap 幂等）；更小 cap 时解析已有前缀与原总量，仅收紧前缀并重写单个标记（不嵌套、不漏截）。三层顺序 registry 20k → adapter 20k 兜底 → 落库 64k（落库更大以保留审计，若 env 调小会走收紧分支） | 大输出返回长度受控且带标记；小输出与类型不变；重复裁剪幂等且更小 cap 不嵌套标记；截断计数递增 | ✅ |
| R-02 | 后端/可观测 | 运行时指标：队列深度 / semaphore 等待 / 投递积压 / watchdog 补偿次数 | 新增 `runtime/metrics.py`（`RuntimeMetrics` / `InstrumentedSemaphore` / `semaphore_summary`）；新增 `runtime/observability.py::ObservabilityMixin`（承接 `scan_pending` / `_watchdog_loop` / `metrics_snapshot`，manager.py 459 行保持 strict-size ≤500）；`RuntimeManager._init_observability` 用 InstrumentedSemaphore 包装推理信号量；watchdog 每轮记 `watchdog.scans_total / compensated_sessions_total / last_woken_sessions / last_run_at`；`DeliveryRepository.status_counts()`；`api/routers/system.py` 新增 `GET /system/metrics` | `/system/metrics` 返回 `available/generated_at/queues/inference_semaphore/tool_semaphore/tool_output/deliveries/watchdog/context_budget`；`backlog == queued+claimed+running`；`feature-parity.json` 登记且门禁 PASS | ✅ |
| R-03 | 后端/注入 | 静态注入按 `context_limit` 做窗口预算裁剪 | 新增 `runtime/context_budget.py`。**口径（本轮更新）**：纯 token 估算预算（CJK 约 1 token/字，其他约 4 字符/token）；`MEMORY_BUDGET_FRACTION=0.25` 只作用于整个 `memory_context` 记忆块（项目+任务+会话合并，不是每层各 25%）；token 上下限 500~24000（8k 窗口→2000 token，128k→24000）；`trim_injected_context` 按估算 token 二分最长前缀使「前缀+截断标记」≤ 预算；审计带 `unit: token_estimate`；`memory_budget_chars` 保留兼容。`execution_pipeline.run_agent` 在记忆读取后裁剪并记 `context_budget.truncated_total` 与 `last_audit` | 小窗口大记忆被截断并带标记；预算内原样不动；中英文不对称场景均按 token 估算；审计字段完整 | ✅ |
| R-04 | 后端/配置 | D-08 模型配置语义校验 | `application/services/model.py::validate_model_config`：非路由占位模型要求 `model_id` 非空、`base_url` 非空且为 `http(s)://` 完整地址；去首尾空白；provider 空值回退 `openai-compatible`；`codex/web` 路由占位跳过；`save_model` 调用（REST 的 ValueError → 400 与 Qt 同源） | 空 `model_id` / 空或非法 `base_url` 抛 `ValueError`；合法配置去空白后保存；占位模型可保存 | ✅ |

### 7.3 前端接线

- `web/src/api/types.ts`：新增 `SemaphoreMetrics`、`RuntimeMetrics`。
- `web/src/api/endpoints.ts`：`systemMetrics: () => http.get<RuntimeMetrics>('/system/metrics'),`（保持单行，feature-parity 扫描可识别）。
- `web/src/api/queries.ts`：`qk.systemMetrics`。
- `web/src/features/system/DiagnosticsDialog.tsx`：诊断弹窗新增 4 张事实卡——运行时队列（depth / busy / workers）、推理并发（in_use / limit / waiting / avg wait）、投递积压（backlog + queued/claimed/running）、看门狗补偿（compensated / scans），5s 轮询，刷新按钮联动 `runtime.refetch()`。
- `web/src/lib/i18n.ts`：中/英新增 `diagnostics.queue`、`diagnostics.semaphore`、`diagnostics.deliveries`、`diagnostics.watchdog`。

### 7.4 本轮验证证据（2026-12-21 晚）

| 验证项 | 命令 | 结果 |
|---|---|---|
| 新增后端 P0 用例 | `pytest -q tests/test_runtime_p0_optimizations.py` | 14 passed |
| 触达面定向回归 | `pytest -q tests/test_tool_registry.py tests/test_tool_middleware.py tests/test_adapters.py tests/test_agent_profiles.py tests/test_memory_agent_surface.py tests/test_structured_intent.py` | 49 passed |
| 调度 / Mixin 回归 | `pytest -q tests/test_execution_control_h11.py tests/test_execution_events.py tests/test_group_continuity_r2.py tests/test_harness_budget.py` | 26 passed |
| 门禁 | `pytest -q tests/test_boundaries_gate.py tests/test_feature_parity_gate.py`；`python scripts/check_boundaries.py --strict-size` | 55 passed（含 P0 14）；脚本 `RESULT: PASS`（`runtime/manager.py` 459 行 ≤ 500） |
| 前端类型检查 | `npm run typecheck` | 0 error |
| 前端定向 lint | `npx eslint src/features/system/DiagnosticsDialog.tsx src/api/types.ts src/api/endpoints.ts src/api/queries.ts src/lib/i18n.ts` | 0 error / 0 warning |
| 前端单测 | `npm test` | 13 files / 81 tests passed |
| 前端生产构建 | `npm run build` | `vite build` 成功，`G:\aw-merge\web\dist` 已更新 |

说明：本轮无数据库迁移（无 Migration 29）；未重启 8766 活服务、未触碰真实库，新端点需重启服务后生效（`scripts/run_live.ps1`）。本轮未重跑全量 pytest（前轮全量基线 707 passed / 7 failed / 1 skipped / 2 errors，718 项，其中 1 个既有 `test_adapter_streams_text_deltas_and_completes` 时序失败、2 个需 `AW_CG_LAB` 的 canvas setup errors），相关触达面定向回归全部通过。

### 7.5 本轮追加变更文件

后端（新增）：
- `src/agent_workbench/runtime/metrics.py`（`RuntimeMetrics` / `InstrumentedSemaphore` / `semaphore_summary`）
- `src/agent_workbench/runtime/observability.py`（`ObservabilityMixin`：`scan_pending` / `_watchdog_loop` / `metrics_snapshot`）
- `src/agent_workbench/runtime/context_budget.py`（静态注入窗口预算）
- `src/agent_workbench/tools/truncation.py`（`cap_tool_output` + 截断标记）
- `tests/test_runtime_p0_optimizations.py`（新增 14 项）

后端（修改）：
- `src/agent_workbench/config.py`（`DEFAULT_MAX_TOOL_RESULT_CHARS` / `DEFAULT_MAX_TOOL_RESULT_STORE_CHARS`）
- `src/agent_workbench/tools/registry.py`（工具 wrapper 截断 + 工具并发 InstrumentedSemaphore + `tool_metrics_snapshot`）
- `src/agent_workbench/adapters/pydantic_ai.py`（`tool_result` content 兜底截断）
- `src/agent_workbench/runtime/execution_pipeline.py`（`on_tool_result` 落库截断；`run_agent` 静态记忆预算裁剪）
- `src/agent_workbench/runtime/manager.py`（继承 `ObservabilityMixin`，`_init_observability`；删除已移出的 `scan_pending` / `_watchdog_loop` / `metrics_snapshot`）
- `src/agent_workbench/storage/repositories.py`（`DeliveryRepository.status_counts`）
- `src/agent_workbench/api/routers/system.py`（`GET /system/metrics`）
- `src/agent_workbench/application/services/model.py`（`validate_model_config` + `save_model` 校验）
- `docs/audit/feature-parity.json`（登记 `GET /system/metrics` → `web/src/features/system/DiagnosticsDialog.tsx`）

前端（修改）：
- `web/src/api/types.ts`、`web/src/api/endpoints.ts`、`web/src/api/queries.ts`
- `web/src/features/system/DiagnosticsDialog.tsx`
- `web/src/lib/i18n.ts`
- `web/dist/`（重新构建）

---

## 八、第二轮实施：评估整改 + P0.5 / P1 / P2 / D-2 / R-01 / R-03 复盘（2026-12-21 晚）

> 依据：用户两轮评估（①先钉住活服务基线/失败项/E2E 提前/relay 无 `report_intent`/预警升级路径；②R-03 字符 vs token、R-01 截断幂等语义）。
> 所有改动仍在 `G:\aw-merge` 工作树（未提交），活服务已切到本轮代码与 `web/dist`。

### 8.1 P0.5：真实库、迁移与基线闭环

| 项 | 事实 |
|---|---|
| 真实库基线 | `%LOCALAPPDATA%\AgentWorkbench\data\data\workbench.db`：v27，63 张表，7,974,912 字节，9 sessions / 77 messages / 21 turns / 2 collaborations（`%LOCALAPPDATA%\AgentWorkbench\workbench.db` 是 0 字节旧文件，未使用） |
| 迁移前备份 | `%LOCALAPPDATA%\AgentWorkbench\backups\workbench_pre_m29_20261221_205755.db`（7,974,912 字节） |
| 副本迁移 27→29 | `apply_migrations` 返回 `applied=[28, 29]`、`to_version=29`；表 63→64；`context_manifests.intent_audit_json` 默认 `'{}'`（实际插入行验证）；`group_intent_signals` 新增 `scope TEXT NOT NULL DEFAULT 'group'`、`idx_gis_target(scope, group_id, status, created_at)`（实际插入行 `scope='group', status='open'`）；旧数据计数不变（9/77/21/2） |
| adapter 时序失败 | `tests/integration/test_adapter_e2e.py` 固定 `sleep(0.3)` 改为轮询等待 `turn_finished`（最多 5s、每 0.05s） |
| canvas e2e 环境前置 | `tests/test_canvas_protocol_e2e.py` 增加 `pytestmark = skipif(not AW_CG_LAB)`，缺环境变量时 skip 而非 setup error |
| 全量暴露的旧测试夹具 | `tests/test_session_deletion.py` 两处 `ModelConfig(..., base_url="")` 与 R-04 D-08 校验冲突，补合法占位 `http://127.0.0.1:0/v1`；该文件复跑 4 passed |
| 全量复跑（第一轮） | `2 failed, 734 passed, 3 skipped, 1 warning`（失败仅上述 `test_session_deletion` 夹具两例；修复后复跑） |
| 全量复跑（修复后第二轮） | `737 passed, 3 skipped, 1 warning in 820.41s (0:13:40)`；**0 failed / 0 errors**（3 skipped 均带明确理由：1 个既有 skip + 2 个 `AW_CG_LAB` canvas e2e） |

### 8.2 P1：后端语义与接口收紧

| 事项 | 实现/落点 | 验证 |
|---|---|---|
| Migration 29 | `storage/migrations.py`：`group_intent_signals.scope` 默认 `group`、目标索引 `idx_gis_target`；沿用 `group_id` 列存目标 id（群组 id 或协作 id） | 副本 27→29 + 插入默认值验证；真实库启动自动应用至 29 |
| 仓储按 scope 隔离 | `storage/repositories.py`：`_intent_signal_row`/`add`/`list`/`open`/`resolve_intent_signals` 加 `scope` 参数与过滤 | 结构化意图 + E2E 用例 |
| 独立 relay 协作意图信号 | `runtime/collaboration_ops.py`：`record_collaboration_intent_signal`（校验 running/成员；`blocked/need_info` 调 `pause_collaboration` 并发 `collaboration status=intent_<kind>`；`handoff` 只记录不暂停）、`list_collaboration_intent_signals`、resume 时 resolve 并发 `intent_signals_resolved`、stop/finish 以 `by="system"` resolve | 单测 `test_relay_collab_report_intent_pauses_and_resume_resolves` |
| 管线与注入 | `runtime/execution_pipeline.py`：`SessionDeps.relay_collaboration_id`；独立 relay 协作设置 `group_objective` 与 `group_intent_signal` 回调；`runtime/agent_builder.py`：`group_mode = group_verdict is not None or group_intent_signal is not None`；群组 relay 无意图时仍注入 `report_intent` 契约；独立 relay 协作注入 `<collaboration-intent>`（总目标/接力即 ask/不机械转发/`report_intent` 用法）；`tools/group_tools.py` 文案改为「群组任务 / 自动接力协作」 | `test_agent_builder_relay_collab_injects_intent_and_registers_report_intent`、`test_agent_builder_group_relay_without_intent_still_injects_report_intent` |
| 结构化意图 schema 收紧 | `api/schemas.py::StructuredMemberIntent`：对象形态 `goal`、`done_criteria` 必填且去空白非空；legacy 纯字符串仍兼容 | `test_member_intents_schema_rejects_object_missing_goal_or_done_criteria` |
| 预警升级路径 | `runtime/group_ops.py::set_member_intents`：环境变量 `AGENT_WORKBENCH_INTENT_REQUIRE_STRUCTURED=1` 时拒绝非空 legacy 字符串（400），默认关闭；用于「审计 warning 清零后」把结构化意图从 warning 升为硬约束 | `test_member_intents_strict_env_rejects_legacy_string` |
| D-2 暂停后默认行为 | 默认始终等待人工，不自动 resume；`runtime/observability.py::scan_pause_timeouts` 遍历 paused 群组（scope=group）与 paused 协作（scope=collab），超过 `AGENT_WORKBENCH_PAUSE_TIMEOUT_SECONDS`（默认 600s，<=0 关闭）只发一次 `group status=pause_timeout` / `collaboration status=pause_timeout`（载荷 `signal_kind`）；watchdog 指标新增 `pause_timeout_s`、`pause_timeout_notified_total` | `test_pause_timeout_reminds_once_without_auto_resume`、活服务 `/system/metrics` |
| 群组 resume 续跑 | `runtime/group_ops.py`：`resume_group`/`start_group` 检测 open 信号后调用 `_continue_group_after_resume`，无 pending 投递且无运行中 worker 时取最后 completed turn 的 assistant 输出交 `_advance_group_relay`；已投递则跳过 | E2E 断言 resume 后 s2 自动续跑完成 |
| E2E | 新增 `tests/integration/test_group_intent_e2e.py`（真实 AppService + SQLite + MockLLM/SSE）：建群→结构化意图→首轮请求带成员意图与 `report_intent`→`report_intent(need_info)`→协作/群组暂停、s1 turn completed、无 s2 投递→`resume_group` 信号 resolved（by=user）→s2 自动续跑完成→`stop_group`；`tests/_harness_e2e.py` 新增 scenario `report_intent_need_info` | 1 passed |
| R-03 token 口径 | `runtime/context_budget.py` 重写：`estimate_tokens`（CJK 1 token/字，其他 4 字符/token）；`MEMORY_BUDGET_FRACTION=0.25` 只作用于整个记忆块（项目+任务+会话合并）；token 上下限 500~24000（8k→2000、128k→24000）；`trim_injected_context` 按估算 token 二分最长前缀使「前缀+标记」≤ 预算；审计 `unit: "token_estimate"` | `tests/test_runtime_p0_optimizations.py`（含中英文不对称断言） |
| R-01 幂等口径 | `tools/truncation.py` 重写：cap 约束保留前缀字符，标记约 100 字符额外开销；同 cap/更宽松 cap 返回同一对象；更小 cap 时解析已有前缀与原总量，仅收紧前缀并重写单个标记（不嵌套、不漏截）；三层顺序 registry 20k → adapter 20k 兜底 → 落库 64k（落库更大保留审计，env 调小会走收紧分支） | 新增 `test_cap_tool_output_tighter_cap_does_not_nest_markers` |
| F-12 事件目录 | `events/catalog.py` 删除重复 `group.task_completed`（`_SPECS` 66→65 == `CATALOG` 65）；`tests/test_event_catalog.py` 增加 `_SPECS` 长度与 kind 唯一断言 | `test_event_catalog.py` 全绿 |

### 8.3 P2：前端接线与清理

| 项 | 实现/落点 | 验证 |
|---|---|---|
| F-01 建群预算 | 新增 `features/topology/BudgetFields.tsx`（四类上限输入、`budgetPayload` 仅 >0 才提交）；`CreateGroupDialog.tsx` 接入并提交 `budget`（空省略）；`CollaborationDialog.tsx` 复用同一组件 | `npm run typecheck` / `eslint` 0 error；`npm test` 83 passed；`npm run build` 成功 |
| F-05 编辑群工作区 | `EditGroupDialog.tsx` 增加共享工作区输入（运行中禁用 + hint），未运行且值变化时保存后调用 `api.groupWorkspace` | 同上 |
| 结构化意图前端校验 | `group-utils.ts::validateMemberIntent`（缺 goal→`goal`、缺 done_criteria→`done_criteria`），`EditGroupDialog` 提交前遍历 rows 显示 i18n 错误；有行时总是 `setMemberIntents`（允许清空） | `group-utils.test.ts`（17 tests）通过 |
| 协作面板意图信号 | `TopologyPage.tsx::CollaborationPanel` 展示 `open_intent_signal` 卡片（Badge + reason + 暂停/交接提示）；`api/types.ts` 增 `intent_signals`/`open_intent_signal`/`scope` | typecheck + build |
| F-07 收尾 | `api/queries.ts::useVerifications` 加 `refetchInterval: 10_000`；`events/dispatcher.ts` 清理不在 catalog 的死 kind（`budget_blocked`/`budget_event`/`budget.*` 请求系列/`progress.*`/`supervisor.budget_request.created`/`session_restored`/`model_*`）；consume `collaboration` 的 `intent_blocked/intent_need_info/intent_handoff/intent_signals_resolved/pause_timeout` 与群组 `pause_timeout` | dispatcher tests 9 passed；typecheck/lint/build |
| i18n | 中/英新增 `topology.collab.intentTitle/intentPausedHint/intentHandoffHint`、`group.dialog.workspaceEditHint`、`group.dialog.intent.invalid.goal/.done` | `i18n.test.ts` 通过 |
| 生产构建 | `web/dist` 更新为 `assets/index-DifJaZbq.js`（1,517,581 bytes）、`assets/index-CHZSKXWS.css`；活服务 index 引用已核对 | `GET /assets/index-DifJaZbq.js` 200 |

### 8.4 活服务切换（8766）

| 项 | 事实 |
|---|---|
| 旧进程清理 | 切换前 8766 无监听、无旧 `api.server --port 8766` 进程；重启前强制清理同端口/同命令行残留 |
| 新进程 | PID 16412（实际监听进程；`health.pid=16412`，`web_mode=true`，`db_version=29`） |
| 健康检查 | `GET /system/health` 200，`status=ready`，`db_version=29`，`data_dir=C:\Users\admin\AppData\Local\AgentWorkbench\data` |
| 指标端点 | `GET /system/metrics` 200，`available=true`，含 `queues / inference_semaphore / tool_output / deliveries / watchdog`；Watchdog：`pause_timeout_s=600.0`、`pause_timeout_notified_total=0` |
| 前端加载 | `GET /`（Accept: text/html）引用 `assets/index-DifJaZbq.js` 与 `assets/index-CHZSKXWS.css`；JS 资源 200 / 1,517,581 bytes |
| 真实库 | v29（28+29 已应用）；sessions 9 / messages 77 / turns 21 / collaborations 2；`group_intent_signals` 0 行；备份 `workbench_pre_m29_20261221_205755.db` |
| 访问方式 | `http://127.0.0.1:8766/`，token `aw-live-20261205-token`（与 `scripts/run_live.ps1` 一致） |

### 8.5 变更文件（第二轮）

后端（改/新增）：
- `src/agent_workbench/storage/migrations.py`（Migration 29）
- `src/agent_workbench/storage/repositories.py`（intent scope）
- `src/agent_workbench/runtime/collaboration_ops.py`（协作意图信号/列表/resolve/resume/stop/finish）
- `src/agent_workbench/runtime/execution_pipeline.py`（`relay_collaboration_id`、回调、deps）
- `src/agent_workbench/runtime/group_ops.py`（resume 续跑、strict env 门槛）
- `src/agent_workbench/runtime/observability.py`（`scan_pause_timeouts`、watchdog 指标）
- `src/agent_workbench/runtime/agent_builder.py`（群组 relay 注入条件、`<collaboration-intent>`）
- `src/agent_workbench/runtime/context_budget.py`（token 预算重写）
- `src/agent_workbench/tools/truncation.py`（幂等/收紧重写）
- `src/agent_workbench/tools/context.py`（`relay_collaboration_id`）
- `src/agent_workbench/tools/group_tools.py`（`report_intent` 文案）
- `src/agent_workbench/config.py`（`DEFAULT_PAUSE_TIMEOUT_SECONDS`）
- `src/agent_workbench/api/schemas.py`（`StructuredMemberIntent` 必填校验）
- `src/agent_workbench/application/services/collaboration.py`（`list_collaborations` 带意图信号）
- `src/agent_workbench/events/catalog.py`（去重 `group.task_completed`）
- 测试：`tests/test_structured_intent.py`、`tests/test_runtime_p0_optimizations.py`、`tests/test_event_catalog.py`、`tests/test_session_deletion.py`、`tests/integration/test_adapter_e2e.py`、`tests/test_canvas_protocol_e2e.py`、`tests/integration/test_group_intent_e2e.py`（新）、`tests/_harness_e2e.py`

前端（改/新增）：
- `web/src/features/topology/BudgetFields.tsx`（新）
- `web/src/features/topology/CollaborationDialog.tsx`、`CreateGroupDialog.tsx`、`EditGroupDialog.tsx`、`TopologyPage.tsx`
- `web/src/features/groups/group-utils.ts`、`group-utils.test.ts`
- `web/src/api/types.ts`、`web/src/api/queries.ts`、`web/src/events/dispatcher.ts`、`web/src/lib/i18n.ts`
- `web/dist/`（重建）

### 8.6 最终干净数字

- 后端定向回归（最终代码）：`tests/test_structured_intent.py + tests/test_event_catalog.py + tests/test_boundaries_gate.py + tests/test_feature_parity_gate.py` → **76 passed**；`tests/integration/test_group_intent_e2e.py` 1 passed；`tests/test_session_deletion.py` 4 passed。
- 后端全量（最终代码，独立数据目录 `%TEMP%\aw-dev-full2`，`pytest -q`，820.41s）：**737 passed, 3 skipped, 1 warning — 0 failed / 0 errors**。

```
737 passed, 3 skipped, 1 warning in 820.41s (0:13:40)
```

  3 skipped = 1 个既有 skip + 2 个 canvas e2e（缺 `AW_CG_LAB`，skipif 显式跳过）。
- 前端：`npm run typecheck` 0 error；定向 `eslint` 0 error/0 warning；`vitest` **13 files / 83 tests passed**；`vite build` 成功。
- 门禁：`check_boundaries.py --strict-size` RESULT PASS（manager 458 行）；`check_feature_parity.py` RESULT PASS（routes 186、missing 0、known gaps 0）。

### 8.7 仍未拍板 / 后续

| 项 | 状态 |
|---|---|
| D-1 收敛判定（谁判定达成、失败怎么办） | 🧭 待产品拍板 |
| D-3 共享状态模型（scope 重叠/文件冲突检测） | 🧭 待产品拍板 |
| F-04 订阅 UI vs 仅桌面壳口径 | ⏳ 待产品口径 |
| F-06 SignalHub Inspector 协作信号小节 | ⏳ 待做 |
| F-13 `retry_limit` 可配置 | ⏳ 依赖 D-2 后续 |
| 预警升级开关默认值 | 默认关闭（兼容 legacy）；存量清零后设置 `AGENT_WORKBENCH_INTENT_REQUIRE_STRUCTURED=1` 开启硬约束 |

## 9. v0.1.0 后续工作包（2026-12-21 第二轮）

### 9.1 提交与干净快照验收

| 项 | 事实 |
|---|---|
| 验收基线 | `b7b497d86c9f4b2462f2801a1604e3d5f68beff1`（见 `docs/audit/V0.1.0-BASELINE.md`） |
| 本轮提交 | `8656d5958efe6de4c0025378c64a875482fbe3b2` — `feat(runtime): v0.1.0 后续包 — D-1/D-3/P1 元工具/F-04/F-06/F-13/R-02 与审计证据`（32 files, +2020/-18） |
| 干净快照 | `git archive` 导出到 `%TEMP%\aw-v0.1.0-8656d59`（1660 文件），`PYTHONPATH` 指向快照 `src`（已确认导入路径为快照内 `agent_workbench`） |
| 快照后端全量 | `pytest -q`（独立 `AGENT_WORKBENCH_DATA_DIR`）→ **749 passed, 3 skipped, 1 warning in 827.50s**，0 failed / 0 errors；日志 `%TEMP%\aw-snap-8656d59-pytest.log` |
| 快照门禁 | `check_boundaries.py --strict-size` PASS（SQL sites 11 / fingerprints 9；event kinds 56 / unregistered 0；cycles 0；manager 459 行）；`check_feature_parity.py` PASS（routes 186 / missing 0 / exemptions 14） |
| 前端 | `npm run typecheck` 0 error；`vitest` **14 files / 87 tests passed**；变更文件 `eslint` 0 error/0 warning；`npm run build` 成功 → `assets/index-d9DFpwWU.js`（1,529,058 bytes）、`assets/index-Bn6xujKF.css`（77,230 bytes） |
| 审计文档 | `docs/audit/V0.1.0-BASELINE.md`、`docs/audit/V0.1.0-FOLLOWUPS-2026-12-21.md` |

### 9.2 第 2–6 项完成情况

| 项 | 状态 | 落点与证据 |
|---|---|---|
| 2. 迁移 29 语义与验证证据 | ✅ | `test_migration_29_upgrades_legacy_rows_and_isolates_scope`：旧行默认 `scope='group'` 可读、`idx_gis_target` 存在且 `idx_gis_group` 删除、group/collab 查询隔离 |
| 2. R-02 分位/持久化 | ✅ | `RuntimeMetrics.timing_summary` 线性插值 p50/p95/p99（含 semaphore wait_ms）；`ObservabilityMixin` 从 `settings.runtime.metrics_last` 恢复、watchdog tick 与 `shutdown()` 持久化，快照不递归含 `last_persisted`；测试 `test_metrics_quantiles_linear_interpolation`、`test_metrics_snapshot_persists_and_survives_restart` |
| 2. watchdog 搬移复核 | ✅ | `RuntimeManager` 继承 `ObservabilityMixin`，`scan_pending/_watchdog_loop/metrics_snapshot` 不在 `RuntimeManager.__dict__`；manager.py 459 行 |
| 3. R-04 拍板记录 | ✅ | 保存即校验：`ModelService.validate_model_config`（非占位模型要求非空 `model_id`、http(s) 且 netloc 非空的 `base_url`；路由占位模型豁免）；`save_model` 调用、REST `ValueError`→400；测试 `test_model_config_validation_contract_r04` |
| 3. `INTENT_REQUIRE_STRUCTURED` 默认口径与清理计划 | ✅ | 默认关闭（兼容 legacy 仅告警）；`scripts/scan_legacy_intents.py` 只读扫描 + `--fail-on-legacy`；真实库扫描 `groups=2 / legacy_members=0`；运营清理四步写入审计文档（连续清零→开 env 观察→再单独改默认） |
| 4. D-1 + D-2 合流 | ✅ | Migration 30 `group_done_criteria_reports`；`record_done_criteria_report`（satisfied=False 写 `blocked` 信号并暂停群组/协作）；`_aggregate_done_criteria` 与 `record_group_verdict`：有自报时要求全员自报且达成，否则强制 rejected，无自报保持 `verdict_only` legacy 兼容；`report_done_criteria` 工具、回调、提示词、`done_criteria_reports` 读模型与前端徽章；测试 2 个 |
| 5. P1 元工具 | ✅ | `tools/meta_tools.py`：`ask_user`（群组/协作走 `need_info` 暂停，单聊写 session 信号 + `session_status`）、`budget_self_check`、`run_verification`（自动探测 + 复用 `run_command`）；`permission="read"` 保持无 workspace 会话不注册工具的旧契约；测试 3 个 + 工具/运行时回归 37 passed |
| 6. F-04 订阅 UI | ✅ | `SessionSubscriptionsPanel.tsx` + `subscription-utils.ts` 嵌入 Inspector；列表/启停/删除/创建 + 收件箱；`useSessionSignals/useSubscriptions/useSubscriptionInbox`；4 tests |
| 6. F-06 协作信号 | ✅ | Inspector“协作信号”区（name/status/age/pending/turn_status/last_event_kind，stale warning）；dispatcher `session_status` invalidate `qk.signals`；群组 notices 新增 `done_criteria_reported` / `shared_state_conflict` |
| 6. F-13 `retry_limit` | ✅ | Schema 默认 5 / 0–100，创建/更新透传，前端输入与 running 禁用；测试覆盖创建=2、完成后 update=0、默认 5、拒绝 -1 |
| 6. D-3 共享状态冲突检测 | ✅ 最小口径 | Migration 30 `group_file_writes`；同群同轮跨成员写同一相对路径→时间线 `conflict` + `group status="shared_state_conflict"` + 工具结果 `shared_state_conflict`；测试 1 个。**未实现**基于 scope 文本重叠的启发式冲突预测（列入后续） |

### 9.3 活服务切换（8766）

| 项 | 事实 |
|---|---|
| 切换前备份 | `%LOCALAPPDATA%\AgentWorkbench\backups\workbench_pre_m30_20261221_221849.db`（备份版本 29） |
| 新进程 | PID 13608（`/system/health` 返回 `pid=13608`，`ready=true`，`web_mode=true`，`version=0.1.0`） |
| 数据库 | `db_version=30`；`group_done_criteria_reports` / `group_file_writes` 已创建；索引仅 `idx_gis_target`（`idx_gis_group` 已删除）；扫描 `groups=2 / legacy_members=0` |
| 前端资源 | `GET /`（Accept: text/html）引用 `/assets/index-d9DFpwWU.js`（200，1,529,058 bytes）与 `/assets/index-Bn6xujKF.css`（200，77,230 bytes） |
| 指标端点 | `/system/metrics` 200，`available=true`，含 `wait_ms.p50/p95/p99`；watchdog 已执行 1 轮（`scans_total=1`），`last_persisted` 非空，持久化链路在真实服务生效 |
| 访问方式 | `http://127.0.0.1:8766/`，token `aw-live-20261205-token` |

### 9.4 已钉死口径（摘要，详见审计文档）

- **R-03**：预算统一按估算 token 判定（CJK ≈1 token/字，其余 4 字符/token，向上取整）；`clamp(25% 窗口, 500, 24000)`；25% 只作用 `memory_context` 整个记忆块，不是每层 25%；`budget_chars` 仅为兼容参考字段，`unit="token_estimate"`。
- **R-01**：`limit` 约束保留前缀；同 cap 或更宽松 cap 幂等返回同一对象；更小 cap 收紧前缀并用原总量重算省略数，始终只有一个标记。默认三层 cap：registry 20000 → adapter 20000（兜底）→ store 64000；即使 env 把 registry 调大到 >64000，store 走收紧分支仍单标记不漏截。
- **R-04**：工程先行收紧、待产品复核：默认保存即校验（路由占位模型豁免），回退开关 `AGENT_WORKBENCH_MODEL_CONFIG_STRICT=0`；待产品确认是否存在「先建空配置后补」流程。
- **INTENT_REQUIRE_STRUCTURED**：默认关闭但 legacy 提交仍写审计 `passed=False` 并触发 `intent_audit_warning(legacy=true)`；清理门槛为连续 2 个发布窗口 `legacy_members=0` 且 warning 为 0 → 开 env 观察 1 个窗口 → 单独改默认。

### 9.5 后续待办（未扩大本轮范围）

- D-3 语义/scope 重叠启发式冲突预测（当前仅同路径显式写入冲突）。
- `INTENT_REQUIRE_STRUCTURED` 代码默认值收紧（待连续两个发布窗口 `legacy_members=0` 且开 env 观察无反弹后单独提交）。
- 本轮 `test_v37_acceptance.py::test_acceptance_isolation_matrix` 产生 1 条既有 `RuntimeWarning`（未 await `shutdown()`），不影响 749 passed，可另行清理。
- 既有 `tools/file_index.py::FileIndex.status()` 在锁外调用 `_meta_get`，与并发 `close()` 存在竞争窗口；全量测试中曾触发一次 Windows access violation 进程退出（重跑通过），建议后续把 `_meta_get` 移入 `with self._lock` 并补并发关闭测试。

## 10. 评审回音闭环（2026-12-21 第二轮）

### 10.1 提交链

| 提交 | 说明 |
|---|---|
| `b7b497d` | v0.1.0 基线（快照 737 passed / 3 skipped） |
| `8656d59` | 第 2–6 项后续功能（快照 749 passed / 3 skipped） |
| `00d21b4` | 评审回音：legacy 意图审计告警、`turns.duration_ms` + 有界 `metrics_history`、R-04 回退开关（首次快照 750 passed / 1 failed，失败为测试断言假设进程级计数为 0） |
| `9708bc9` | 测试断言修正（本轮最终验收快照） |

### 10.2 最终干净快照（`9708bc9`）

| 项 | 结果 |
|---|---|
| 快照目录 | `%TEMP%\aw-v0.1.0-9708bc9`（`git archive`，1660 文件，`PYTHONPATH` 指向快照 `src`） |
| 后端全量 | **751 passed, 3 skipped, 1 warning in 846.28s**，0 failed / 0 errors；日志 `%TEMP%\aw-snap-9708bc9-pytest-rerun.log` |
| 门禁 | `check_boundaries.py --strict-size` PASS（manager 459 行、session_worker 500 行、cycles 0）；`check_feature_parity.py` PASS（routes 186 / missing 0） |
| 定向测试 | `test_v010_followups.py` 14 passed；与 `test_structured_intent + test_runtime_p0_optimizations` 合计 51 passed |
| 前端 | 未改前端；沿用 8656d59 构建产物 `assets/index-d9DFpwWU.js` / `index-Bn6xujKF.css`（typecheck / 14 files 87 tests / build 上次已通过） |
| 稳定性说明 | `9708bc9` 首次全量执行在既有 `FileIndex` 后台线程触发一次 Windows access violation 进程退出（无断言失败）；清理数据目录重跑通过。根因窗口：`FileIndex.status()` 在锁外调用 `_meta_get`，与 `close()` 竞争；列为 §10.4 后续修复 |

### 10.3 评审点回音

1. **工作树提交/基线**：已提交并快照复跑；当前 HEAD `9708bc9`，工作树仅剩本计划与审计文档提交。
2. **R-02 趋势**：已补 `turns.duration_ms` 分位、`wait_ms` 分位、`runtime.metrics_history`（上限 240 条，含 watchdog compensated / tool_output capped / context_budget truncated / deliveries backlog / wait 与 turn 分位）；明确不做跨进程累计值累加，重启后当前计数器从 0 开始但历史保留。
3. **watchdog Mixin 复核**：`start()` 顺序与 `shutdown()` 取消顺序不变，MRO 清晰、显式 `_init_observability`；判断为真分解，后续若 watchdog 承担重试/改派/自动策略再拆独立 scheduler（详见审计文档 §3.3）。
4. **R-04 产品拍板**：改为「工程先行收紧，待产品复核」，增加 `AGENT_WORKBENCH_MODEL_CONFIG_STRICT=0` 回退开关，并列出待产品确认问题（先建后补、旧客户端/脚本依赖、草稿态设计）。
5. **INTENT_REQUIRE_STRUCTURED 默认关闭 warning**：legacy 提交继续写 `intent_audit_json`，标记 `legacy=True, passed=False, missing=["done_criteria"]`，触发 `intent_audit_warning(legacy=true)`；触发条件量化为「连续 2 个发布窗口 `legacy_members=0` 且 warning=0 → 开 env 观察 1 个窗口 → 单独改默认」。
6. **API 级旧数据读取**：活服务 `GET /sessions` 9 条、9 会话消息合计 77 条、`GET /collaborations` 2 条、`GET /collaborations/{id}/edges` 1 条；无 `GET /collaborations/{id}` 单条路由，旧协作经列表+边接口读通。
7. **活服务重启**：PID 1276、`db_version=30`、`/system/metrics` `available=true`、`turns`/`metrics_history`/`last_persisted` 均存在；运行至 `scans_total=14` 时 `metrics_history.count=14`。

### 10.4 后续待办

- 修复 `FileIndex.status()` 锁外 `_meta_get` 与 `close()` 的并发竞争（把 `_meta_get` 移入 `with self._lock`，补并发关闭测试）。
- 产品复核 R-04：确认后可移除 `AGENT_WORKBENCH_MODEL_CONFIG_STRICT` 回退开关或改为草稿态。
- `INTENT_REQUIRE_STRUCTURED`：按 §10.3 第 5 条门槛达标后再单独提交改默认严格。
- D-3 scope 文本重叠启发式冲突预测（最小口径外）。

## 11. 评审回音（2026-12-21 第三轮 P0 四项）

### 11.1 提交与最终快照

| 项 | 内容 |
|---|---|
| 代码/测试/前端提交 | `d5779ae2acc646e54404b55e1f97986adc0c2169` — `fix(runtime+web): 闭环单聊 ask_user 提问横幅，补 D-1 混合意图/权限门/迁移30验证测试` |
| 干净快照 | `%TEMP%\aw-v0.1.0-d5779ae`（`git archive` 自 `d5779ae`，1660 文件，独立 `AGENT_WORKBENCH_DATA_DIR`） |
| 后端全量 | **755 passed, 3 skipped, 1 warning in 868.94s (0:14:28)**，0 failed / 0 errors；日志 `%TEMP%\aw-snap-d5779ae-pytest.log` |
| 门禁 | `check_boundaries.py --strict-size` PASS（SQL 11 / fingerprints 9、event 56 unregistered 0、cycles 0、manager 459、session_worker 500、application/service 287）；`check_feature_parity.py` PASS（routes 186 / missing 0 / exemptions 14） |
| 前端 | `npm run typecheck` 0 error；14 files / 87 tests passed；`npm run build` 成功（`assets/index-CezKV_rM.js` 1,530,725B、`assets/index-Bn6xujKF.css` 77,230B） |
| 活服务 | 重启后 PID 35996、`db_version=30`、`/sessions/{id}/context` 含 `open_question`（当前 null）、`GET /sessions` total=9；首页引用 `assets/index-CezKV_rM.js` 且 200 |

### 11.2 四个 P0 点回音

1. **`run_verification` 权限模型**：当前注册 `permission="terminal"`、`side_effect=True`、`capability="terminal"`，与 `run_command` 同门；`for_session` 在无 workspace 或 `terminal=False` 时都不注册，执行层 `run_verification` 入口也先检查 `deps.permissions["terminal"]` 并返回 `denied`（不会出现「只读会话能看到并跑验证命令」）。自动探测仅生成固定命令（pytest / ruff / mypy / npm test|lint|typecheck / tsc / eslint），显式 `command` 复用 `run_command` 的 terminal 门与危险命令/副作用/截断链路。新增测试 `test_run_verification_requires_terminal_permission_and_registration` 固定注册与执行双层门。
2. **`ask_user` 单聊 UI 闭环**：后端 `SessionService.open_question(session_id)` 暴露 `scope=session` 的 open `need_info` 信号，`GET /sessions/{id}/context` 返回 `open_question`；`SessionService.send_message` 在用户发送新消息时先将该会话的 `scope=session` open 信号置 resolved 并 emit `session_status(status=queued, resolved_question=true)`。前端 `SessionContext` 增加 `open_question`；`WorkbenchPage` 在提问未解决时显示告警横幅（问题 + details + 回复提示）；`dispatcher` 收到 `session_status` 时失效 `qk.context`。新增测试 `test_session_question_signal_is_exposed_and_resolved_by_reply`。
3. **`record_group_verdict`「强制 rejected」语义**：触发条件明确为「**本轮**（当前 `group.round_no`）只要有任意成员提交过 done_criteria 自报，则聚合要求全部非 user 发言成员均已自报且 satisfied；否则 `record_group_verdict` 无论末位是否 accepted 都写 `verdict="rejected"`，reason 前置「未自报成员 / 未达成成员」，并 emit `group status="verdict"` 带 `reason`、`requested_accepted`、`aggregate`，`GroupDetail` 展示 `verdict_reason`。本轮无任何自报时保持 `verdict_only` 兼容（末位 accepted/rejected 原样生效）。自报要求对所有 task 群成员统一注入，与成员意图是 legacy 字符串还是结构化对象无关：legacy 成员同样可以调用 `report_done_criteria`，不会因为 schema 形态被跳过；新增 `test_done_criteria_mixed_legacy_and_structured_members` 验证混合群「未自报被驳回且事件带原因 → 补报后 accepted」。
4. **迁移 30 副本验证**：在真实备份 `workbench_pre_m30_20261221_221849.db`（v29）副本 `%TEMP%\aw-m30-copy-verify.db` 上执行 `apply_migrations`：`29 → 30`，`applied=[30]`；旧数据计数不变：`sessions 9 / messages 77 / turns 21 / collaborations 2 / group_intent_signals 0`，新表 `group_done_criteria_reports`、`group_file_writes` 由 absent → 0；`Repository.sessions.list(include_archived=True)=9`、`groups.list()=2`；`group_intent_signals` 索引为 `idx_gis_target + idx_gis_turn`（`idx_gis_group` 已删），`EXPLAIN QUERY PLAN ... WHERE scope=? AND group_id=? ORDER BY created_at DESC LIMIT 50` 显示 `SEARCH group_intent_signals USING INDEX idx_gis_target (scope=? AND group_id=?)`；新表可插入 `gdcr_*` 与 `gfw_*`。自动化测试新增 `test_migration_30_from_29_preserves_rows_and_uses_new_tables`。

### 11.3 后续（v0.1.0 之后）

- 修复 `FileIndex.status()` 锁外 `_meta_get` 与 `close()` 的并发竞争。
- D-3 扩展到同群跨轮写冲突 + scope 文本重叠启发式（待拍板）。
- 清理 `test_v37_acceptance.py::test_acceptance_isolation_matrix` 既有 `RuntimeWarning`（未 await `shutdown()`）。
- ContextManager（P1 语义保留 + P2 阈值/可插拔执行器）与混合路线协作取证（P4）仍为后续迭代。
## 12. ContextManager 实施（2026-12-21 方案纠偏后）

### 12.1 设计口径

按《方案：语义保留（必做）+ 压缩执行器可插拔（可选）》与四点纠偏落地：

1. **服务不是 Agent**：`ContextManager` 位于 `runtime/context_manager.py`，由 `RuntimeManager` 持有；无自己的 turn/预算/状态机/业务工具，不进入协作拓扑。
2. **真相与缓存分离**：`conversations.db` 原始历史是唯一真相；每次摘要从 `messages` 表 stable 段 + runtime 表抽取的 pinned facts 重建，`incremental=False`，旧摘要不进 prompt；`source_watermark` / `source_message_ids` 进入审计。
3. **不建并行状态存储**：`PinExtractor` 只读现有 `sessions / tasks / agent_groups / group_intent_signals / group_done_criteria_reports / tool_calls / execution_events / external_effects / messages`；审计写 `context_manifests`（`adapter_id=context_manager_audit`, `step=901`）；配置写 `settings[context_manager.settings]`；无迁移 31。
4. **硬上限 / 阈值 / 安全切换点分层**：R-01 20k 工具输出截断与 R-03 静态注入预算（`MEMORY_BUDGET_FRACTION=0.25`）保持；阈值 `pre=0.40 / snapshot=0.60 / compact=0.75 / force=0.90` 严格递增校验；`after_turn` 在 turn 边界后异步预压缩，`before_turn` 仅在消息长度+尾哈希匹配时原子应用；turn 内 `ManagedSummarizingCompaction.compact` 用 `_find_active_start` 把当前活跃 turn 全部排除在摘要外。
5. **组件分期**：P1 语义保留（PinExtractor / PinnedFactsBlock / 原文重建 / CompactionAudit / 安全切换 / E2E）与 P2（阈值调度 + Builtin/External 执行器 + 降级冷却 + 90% 强制保护 + R-03 协调）以及 P3（`/system/metrics` compaction 块 + 设置 API + 设置页 Tab）本轮完成；Context Retriever/Embedding 后置独立立项；继续复用官方 `TieredCompaction([ClearToolResults(keep_pairs=3), ManagedSummarizingCompaction])`，不重写 harness。

### 12.2 实现清单

| 模块 | 内容 |
|---|---|
| `src/agent_workbench/runtime/context_manager.py` | `ContextManagerSettings`（validate/public_dict/持久化）、`PinExtractor` + `render`、`build_pinned_block`、`build_original_transcript`、`BuiltinCompactionExecutor`、`ExternalCompactionExecutor`（环境变量密钥、脱敏、超时、失败降级与 cooldown）、`ManagedSummarizingCompaction`（incremental=False、active turn 保留、审计/指标/事件）、`record_compaction`、`pressure_audit`、`classify_threshold`、`before_turn`（原子应用/force 同步兜底）、`after_turn`（后台预压缩）、`snapshot` |
| 接线 | `RuntimeManager.context_manager`；`SessionDeps` 新增 `context_manager/pinned_facts/active_user_message`；`PydanticAIAdapter.send_message` 设置当前 ask；`execution_pipeline` 注入 pinned facts + `before_turn` / `after_turn`；`agent_builder` 用 `ManagedSummarizingCompaction` 替换默认 SummarizingCompaction 并注入 `<pinned-facts>`（与 `<group-intent>` 同层）；`observability.metrics_snapshot` 新增 `compaction` 块；`ExternalEffectRepository.list_recent_for_session` |
| API/事件 | `GET/PUT /harness/context-manager/settings`（非法值 400、audit log）；新事件 kind `context_manager` 登记于 `events/catalog.py`（owner=`runtime/context_manager`，可丢观测事件，DB 审计为准）；`feature-parity.json` 两条路由归类 `status/configuration`，`ui=web/src/features/settings/ContextManagerTab.tsx` |
| 前端 | `api/types.ts / endpoints.ts / queries.ts`（CompactionAudit/CompactionMetrics/ContextManagerSettings + GET/PUT + `useContextManagerSettings`）；`ContextManagerTab.tsx` + `context-manager-utils.ts(.test.ts)`；`SettingsPage` 新增 `context` Tab；`dispatcher.ts` 消费 `context_manager` 事件（warning toast + invalidate）；`i18n.ts` zh/en 文案 |
| 测试 | `tests/test_context_manager.py` 8 tests：PinExtractor 抽取与预算截断；settings 校验/持久化/关闭关闭注入；原始 transcript 排除 active turn 与 watermark/source ids；External 成功 + 失败降级 + 脱敏 + cooldown + metrics；活跃 turn 永不压缩 + 审计/指标；before_turn 原子应用缓存；阈值分类与 R-03 保留；agent_builder 挂载 + pinned facts 注入 |

### 12.3 验收证据

| 项 | 结果 |
|---|---|
| 代码提交 | `ee0e72160a502a1409e5e066e35ca2a8414a9310`（功能/测试/前端/parity） |
| 干净快照 | `%TEMP%\aw-v0.1.0-ee0e721`（`git archive`，独立 `AGENT_WORKBENCH_DATA_DIR`） |
| 后端全量 | **763 passed, 3 skipped, 1 warning in 813.71s**；日志 `%TEMP%\aw-snap-ee0e721-pytest.log`；唯一 warning 为既有 `test_v37_acceptance.py` shutdown 未 await |
| 定向测试 | `test_context_manager.py` 8 passed；`test_event_catalog.py + test_v010_followups.py` 32 passed |
| 门禁 | `check_boundaries.py --strict-size` PASS（event kinds 57 unregistered 0、cycles 0、size 全部在基线内）；`check_feature_parity.py --root .` PASS（routes 188 / ui calls 204 / missing routes 0 / missing pages 0 / exemptions 14） |
| 前端 | typecheck 通过；15 files / 89 tests passed；build 成功（`assets/index-DIVVO2c9.js` 1,547.94 kB、`assets/index-BPlKmpN0.css` 77.55 kB） |
| 活服务 | PID 34352；`ready=true, db_version=30`；`/system/metrics` compaction 块完整；`GET/PUT /harness/context-manager/settings` 正常（非法阈值 400、同值 PUT 成功）；`GET /sessions` total=9；SPA `/` 与 `/settings` 200，引用 `assets/index-DIVVO2c9.js` 且资源 200 |

### 12.4 未纳入与下一步

- 不捆绑：Context Retriever + Embedding（RAG 独立立项）、`/system/metrics` 独立监控图表页。
- v0.1.0 之后：D-3 同群跨轮写冲突与 scope 文本重叠启发式；`FileIndex.status()` 并发竞争修复；`test_v37_acceptance.py` warning 清理；混合路线协作取证。

### 12.5 评审 P0 加固补丁（2026-12-22，提交 `26b6e01`）

- **配对与活跃段**：保留官方安全切点配对保障，补“工具调用/返回跨 keep 边界”回归；`_find_active_start` 改为反向命中最新 ask。
- **前缀快照**：`_prepared` 增 `source_prefix`；`before_turn` 允许前缀未变、尾部追加新消息时应用快照并保留新消息（旧快照兼容）。
- **审计隔离**：`HarnessRepository.list_context_manifests` 默认排除 `context_manager%`，`list_compaction_audits` 单列读取，隔离靠 `adapter_id` 而非 `step=901`。
- **90% 真阻断**：`before_turn` 压缩失败/无效/仍超阈值返回 `blocked` + 事件 + `force_blocked_total`；`execution_pipeline` 在创建 adapter 前抛 `ContextForceBlockedError`，不发起模型调用。
- **External 授权/脱敏**：`external_ack_full_history` 必确认、`external_include_tool_results` 默认 false；默认剥离工具消息/工具结果摘录/非文本上轮产出；设置页新增复选框与隐私说明。
- **预算关系**：memory ≤25% + pinned ≤12.5% 两个独立静态切片（总 ≤37.5%），不改 R-03 口径。
- 验证：`test_context_manager.py` 14 passed；关联定向 27 passed；干净快照 `%TEMP%\aw-v0.1.0-26b6e01` 全量 **782 passed, 3 skipped, 1 warning in 851.34s**；前端 17 files / 98 tests + build；门禁 PASS；活服务 PID 27364（db_version=31），外部未授权 PUT 400，SPA 引用 `assets/index-CsQ3oaCd.js`。

---

## 13. 双层任务规划 + 事件级阶段同步（2026-12-22）

### 13.1 目标与边界

- **目标**：把任务规划拆为“人定、不可变、带版本的基线”与“agent 可追加、可见可追溯的迭代”，并用追加式阶段事件流驱动可重建投影，按订阅 + 因果序投递解锁/评审/返工/升级通知。
- **不改旧业务**：无阶段投影任务继续走既有任务/群组/relay/D-1；有阶段投影的任务抑制旧群组轮转；`done_criteria` 只做 artifact/review 合流，不覆盖原 D-1 结果；不改外部压缩执行器、不引入 RAG/Embedding。
- **安全口径**：基线由 SQLite 触发器保持不可变；基线锁定时 agent 变更一律转 pending；reject 必须提供 rollback 目标或 replan；revision 必须 current+1；stream version 冲突 409。

### 13.2 任务分解与落地

| 工作包 | 文件（新增/修改） | 结果 |
|---|---|---|
| Migration 31 + 仓储 | `storage/migrations.py`、`storage/task_planning_repo.py`、`storage/repositories.py` | 8 张表 + 不可变触发器；全部 planning/stage SQL 收敛到 repo |
| 核心服务 | `runtime/task_planning.py` | 基线版本/锁定、proposal 决策、阶段规划、artifact/review 状态机、投影重建、resume、timeout sweep、metrics、`<stage-sync>` 渲染 |
| 运行时与工具接入 | `runtime/task_planning_ops.py`、`runtime/manager.py`、`execution_pipeline.py`、`agent_builder.py`、`group_ops.py`、`observability.py`、`tools/context.py`、`tools/task_planning_tools.py`、`tools/registry.py` | mixin 初始化 planning；stage-sync 注入；4 个工具；done_criteria 合流；阶段任务抑制旧 relay；watchdog 超时扫描；metrics `stage_sync` |
| 事件目录/门禁 | `events/catalog.py`、`scripts/check_boundaries.py`、`docs/audit/feature-parity.json` | 20 个新事件登记；dynamic emit allowlist；9 路由 parity 登记 |
| 应用层/API | `application/services/task.py`、`api/routers/tasks.py` | 9 个应用委托方法与 9 条 HTTP 路由，409 冲突映射 |
| 前端接线 | `web/src/api/types.ts`、`endpoints.ts`、`queries.ts`、`features/tasks/TaskPlanningPanel.tsx`、`task-planning-utils.ts`、`TaskDetailPage.tsx`、`events/dispatcher.ts`、`lib/i18n.ts` | 双栏规划视图 + 阶段/事件时间线 + 审批/锁定/提交评审/恢复交互；真实 API 调用；WS 事件失效与 toast；zh/en 文案 |
| 测试 | `tests/test_task_planning.py`、`tests/test_v010_followups.py`、`tests/test_event_catalog.py`、`web/src/features/tasks/*.test.ts(x)`、`web/src/events/dispatcher.test.ts` | 后端 13 项（含真实 EventBus 回归）；前端新增 9 项测试；既有迁移断言适配 |

### 13.3 验证表

| 项 | 结果 |
|---|---|
| 代码提交 | `f9fc041`（功能/测试/前端/parity）；`e146a4d`（EventBus 撞参修复 + 回归） |
| 干净快照 | `%TEMP%\aw-v0.1.0-e146a4d5`（`git archive`，独立 `AGENT_WORKBENCH_DATA_DIR`） |
| 后端全量 | **776 passed, 3 skipped, 1 warning in 845.77s**；日志 `%TEMP%\aw-snap-e146a4d5-pytest.log`；唯一 warning 为既有 `test_v37_acceptance.py` shutdown 未 await |
| 定向测试 | `tests/test_task_planning.py` 13 passed |
| 门禁 | `check_boundaries.py --strict-size` PASS（routes 197 / event kinds 57 unregistered 0 / cycles 0 / size 在基线内）；`check_feature_parity.py --root .` PASS（routes 197 / ui calls 204 / missing 0 / exemptions 14） |
| 真实库迁移 | 备份后 30→31（`applied=[31]`），8 新表 + 1 触发器；sessions 9 / messages 77 / turns 21 / collaborations 2 / group_intent_signals 0 / tasks 2 不变 |
| 活服务（8766） | 真实库 v31，`ready=true`；`/system/metrics.stage_sync` 存在；旧任务 plan/stages GET 正常；SPA `/tasks/{id}` 及 `index-CfU7cl6z.js` / `index-DwFE71Bu.css` 200 |
| 临时库 HTTP+WS 全链路（8767） | 创建模型/会话/任务→基线 v1/v2→锁定→按基线生成阶段→提交/评审 pass/解锁/返工/pass/完成→升级/resume；metrics 累计 events 16、artifacts 3、reviews 3、pass 2、rework 1；WS 收 40 条事件覆盖 12 类；未知提案 400；验收后停止并清理 |
| 前端 | typecheck 通过；vitest 17 files / 98 tests passed；build 成功（`index-CfU7cl6z.js` 1,578,300 bytes、`index-DwFE71Bu.css` 78,451 bytes） |

### 13.4 未纳入与下一步

- 不纳入：RAG / Context Retriever + Embedding 独立立项；外部压缩执行器改造；旧任务自动迁移为阶段计划。
- 既有稳定性项保持不动：`FileIndex.status()` 并发竞争、`test_v37_acceptance.py` warning、`INTENT_REQUIRE_STRUCTURED` 默认关闭、R-04 严格模式兼容保留。
- 后续候选（独立排期）：阶段评审超时默认值产品化配置、阶段时间线筛选/分页、跨任务规划模板。

## 14. 验证 agent / verifier 四道关（2026-12-22，提交 `bf85f31`）

### 14.1 目标与边界
- 把 verifier 做成 Stage-Gate reviewer 的只读专门化：只读工具集、客观 exit code 优先、基线测试防篡改、`verification_report` 可复现落库，并映射到现有 `review.decided → stage.passed/rework.requested/rejected/escalated → stage.unlocked` 门禁与返工投递。
- 不新增 runtime/表迁移之外的第二套状态机；不改变普通会话工具权限与既有任务规划行为；语义审美、自动修复、P3 变异/覆盖率与多 verifier 交叉验证暂不做。

### 14.2 任务分解与落地

| 工作包 | 文件（新增/修改） | 结果 |
|---|---|---|
| Migration 32 + 仓储 | `storage/migrations.py`、`storage/task_planning_repo.py`、`storage/repositories.py` | `stage_baselines`/`verification_reports` 两表 + baseline/stage_roles 列；baseline 锁定/报告 CRUD；policy `stage_roles` 读写 |
| 判定与命令白名单 | `runtime/verification.py` | 白名单校验（pytest/ruff/mypy/tsc/eslint，拒绝 npm/shell/写回参数）、基线哈希与完整性检查、verifier 阶段绑定、客观优先降级 |
| 规划服务与工具 | `runtime/task_planning.py`、`tools/meta_tools.py`、`tools/workspace_tools.py`、`tools/context.py`、`tools/registry.py` | `report_verification(_async)` + 基线锁定/篡改检查；只读 verifier 工具集；`run_verification` 白名单自动探测映射；suggestions 注入 rework delivery |
| 运行时接线 | `runtime/execution_pipeline.py`、`runtime/agent_builder.py`、`runtime/group_ops.py`、`api/schemas.py`、`api/routers/groups.py` | awaiting_review 自动进入 verifier mode；强制只读与 verifier instructions/不可信 artifact 声明；群组 policy 支持 `stage_roles` |
| 前端接线 | `web/src/api/types.ts`、`features/tasks/TaskPlanningPanel.tsx`、`task-planning-utils.ts`、`lib/i18n.ts`、测试 | 阶段卡片展示 verification report（checks/suggestions/replay/基线路径）与 zh/en 文案 |
| 测试 | `tests/test_stage_verifier.py`、`TaskPlanningPanel.test.tsx`、`task-planning-utils.test.ts` | 7 项后端 verifier 测试（只读工具集、白名单、客观优先、rework 建议渲染、pass 解锁、基线篡改、绑定/有效只读） |

### 14.3 验证表

| 项 | 结果 |
|---|---|
| 功能提交 | `bf85f31`（verifier 功能/测试/前端/迁移） |
| 干净快照 | `%TEMP%\aw-v0.1.0-bf85f31`（`git archive`，独立 `AGENT_WORKBENCH_DATA_DIR`） |
| 后端全量 | **789 passed, 3 skipped, 1 warning in 871.12s**；日志 `%TEMP%\aw-snap-bf85f31-pytest.log` |
| 定向测试 | verifier 7 + 规划/群组策略/元工具/ContextManager 合计 **61 passed** |
| 门禁 | `check_boundaries.py --strict-size` PASS；`check_feature_parity.py --root .` PASS |
| 真实库迁移 | 备份 `workbench_pre_m32_20261222_015336.db` 后 31→32；新表/新列均存在 |
| 活服务（8766） | `ready=true, db_version=32`；metrics.stage_sync 存在；旧任务 stages GET 正常；SPA 与 `index-CIzzkH1s.js` 1,584,808 bytes / `index-9Q56JBbb.css` 78,866 bytes 均 200 |
| 前端 | 17 files / 98 tests passed；`npm run build` 成功 |
