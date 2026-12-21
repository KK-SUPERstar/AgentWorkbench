# AgentWorkbench 核心执行架构统一整改设计与验收（G0-G6）

分支：`fix/core-architecture-unification`（基线 main@590d03b）
日期：2026-12-05

## 一、G0 审计结论（10 项问题定位）

| # | 问题 | 证据（文件:行号） | 状态 |
|---|---|---|---|
| 1 | 重复任务会话创建 | group_ops.py:254-267 直造 Session，绕过 create_session（丢模型快照/workspace 校验/worker 注册/事件） | **G1 已修** |
| 2 | 重复工作区绑定 | group_ops.py:259 裸传；set_group_workspace:613-621 只改群组行不下发成员 | **G2 已修** |
| 3 | 群组权限与 SessionDeps 不一致 | execution_pipeline.py:263 用原始 session.permissions，registry 用 effective（含 group_tool_policy） | **G3 已修** |
| 4 | 群组工作区≠成员工作区 | set_group_workspace 不下发；create_group_v3 未传时各成员落 default_workspace | **G2 已修** |
| 5 | 模型请求失败整轮失败 | pydantic_ai._run_with_retry 重发整棒；conversation 复用致原话重复注入 | **G4 已修** |
| 6 | 重试重发原始指令 | API 路径 UserPromptNode 每次追加 prompt → 重试输入出现两次 | **G4 已修** |
| 7 | 群组消息来源混淆 | 首位复述原话进入接力；_relay_context_header 不区分任务上下文/接力消息 | **G6 已修** |
| 8 | 检查点无法精确恢复 | harness_checkpoints 生产零写入；恢复靠"最后完成轮+会话历史"近似 | G5 部分（重试闸门已修；检查点持久化为后续增量） |
| 9 | 跨轮次副作用去重失效 | 重试新建 delivery → scope 变 → 稳定键变 → 工具重执行；重试绕过 uncertain 闸门 | **G5 已修（闸门）** |
| 10 | 前端后端状态不一致 | PATCH 权限绕过提权闸门（grants 分叉）；canvas_edit 授权端点拒绝 | **G3 已修（PATCH）** |

## 二、统一设计

### 执行上下文（G1）
- direct/task/group_member 三种 context 共用 `SessionService.create_session`：
  Agent 解析 → 路线/模型校验 → resolve_workspace → 权限计算+提权闸门 →
  overrides/tool_policy → Session 落库 → grant 审计 → Web 绑定 → worker 注册 → 事件。
- 隔离单位 = Session 行（历史/权限/工作区/预算/取消信号按 session_id 独立）。

### 工作区与授权（G2/G3）
- 工作区唯一入口 `resolve_workspace`（expanduser+resolve+mkdir+is_dir 校验）；
  群组切换同步成员（各自 revoke 旧授权、绑定新工作区），运行中成员拒绝切换。
- 有效权限 = session.permissions ∪ group_tool_policy（仅群组内生效）∪ grants；
  ToolRegistry 过滤与执行层 SessionDeps 同一来源；PATCH 权限走 grant 审计。

### 分级重试（G4）
- L1 模型请求级：SDK 无法安全单请求重试（conversation 重注入）→ 可恢复失败映射
  INTERRUPTED（人工续跑），不自动重发原话。
- L2 工具级：只读工具瞬时故障有限自动重试（既有台账）；确定性错误不重试。
- L4 轮次级：群组接力重试保留（RetryContextBuilder 携带持久化原始输入）。
- 重试预算：群组 retry_count；退避 + 运行中/取消检查。

### 检查点与副作用（G5）
- 重试/恢复前过不确定副作用人工核验闸门（`_recovery_blocked_reason`）。
- uncertain 外部操作禁止自动重放。

### 群组消息（G6）
- 原始任务上下文（持久化）与当前接力消息逻辑分离；
- 接力头显式声明"任务上下文按需引用，原始指令不复述不重投"。

## 三、验收矩阵

| 验收项 | 方式 |
|---|---|
| 群组成员会话经统一服务创建（模型快照/worker 注册） | 单测 + 群组创建 e2e |
| 群组工作区切换下发成员 + 运行中拒绝 | 单测 |
| 执行层与 registry 同源 effective 权限（群组放大后 write 可执行） | 单测 |
| PATCH 权限落 grant 审计 | 单测 |
| 可恢复请求失败 → INTERRUPTED（非 FAILED） | 单测 |
| 重试前 uncertain 闸门（有未核验副作用 → blocked） | 单测 |
| 接力头分离任务上下文/接力消息 | 单测 |
| 全量回归无破坏 | pytest -q |

## 四、迁移策略

无数据库迁移——复用既有表（sessions/permission_grants/codegraph_jobs/
external_effects）。行为变更全部在服务层与运行时层。