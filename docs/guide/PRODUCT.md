# AgentWorkbench 产品说明

> 适用版本：`0.1.0`（当前 `main`）。本文说明「是什么 / 解决什么问题 / 边界在哪里」，具体操作见 [USER-GUIDE.md](USER-GUIDE.md)。

## 1. 产品定位

AgentWorkbench 是 **Windows 本地优先的多会话智能 Agent 工作台**：

- 一个后端进程（FastAPI + asyncio）管理多个独立 Session，每个 Session 有独立的模型、工作区、系统提示词、上下文、工具与权限；
- 主交互界面是 Web UI（`web/`，React + Vite），后端可直接托管构建产物；仓库同时保留 Flutter 桌面壳（`frontend/`）与打包配置；
- 重点不是「再做一个聊天框」，而是把 **多 Agent 协作、任务规划、阶段门禁、事件审计、人工/Agent 审批、上下文与记忆** 做成可追溯、可恢复的工程系统；
- 所有运行数据默认在本机 `%LOCALAPPDATA%\AgentWorkbench`，与源码和用户仓库分离；模型密钥使用 Windows DPAPI 加密保存，不进入普通日志/导出。

## 2. 解决的问题

| 痛点 | AgentWorkbench 的做法 |
|---|---|
| 单会话上下文有限，复杂任务做不完 | Task 统一管理目标、参与会话、预算、多 Turn / 多 Delivery；群组与 relay 自动接力 |
| 多 Agent 互相聊天不可控 | 有向协作拓扑、每会话串行 worker、持久化投递、预算与暂停/停止；群组是薄控制器，复用同一 Runtime |
| Agent 直接改计划、标准漂移 | 不可变基线 + 版本化；Agent 只能提案；审批通过才生效；stage 绑定稳定 `plan_item_id`，criteria 生成时快照 |
| 「谁审、凭什么审」说不清 | 审批策略 + 只读审批者 + 事件流（谁提、谁批、理由、时间）；人类保留 veto |
| 执行过程黑盒 | `execution_events`、`plan_events`、`stage_events`、`tool_calls`、`external_effects` 留痕 |
| 强杀/断网后状态不明 | SQLite WAL、`uncertain` 不自动重放、启动恢复与人工处置；外部副作用幂等键 |
| 长任务上下文溢出 | ContextManager 分层压缩、pinned facts、预算控制、90% 保护与阻断冷却 |

## 3. 核心概念

- **Session（会话）**：一个 Agent 实例，绑定模型配置、工作区、提示词、工具权限与会话记忆。
- **Agent / ModelConfig**：可复用的 Agent 模板与模型配置；Session 创建时保存模型快照，切换模型后历史保留。
- **Collaboration（协作）**：有向拓扑下的多会话消息流；relay（自动接力）与 active（主动通信）两种模式。
- **Group（群组）**：协作之上的薄控制器，持有成员目录、目标、最大轮次、共享工作区与运行状态（`active/paused/stopped/ended`）。
- **Task（任务）**：完整工作单元，关联多个 Session、多个 Turn 与 Delivery，有目标、预算、进度、验收与规划。
- **Plan 基线 / Stage（阶段）**：Task 的「做什么」与「怎么推进」两层账本；详见 [PLANNING-APPROVAL.md](PLANNING-APPROVAL.md)。
- **成员结构化意图**：`role / goal / scope / done_criteria / handoff_rule`；其中 `role` 是业务人设（提示词视角），与系统阶段角色 `stage_roles` 正交。
- **审批者（Agent Reviewer）**：被指定的只读审计会话，可在白名单/策略内代行判断类审批，不能修改规则、不能自批、不能绕过硬门禁。

## 4. 能力地图

### 4.1 会话与模型
- 多模型配置、同模型多会话、异构模型切换；API Agent（Pydantic AI）、Web Agent（Playwright）、Native Agent（Codex app-server）。
- 流式输出、工具调用记录、停止、后台执行、断线/强杀恢复。
- 项目记忆、共享任务记忆、会话记忆；ContextManager 压缩与注入审计。

### 4.2 工具与权限
- 本地工具：文件读写/搜索、补丁、终端、代码索引/符号、Git 状态/差异、验证执行等。
- 默认只读；写入、终端、危险操作需显式开启；工具调用经过路径守卫与权限校验。
- Verifier 只读白名单：`read_file` + `run_verification` + `report_verification`，命令仅允许 pytest/ruff/mypy/tsc/eslint 白名单。
- 审批 Agent 同样只读，只额外允许 `decide_task_baseline` 等审批工具。
- **权限审批与 scope**：会话级布尔权限（`read/write/terminal/dangerous`）之外，已实现通用权限申请/审批流（Phase 1a）与 scope 生效（Phase 1b）：批准后 `permission_grants.scope_json` 限定 `write_file`/`apply_patch`/`read_file` 的路径范围；受限 scope 下直接拒绝 `run_command`；撤销/过期实时生效，`tool_calls` 记录 `grant_id` 与中途撤销标记。

### 4.3 群组与协作
- 有向通信边、广播/顺序/循环；群组自动接力、@ 指定成员、暂停/继续/停止、最大轮次与预算。
- 成员结构化意图与意图信号：`blocked / need_info / handoff`；阻塞类信号暂停接力等待人工处理。
- 群组内业务角色 `role` 与阶段角色 `stage_roles`（producer/reviewer/verifier/auditor）分离；阶段角色仅作只读隔离等策略元数据，实际 stage 绑定由阶段计划决定。

### 4.4 任务规划与阶段门禁
- 人类不可变基线（版本只追加）；Agent 可提交自主 v1 提案或对已生效基线的增量提案。
- 任务级 `approval_policy`：`human_only`（默认）/ `agent_reviewer` / `auto`；`requires_human_approval=["baseline"]` 强制人工。
- 手动且幂等地从 approved 基线生成 stage；`stage.plan_item_id` 稳定引用，`exit_criteria` 生成时快照。
- Artifact → 独立 verifier → pass/rework/reject；因果一致性检查；push 门禁与 `auto_push_on_pass` 默认关闭；人类可 revert。
- 两本事件账本：`plan_events` 管规划变更，`stage_events` 管执行推进，通过 `plan.stage_generated` / `plan_item_id` 衔接。

### 4.5 审计与可观测
- `plan_events`、`stage_events`、`execution_events`、`tool_calls`、`external_effects`、`verification_reports`；
- 结构化审批事件字段：`approved_by`、`approver_session_id`、`proposer_session_id`、`approval_policy`、`reason`；
- 健康检查 `/system/health`、日志目录、指标 `/system/metrics`（含 compaction 等）。

## 5. 明确的边界与非目标

1. **不承诺进程级安全沙箱**：终端权限可执行任意命令，路径守卫只能限制工具层，不能约束 shell 命令内部行为；不要把无关敏感凭据放进工作区。
2. **确定性门禁不可被 Agent 推翻**：`producer ≠ reviewer`、push gate、基线不可变、只读隔离等由规则引擎/运行时硬约束执行，不属于任何审批者可修改的「规则配置」。
3. **高风险权限留人**：`terminal / dangerous`、`external_ack_full_history`、`auto_push_on_pass` 等配置由人决定；Agent 审批只覆盖判断类、低风险场景。
4. **当前未实现**：`agent_consensus` / `agent_arbitrator` 多审批者共识/仲裁；RAG/Retriever；D-3 跨轮写冲突启发式；混合路线（API + Codex/Web 同场）协作取证；权限审批 Phase 2（agent_reviewer 接低风险白名单）。
5. **历史文档不是现状**：`docs/audit/`、`docs/harness/`、`docs/migration*/` 保留当时验收证据；当前操作以 `docs/guide/` 与 `AGENTS.md` 最新章节为准。