# AgentWorkbench 开发说明

> 面向开发者与接手者。先读 [../../AGENTS.md](../../AGENTS.md) 的纪律章节，本文给出当前代码地图与落地流程。

## 1. 技术栈

| 层 | 技术 | 位置 |
|---|---|---|
| 后端 | Python 3.12、FastAPI、uvicorn、aiosqlite、Pydantic AI 2.77 | `src/agent_workbench/` |
| 主前端 | React 19 + TypeScript + Vite 8 + Tailwind 4 + TanStack Query + Zustand + xyflow | `web/` |
| 桌面外壳（保留） | Flutter 3.50 / Dart 3.14，打包后由 `start-gui.cmd` 启动并托管后端 | `frontend/` |
| 存储 | SQLite（WAL），主库 + 会话库；迁移纯 SQL/幂等 | `src/agent_workbench/storage/` |
| 测试 | pytest（asyncio auto）、Vitest + Testing Library、Playwright | `tests/`、`web/src/**/*.test.tsx` |

版本与依赖锁定见 `pyproject.toml`、`requirements.lock`、`web/package.json`；前端运行时通过后端注入的本地 bootstrap token 访问 API。

## 2. 目录结构

```text
src/agent_workbench/
├── api/            # FastAPI 路由（routers/）、App 组装、WS hub、web 静态托管、鉴权
├── application/    # 用例服务（AppService、SessionService、TaskService、CollaborationService…）
├── domain/         # 实体与枚举（Task、Session、Group、Turn、Delivery…）
├── runtime/        # 执行核心：RuntimeManager、SessionWorker、ExecutionPipeline、群组/协作 ops、
│                   # 规划、verifier、上下文、预算、恢复、安全策略
├── adapters/       # AgentAdapter 实现：PydanticAI、Web Playwright、Native/Codex 等
├── providers/      # 模型供应商配置 → 模型实例
├── tools/          # 工具注册、权限/路径守卫、规划/群组/验证/终端等工具
├── events/         # 事件 catalog、EventBus、交付/订阅规则
├── messaging/      # 持久化投递与唤醒
├── storage/        # SQLite 迁移（migrations.py + SQL）、仓储、规划专用 repo
├── security/       # Windows DPAPI 凭据、路径守卫
├── codegraph/      # 代码索引与符号检索
└── utils/
web/src/
├── api/            # REST/WS client、endpoints、types
├── app/            # 路由、连接状态、布局与守卫
├── events/         # WS 事件 dispatcher
├── features/       # workbench / sessions / groups / tasks / memory / settings / canvas / topology 等
├── components/     # 通用 UI 组件
├── lib/            # i18n（中英）、工具函数
frontend/           # Flutter 桌面外壳（历史与保留能力）
scripts/            # 门禁、迁移/扫描、验收脚本、发布辅助
tests/              # 后端 pytest 套件（按领域分文件，如 test_task_planning.py）
docs/               # 说明文档（guide/）与历史设计/验收（其余目录）
```

## 3. 架构原则

1. **统一 Adapter**：Runtime 不关心会话背后是 API 模型、Web 账号还是本地执行器；差异由 `AgentAdapter` 吸收（`send_message / wait_for_completion / get_output / get_status / cancel` 与统一事件）。
2. **事件驱动**：每会话一个 `SessionWorker` 串行队列，空闲不调模型；消息/完成事件经 `EventBus` 与持久化投递唤醒，SQLite 是事实来源。
3. **单一写入拓扑**：`collaboration_members` / `collaboration_edges` 有向图；完成只按出边投递；relay 与 active 共用消息总线。
4. **群组是薄控制器**：`runtime/group_ops.py` 复用 relay、消息总线、Worker 与 Task 预算；不新建执行器。接力只由数据库 `completed` 轮次触发。
5. **模块边界**：
   - `runtime/`、`storage/`、`application/`、`messaging/` 不依赖任何 UI 框架；
   - 模型 SDK 只在 `adapters/` 与 `providers/`；
   - planning/stage 的 SQL 集中在 `storage/task_planning_repo.py`（任务字段 setter 在 `repositories.py`），`runtime/` 不写裸 SQL；
   - 前端展示与输入只经 `api/`，不直接拼后端地址。
6. **安全与恢复默认值**：默认只读、fail-closed、`uncertain` 外部操作不自动重放、API Key 不落普通日志、`auto_push_on_pass` 默认关闭。

## 4. 关键数据流

### 4.1 一次会话 Turn

```text
REST/群组消息 → delivery 入队 → SessionWorker 唤醒
  → ExecutionPipeline 组装上下文（项目/任务/会话记忆 + ContextManager 压缩）
  → AgentAdapter 流式输出 / 工具调用
  → 工具守卫（权限、路径、side_effects 幂等键、预算）
  → 事件写 execution_events / tool_calls / external_effects
  → turn 终态；若为群组且 completed，GroupOps 计算下一发言者并投递
```

### 4.2 任务规划与阶段

```text
create_task_plan / propose_plan_update → plan_events + plan_items
  → approval_policy 分支（human_only / agent_reviewer / auto）
  → 人类或指定只读审批者决策 → plan_baselines.approval_status
  → 人工手动生成 stages → stage.planned + plan.stage_generated
  → artifact / review.requested / verification report
  → review.decided（pass / rework / reject）→ push gate → 可选 auto push
```

- `stage_events` 是阶段执行唯一真相；`stage_projection` / `stage_artifacts` / `stage_reviews` 是投影，可 `rebuild_projection` 重建。
- 写入事件使用乐观并发 `expected_stream_version`；冲突由 API 映射为 409。
- 事件总线 emit 时必须过滤 payload 中与 envelope 重复的 `kind/session_id/event_id`（有真实 EventBus 回归测试）。

### 4.3 数据库迁移

- 迁移定义在 `storage/migrations.py`，当前 schema 版本 **36**（Migration 36：`approval_policy` / `approver_session_id` / `requires_human_approval`）。
- 所有迁移要求幂等（按 `db_version` 推进）；真实库迁移前必须停服务并备份，先在副本演练。
- 不可变约束用数据库触发器兜底（如 `trg_plan_baselines_immutable`、`trg_plan_baselines_source_immutable`），不只是应用层检查。
- 自动生成/手写迁移验证脚本参见 `scripts/`（如 `verify_migrations*`，以实际文件为准）与 `docs/audit/` 中对应小节。

## 5. 常用开发命令

```powershell
# 后端测试：必须使用独立数据目录，禁止碰活库
$env:AGENT_WORKBENCH_DATA_DIR="$env:TEMP\aw-dev"
G:\AgentWorkbench\.venv\Scripts\python.exe -m pytest -q
# 定向
G:\AgentWorkbench\.venv\Scripts\python.exe -m pytest tests/test_task_planning.py tests/test_stage_verifier.py -q

# 前端
cd web
npm test -- --run
npm run build          # tsc --noEmit && vite build → web/dist
npm run lint
```

门禁脚本（提交前跑，均以仓库根为工作目录）：

```powershell
G:\AgentWorkbench\.venv\Scripts\python.exe scripts\check_boundaries.py --strict-size
G:\AgentWorkbench\.venv\Scripts\python.exe scripts\check_feature_parity.py --root .
G:\AgentWorkbench\.venv\Scripts\python.exe scripts\scan_producer_reviewer_conflicts.py --db <db-path>
```

- `check_boundaries.py`：模块边界、文件规模、事件 kind 注册、循环依赖；
- `check_feature_parity.py`：后端路由与前端调用对齐，避免“后端有、界面无入口”；
- `scan_producer_reviewer_conflicts.py`：只读扫描历史 verifier/producer 冲突（活库与备份都可扫）。

## 6. 改动工作流

1. **先读**：`AGENTS.md`、相关 `docs/guide/`、对应领域代码与测试；确认没有未提交改动。
2. **设计与边界**：新增事件 kind 必须进 `events/catalog.py`；涉及权限/门禁时先确认规则归属（确定性规则不给 Agent 审批者）。
3. **后端**：实体/迁移 → repository → service/runtime → API → 事件 catalog → 测试；保证幂等、事务化与 fail-closed。
4. **前端**：`api/types.ts` + `endpoints.ts` → 组件/hook → i18n 中英文 → Vitest；需要时同步 E2E。
5. **迁移校验**：停服备份 → 在副本上跑迁移 → 校验行数/约束/关键字段；不要直接对活库试错。
6. **全量验证**：定向 → 全量 pytest → 前端 test + build → 三个门禁；改动核心逻辑必须全量 pytest。
7. **文档同步**：更新 `AGENTS.md` 最新小节、对应 `docs/guide/` 文档与 `docs/audit/V0.1.0-FOLLOWUPS-2026-12-21.md`（记录真实命令、数字、边界）。
8. **提交**：一个工作包一个 commit，功能与 lint 修复分开；提交信息写清模块与迁移号；如需更新活服务，按 [OPERATIONS.md](OPERATIONS.md) 停服备份后重启并验证 health、SPA 与关键流程。

## 7. 开发红线

- 不创建子 Agent（除非用户明确要求只读监督）；验收在干净提交快照上跑；
- 不用 Mock/HTTP 200 冒充端到端验收；界面改动必须真实启动验证；
- 不绕过门禁（扩大白名单/豁免）；
- 不在日志、数据库明文、导出配置中写 API Key；测试用独立 `AGENT_WORKBENCH_DATA_DIR`；
- 不静默重放 `uncertain` 外部操作；只读角色不注册写工具；producer 不得自批/自审；
- 不把「权限申请 / scope 授权 / 大老板 Agent」设计讨论写成已实现；当前已实现的只有 task 级 `approval_policy` 与只读基线审批者。