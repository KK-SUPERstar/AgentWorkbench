# AgentWorkbench 系统技术文档与实现方法（审阅版）

| 项 | 值 |
| --- | --- |
| 审阅对象 | `G:\aw-merge`（`agent-workbench` v0.1.0） |
| 基线提交 | `02b034a fix(core-arch): G1-G6 核心执行架构统一整改` |
| 文档日期 | 2026-12-21 |
| 编写依据 | 源码逐层阅读、`http://127.0.0.1:8766` 活服务实测（OpenAPI 145 path / DB migration 27 / 62 张表）、`qa/reports/` 四份真实执行报告 |
| 说明 | 本文只描述**当前代码真实行为**；与旧文档（如 `ARCHITECTURE-V2.md` 中“PySide6 UI”表述）冲突处，以本文与源码为准 |

> 工作树提示：当前有 14 个产品文件处于已整改未提交状态（依赖声明、8 个 5xx、状态机表外状态、审计失真等，详见 §11.3），本文已将其计入“当前行为”。

---

## 0. 一页速览

**AgentWorkbench 是什么**：Windows 本地优先的多会话 Agent 工作台。一个 asyncio 后端进程内运行多个相互独立的“会话（Session）”，每个会话绑定自己的模型/适配器、工作目录、系统提示词、工具权限与上下文；会话之间通过 SQLite 持久化的有向通信图自动接力或主动通信；所有工具调用、模型用量、外部副作用都有可审计记录。

**规模（实测）**

| 层 | 文件数 | 行数 | 说明 |
| --- | --- | --- | --- |
| Python 后端 `src/agent_workbench` | 143 | 29,627 | 核心 |
| 后端测试 `tests/` | 85 | 12,925 | pytest |
| Web 前端 `web/src`（TS/TSX） | 114 | 20,056 | React SPA，14 个 Playwright spec |
| 桌面壳 `frontend/lib`（Dart） | 53 | 19,658 | Flutter Windows 壳 |
| 数据库 | 62 张表 | migration 27 | SQLite WAL |
| REST API | 145 个 path / 167 个操作 | — | FastAPI 自动 OpenAPI |

**质量结论（2026-12-05 最终回归）**

- Hypothesis 属性/状态机/场景矩阵 54 例：51 passed / 1 skipped（Windows 无法建目录软链）/ 2 xfailed（有意红灯，D-03、D-04）。
- Schemathesis 契约扫描 167 操作：首轮 8 个 critical 5xx → 整改后 **critical = 0**，剩 132 项 medium 文档债。
- Playwright 真实浏览器：聊天生命周期（含停止/续跑/刷新恢复/重启恢复）+ 画布（含 CGC 缺失 503）2/2 通过。
- 已修复缺陷 17 项（D-01/02/05/06/09/10/11/12/14~19/21/22/23）；D-07 为观察项（重复只读调用无痕，不构成故障）；**未关闭 3 项行为问题 + 1 项文档债**：D-03、D-04、D-08、D-13/D-20（见 §11.4）。

---

## 1. 系统定位与能力边界

### 1.1 核心能力

- **多会话独立上下文**：同模型多会话、异构模型并行；全局并发推理上限默认 2（`DEFAULT_MAX_CONCURRENT_INFERENCE = 2`）。
- **四条 Agent 路线（`adapters/registry.py::AGENT_ROUTES` 显式登记）**：

  | id | 名称 | 状态 | 说明 |
  | --- | --- | --- | --- |
  | `pydantic_ai` | API Agent | 可用 | 自有模型 Key + Pydantic AI + 本地工具链 |
  | `web_playwright` | Web Agent | 可用 | 浏览器账号驱动真实网页聊天，本地工具按会话权限执行 |
  | `codex` | Native Agent | 可用 | 官方 codex app-server，ChatGPT 账号，自带 shell/patch/MCP |
  | `a2a` | A2A Agent | **预留不可用** | 只保留路线，`create_adapter` 抛 `AdapterNotAvailable` |

- **本地工具**：`list_files / read_file / search_files / write_file / apply_patch / run_command / git_status / git_diff / search_code / read_symbol / index_status`，以及 `codegraph_*`、`canvas_*`、协作/群组工具。
- **会话通信**：relay 自动接力 / active 主动通信，有向图（`collaboration_members/edges`）支持双向、顺序、循环、广播；持久化投递 + 去重 + 预算 + 异常状态。
- **任务实体**：Task / Turn / Delivery 三者分离，Task 有独立生命周期、参与会话、目标、预算、进度与验收。
- **可靠性**：SQLite WAL、事件溯源 outbox、崩溃恢复（`interrupted` / `uncertain` 不自动重放）、外部副作用幂等键、四类预算硬上限、执行守卫。
- **代码图谱与画布**：项目代码 → CGC 索引 → 业务思维导图文档，REST + 工具 + 前端画布三面对齐，revision 乐观锁。
- **两种运行形态**：
  1. **桌面模式**：Flutter 壳（`frontend/`）拉起独立后端进程（`python -m agent_workbench.api.server`），通过握手文件 `backend.json` 获取端口与随机 token；
  2. **Web 模式**：后端 `--web-dist` 直接托管构建好的 React SPA（`web/dist`），HTML 导航时注入 `window.__AW_BOOTSTRAP__={token,version,mode:'web'}`。

### 1.2 明确不做的边界

- 不承诺进程级安全沙箱；终端权限属于高风险能力，路径守卫不能约束任意 shell 命令。
- 不宣称所有外部副作用绝对幂等；没有 HTTP/API 写工具时 `server_idempotent` 只是预留分支。
- V1.0 只验收 API Agent 主链路；A2A 未实现。
- 桌面壳与 Web SPA 共用同一后端 API，没有第二套业务逻辑。

---

## 2. 技术栈与仓库结构

### 2.1 依赖基线（`pyproject.toml`，已含本轮整改）

| 组件 | 版本 | 用途 |
| --- | --- | --- |
| Python | `>=3.12,<3.13`（实测 3.12.16） | 运行时 |
| pydantic-ai-slim[openai,anthropic] | 2.77.0 | API Agent 执行引擎（仅出现在 `adapters/pydantic_ai.py` 与 `providers/`） |
| pydantic-ai-harness | 0.77.0 | FileSystem / Workspace / Compaction / Memory / ConversationStore |
| fastapi / uvicorn / websockets | 0.165.0 / 0.55.0 / 17.4 | REST + WS + 静态 SPA |
| aiosqlite | 0.22.1 | 异步 SQLite |
| httpx | 0.29.0 | 模型探测 / Codex 等 HTTP 调用 |
| mcp | 2.3.0 | `mcp_client.LocalMCPClient` 顶层导入所需（本轮补声明） |
| playwright | 1.55.0（`web-p0` extra） | Web Agent |
| Flutter / Dart | 3.50.1 / 3.14.0 | 桌面壳（`frontend/`，`material_ui ^1.1.0`） |
| `web/`（React SPA） | Vite + TypeScript | React 19、react-router-dom、zustand、@tanstack/react-query / react-virtual、@xyflow/react（画布/图谱）、Radix UI、Tailwind CSS v4、highlight.js、react-markdown；测试 Vitest + Playwright；构建产物 `web/dist` |

依赖锁定：`requirements.lock`（本轮由 `uv pip compile pyproject.toml` 重生成，41 → 182 行；旧 lock 缺 fastapi/uvicorn/websockets/mcp 及其传递依赖，干净环境会 500，即 D-01）。

### 2.2 仓库目录

```
G:\aw-merge
├─ src/agent_workbench/     后端主包（详见 §2.3）
├─ tests/                   pytest：85 文件 / 12,925 行
├─ web/                     React SPA 源码 + dist + e2e（Playwright 14 spec）
├─ frontend/                Flutter Windows 桌面壳
├─ api/  shared/  packaging/ 公共/打包脚本与共享资源
├─ scripts/                 启动器、验收脚本（run_live.ps1 / start-web.ps1 / acceptance_*）
├─ qa/                      本轮新增自动化测试工具链（Fake LLM / harness / hypothesis / schemathesis / reports）
├─ docs/                    历史架构、审计、画布设计文档（索引见 §13）
├─ artifacts/               真实验收证据（p0/、acceptance/）
├─ AGENTS.md / PROGRESS.md / README.md
└─ （大量 .tmp-* 临时文件与 t.db，属历史遗留，已在 .gitignore 部分忽略，建议评审时忽略）
```

### 2.3 后端分层与代码规模（实测）

| 目录 | 文件 | 行数 | 职责 | 约束 |
| --- | --- | --- | --- | --- |
| `api/` | 27 | 3,376 | FastAPI 装配、14 个 router、安全、webboot、日志、事件 | 只做协议转换，不写业务 |
| `application/` | 16 | 3,232 | `AppService` 门面 + services（canvas/session/task/harness/memory/collaboration/model/supervision） | 用例编排、事务边界 |
| `runtime/` | 32 | 8,267 | manager、session_worker、execution_pipeline、turn_lifecycle、control_plane、budget、guard、side_effects、group_ops、policy_engine、supervisor… | 不依赖任何 UI/HTTP |
| `adapters/` | 10 | 2,230 | `AgentAdapter` 契约 + 四条路线实现 | 只有这里碰模型 SDK |
| `providers/` | 6 | 1,403 | 模型 spec / factory / probe / retry / errors | 供应商逻辑不下沉 |
| `tools/` | 12 | 2,150 | 工具注册、权限门、workspace 守卫、patch、文件索引、canvas/codegraph/collab 工具 | 唯一工具出口 |
| `storage/` | 7 | 5,664 | migrations(1,133)、repositories(3,310)、database、event_log、subscriptions、canvas_repository | 所有写操作事务化 |
| `messaging/` | 3 | 406 | `DurableMessageBus`：SQLite 投递 + asyncio 唤醒 | 数据库为事实来源 |
| `security/` | 3 | 102 | DPAPI（ctypes 调 crypt32）+ CredentialStore + mask_secret | 密钥不落日志 |
| `codegraph/` | 9 | 1,105 | snapshot / integrity / isolation / cgc_gateway / cgc_worker / normalize / queries / contracts | 不 import api / runtime / 前端 |
| `domain/` | 4 | 598 | entities / enums / state_machines | 纯数据与规则 |
| `events/` | 2 | 228 | `catalog.py`：131+ 个 emit 点的事件登记表 | AST 测试强制全登记 |
| `utils/` | 4 | 120 | 脱敏、时间等 | — |

**依赖方向（硬规则）**：`api → application → runtime → adapters/providers/tools/codegraph → storage/domain`；`runtime/`、`storage/`、`application/`、`messaging/` 不得 import UI 或 FastAPI；`codegraph/` 不 import 前端 / router / RuntimeManager；模型 SDK 只出现在 `adapters/pydantic_ai.py` 与 `providers/`。

---

## 3. 总体架构

```
┌──────────────────────────── 客户端 ─────────────────────────────┐
│  Flutter 桌面壳 (frontend/, 19.6k 行)      React SPA (web/, 20k 行)  │
│   · 拉起后端进程 + backend.json 握手        · 经 app 壳 / stores /     │
│   · 探针 --page=0..6 / --capture           · api/client.ts 访问 REST   │
└───────────────┬───────────────────────────────────┬──────────────┘
                │ HTTP (127.0.0.1:随机端口/8766)      │ WS /events
                ▼                                   ▼
┌──────────────────────────── api/ (FastAPI) ─────────────────────┐
│  Bearer 鉴权 → 14 routers → AppService 门面 → 错误信封统一映射     │
│  webboot：SPA 注入 __AW_BOOTSTRAP__ + CSP；/events WebSocket      │
└───────────────────────────────────┬─────────────────────────────┘
                                    ▼
┌──────────────────────── application/ (用例层) ───────────────────┐
│  CanvasService SessionService TaskService HarnessService         │
│  MemoryService CollaborationService ModelService Supervision     │
└───────────────────────────────────┬─────────────────────────────┘
                                    ▼
┌──────────────────────── runtime/ (事件驱动多会话运行时) ──────────┐
│ RuntimeManager                                                     │
│  ├─ SessionWorker × N（每会话串行，Queue.get 阻塞、空闲零消耗）     │
│  │    └─ ExecutionPipeline → build_agent → AgentAdapter            │
│  │         ├─ ExecutionGuard（重复读守卫 / checkpoint / rollback）   │
│  │         ├─ SideEffectLedger（幂等键 / 策略 / uncertain）          │
│  │         └─ ToolRegistry（权限门 + middleware 台账）              │
│  ├─ DurableMessageBus（deliveries + 去重键 + asyncio 唤醒）        │
│  ├─ CollaborationOps / GroupOps（有向图 / 群组薄控制器）            │
│  ├─ TaskBudgetService / BudgetManager（四类硬上限）                │
│  ├─ EventBus + events/catalog（critical 先落 journal 再分发）      │
│  ├─ SignalHub / SubscriptionRuntime / Outbox / Supervisor          │
│  └─ 全局 Semaphore(2) 限制并发推理；watchdog 每 180s scan_pending   │
└──────┬──────────────┬──────────────┬──────────────┬──────────────┘
       ▼              ▼              ▼              ▼
  adapters/       tools/         codegraph/     storage/ + messaging/
  pydantic_ai     registry       snapshot       workbench.db (WAL, 62 表)
  web_playwright  workspace守卫  integrity      conversations.db (官方
  codex_native    file/patch     isolation      SqliteConversationStore)
  (a2a 预留)      canvas/collab  cgc_gateway    memory.db (memory service)
```

**三个设计原则（来自 `docs/ARCHITECTURE-V2.md`，代码已落实）**：

1. **统一 Adapter**：Runtime 不关心会话背后是 API 模型、Web 账号还是 Codex；差异由 `AgentAdapter` 吸收。
2. **事件驱动**：Agent 完成一轮即休眠，`SessionWorker` 阻塞在 `asyncio.Queue.get()`，新消息/投递到达才唤醒；禁止模型轮询、禁止额外调度模型。
3. **用户自定义有向拓扑**：投递关系是 SQLite 里的有向图，不写死。

---

## 4. 核心实现方法

### 4.1 会话调度：`RuntimeManager` + `SessionWorker`

- **入口**：`runtime/manager.py::RuntimeManager.start()` 负责进程级装配与启动恢复；`_wake(session_id)` 把会话放入/唤醒对应 worker。
- **每会话串行**：`SessionWorker` 独占一个 `asyncio.Queue` 与一个事件循环任务；同一会话同一时刻只执行一个 turn，天然保证会话上下文顺序。
- **全局背压**：`RuntimeManager.semaphore = asyncio.Semaphore(max_concurrent_inference)`，默认 2；跨会话并发推理受限，但不同会话的 worker 各自独立排队。
- **唤醒路径**：REST `POST /sessions/{id}/messages` → `AppService` 写 `messages`/`turns(queued)` → `runtime.enqueue_turn` → worker 队列；协作者完成后 `DurableMessageBus._notify(session_id)` → `_wake`。
- **补偿扫描**：`_watchdog_task` 每 `DEFAULT_IDLE_SCAN_INTERVAL`（默认 180s，环境变量 `AGENT_WORKBENCH_IDLE_SCAN_SECONDS` 可覆盖）调用 `scan_pending()`：只读 SQLite 补偿丢失的 asyncio 唤醒，不调用模型。
- **重启恢复（`start()` 内顺序执行）**：
  1. `repo.turns.mark_interrupted()`：上次未完成的 running turn → `interrupted`；
  2. `repo.turns.mark_running_tools_uncertain()`：running 工具 → `uncertain`；
  3. `repo.external_effects.mark_running_uncertain()`：`started` 外部副作用 → `uncertain`；
  4. `bus.recover_startup()`：`queued` 投递保留待投，`claimed/running` 投递降级 `uncertain`（不自动重放）；
  5. `repo.inbox.recover_startup()`：在途收件箱项标 `uncertain`；
  6. 发 `runtime: recovered_interrupted` 事件；人工经 `recovery_actions` 做 accept / discard / requeue（replay 必须显式 force）。

### 4.2 单轮执行管线：`runtime/execution_pipeline.py`（680 行）

一轮 turn 的完整生命周期：

```
用户消息 / 投递到达
  → SessionWorker 取 turn（turn_lifecycle: queued → running）
  → build_guard(turn)          读取 harness_settings，构造 ExecutionGuard(GuardConfig)
  → build_collaboration / group_context（若属于协作或群组）
  → ToolRegistry 过滤（权限 ∩ 群组 group_tool_policy）
  → build_agent(session, permissions, tool_policy)  组装 Pydantic AI Agent
  → adapter.send_message → run_agent：await agent.run_stream_events(...)
       逐事件：文本增量 → EventBus（text_delta，不逐条落库）
               FunctionToolCallEvent → tool_calls 记录（running）
               FunctionToolResultEvent → on_tool_result 落库（success/error/denied/uncertain/cancelled）
               usage → record_usage（本轮修复：inspect.isawaitable 兼容同步函数）
  → 预算检查（TaskBudgetService / BudgetManager）：>= 上限即暂停，写 budget_blocked/budget_events
  → guard 检查：重复只读 / 步数上限 → GuardBlockedError
  → finalize：turn → completed/failed/cancelled；写 messages、execution_events、model_output、usage
  → notify_manager_completed → 协作接力（仅 completed 触发）
```

实现要点：

- **适配器事件归一化**：`adapters/pydantic_ai.py::_run_inner` 使用 `agent.run_stream_events`，把 `PartStartEvent / PartDeltaEvent / FunctionToolCallEvent / FunctionToolResultEvent / AgentRunResultEvent` 翻译成统一 `AdapterEvent`（status / text_delta / tool_call / tool_result / completed / failed / cancelled）；`on_retry` 发 `adapter_retry`。
- **审计真实性（本轮整改 D-05/D-06/D-09）**：
  - 适配器没有结构化 payload 时，按文本判定：`Unknown tool name...` → `denied`，`[{type,loc,msg}]` 校验错误 → `error`，不再误记 `success`；
  - `record_usage` 为同步函数，原先 `await` 抛 `NoneType can't be used in 'await' expression` 导致 `harness_budget_usage` 不落库，现改为先调用再按 `inspect.isawaitable` 决定是否 await。
- **停止/取消**：`POST /sessions/{id}/stop` 通过 `ControlPlaneMixin` 取消该会话当前任务；`POST /contexts/{id}/cancel` 走 `service.runtime.cancel_context`；取消后 turn → `cancelled`，后续消息可继续新 turn（QA 已覆盖“停止后续跑”）。
- **已知缺口（D-04，未修）**：流被供应商截断时 `_run_inner` 只要收到 `AgentRunResultEvent` 就判 `completed`；需先确认各供应商正常结束标记语义再改，已用 `xfail(strict)` 锁定。

### 4.3 统一 `AgentAdapter` 契约（`adapters/base.py`）

```python
class AgentAdapter(ABC):
    def set_event_handler(self, handler: Callable[[AdapterEvent], None]) -> None: ...
    async def send_message(self, message: str) -> None: ...
    async def wait_for_completion(self) -> None: ...
    async def get_output(self) -> str: ...
    async def get_status(self) -> str: ...
    async def cancel(self) -> None: ...
```

- `adapters/registry.py::create_adapter` 显式路由：`pydantic_ai|api|""`、`codex`、`web_playwright`、`a2a`（抛 `AdapterNotAvailable`），未知类型也拒绝——新后端不会因 import 成功而静默出现。
- `adapters/pydantic_ai.py`：唯一使用 pydantic-ai 的文件。
- `adapters/web_playwright.py` + `web_browser.py` + `web_agent.py` + `web_profiles.py`：独立浏览器账号配置、DOM 信号综合判定“生成完成”（输入已发送 / 生成中 / 停止按钮消失 / 复制按钮可用），本地工具仍按会话权限执行。
- `adapters/codex_native.py` + `codex_app_server.py`：官方 codex app-server JSON-RPC；审批按会话权限自动裁决并逐条留痕；线程 id 持久化到 `sdk_bindings`，支持重启续聊。

### 4.4 模型供应商层（`providers/`）

- `specs.py` 定义供应商与模型规格；`factory.py` 把 `model_configs` 行转成 Pydantic AI Model；`probe.py` 做真实连接探测（`POST /models/probe`）；`retry.py` 定义可重试判定与退避；`errors.py`（872 行）做错误分类（超时/鉴权/限流/网络/协议…），供 `turn_errors.category` 与 UI 展示。
- API Key 只在 `secrets` 表以 DPAPI 密文存放，运行时 `CredentialStore.load` 解密到内存；`utils/redact.py` 统一脱敏日志。
- 跨模型切换：会话历史由官方 `SqliteConversationStore` 按 `session_id` 持有（`conversations.db`），换模型不重建历史。

### 4.5 工具系统（`tools/`）

- **单一登记表**：`tools/registry.py` 的 `ToolSpec(name, func, permission, summary, middleware…)` 是唯一真相；原先散落的权限内联判断已收敛。执行入口统一校验 `session.permissions.get(spec.permission, False)`，未授权直接拒绝并写 `tool_calls(denied)`。
- **权限等级**（`domain/enums.py`）：`read`（默认开）/ `write` / `terminal` / `dangerous`（默认关）；画布另有独立开关 `canvas_edit`（`canvas_patch` 需要它，未授权 403）。
- **权限只能收紧不能放大**：实测 `POST /sessions` 传入超出 Agent 默认权限的配置返回 400“权限提升需要独立授权”（`permission_grants` 表记录显式授权）。
- **群组生效权限（G3 统一）**：执行层与工具清单使用同一份 `effective permissions`（Agent/Session 权限与 `group_member_policy` 合并结果），避免“工具清单放开但执行层拒绝”的不一致。
- **middleware**：`tools/middleware.py` 在工具调用前后接入 `SideEffectLedger` 台账、读守卫回调 `on_read_advice`（只提示不失败）。
- **路径守卫**：`tools/workspace_tools.py` 的 `is_no_workspace_reason` 等函数拒绝工作区外路径；`apply_patch` 是唯一自实现工具（官方无 unified diff），执行前后仍走官方 `Workspace.read_text/write_text`。
- **文件索引**：`tools/file_index.py`（730 行）维护每工作区 SQLite 索引（`DEFAULT_INDEX_MAX_FILES=20_000`、单文件 512KB、刷新 2s、最多读 50k 行），支撑 `search_code / read_symbol / index_status`。

### 4.6 事件总线、事件目录与实时推送

- `runtime/events.py::EventBus`：进程内 pub/sub，`emit(kind, session_id, **payload)`。
- `events/catalog.py`：把 131+ 个 emit 点收成唯一登记表 `EventSpec(kind, category, critical, owner, recovery, summary)`：
  - `critical=True`（控制面）：必须先由 journal 同步落库（返回 seq）再分发，落库失败则丢弃分发并 stderr 留痕——封堵“EventBus 已派发但 SQLite 未写”的崩溃窗口；重启后订阅方按 `backfill_from_seq` 回放。
  - `critical=False`（观测面）：流式增量、UI 计数允许丢失。
  - `tests/test_event_catalog.py` 用 AST 扫描全部 `emit`，未登记即失败。
- `runtime/outbox.py::OutboxMixin`：控制面事件的持久化外发（`event_outbox`）。
- `runtime/signal_hub.py::CollaborationSignalHub`：协作信号状态中心，维护每个协作的成员状态、age/stale 判定与快照（`snapshot` / `signals_for_session`），供 UI 与监督消费。
- `api/events.py::EventHub`：把 `EventBus` 事件扇出到 WebSocket 客户端，同时把 `turn_* / tool_*` 事件镜像到 `agent` / `tool` 两类 JSONL 日志（流式 delta 除外）。每条推送载荷：
  `{"type":"event","kind","session_id","data","ts","occurred_at","event_id","seq","trace_id"}`。
  每客户端有界队列（maxsize 4000），溢出时发送 `resync` 让前端重取快照；服务端每 15s 发 `ping`；客户端可发 `{"type":"subscribe",...}` 动态改过滤条件。
- `api/routers/ws.py` 的 `/events?session_id=&kinds=`：先 `validate_local_headers`（Host/Origin 白名单，失败 4403）→ `check_ws_token`（query `token|access_token` 或 `Authorization: Bearer`，常量时间比较，失败 4401）→ session 不存在 4404 → `EventHub.serve`。

### 4.7 持久化消息总线（`messaging/bus.py`）

- 投递落 `deliveries` 表，唯一键 `(collaboration_id, source_turn_id, target_session_id)`，重复自动忽略；数据库是唯一事实来源，asyncio 事件只做唤醒加速。
- 状态迁移：`queued → claimed → running → completed | failed | uncertain`；`failed → queued` 可重试；`uncertain → queued | failed` 必须人工处置。
- `enqueue()` 写库后 `_notify()` 唤醒目标 worker；`recover_startup()` 把上次 `claimed/running` 投递降级 `uncertain`，不自动重放。

### 4.8 协作拓扑与群组会话

- **协作（`runtime/collaboration_ops.py`）**：
  - `collaboration_members` + `collaboration_edges(source→target, forward_mode)` 有向图；一个协作只选 `relay` 或 `active` 一种模式，避免重复触发。
  - relay 模式：turn 终态为 `completed` 才按出边投递；`failed/interrupted/cancelled/uncertain` 一律不接力。relay 不注册 `send_message` 工具；active 模式才注册。
  - 预算：`max_deliveries` 按协作全局计数（默认 `DEFAULT_MAX_DELIVERIES=20`），广播一次性产生多条投递仍受同一预算约束。
  - 终止节点：显式图中无出边的会话不再走旧版“回投发起者”兼容逻辑。
- **群组（`runtime/group_ops.py`，1,694 行）**：是**协作之上的薄控制器**（`GroupOpsMixin` 混入 `RuntimeManager`），复用 relay 协作、消息总线、SessionWorker、Task 预算与 EventBus，不另建执行器。成员仍是独立 Session（各自模型、角色提示词、私有上下文、权限、工作区）。表：`agent_groups / group_members / group_member_policy / group_routes / group_run_state / group_sessions / group_session_members / group_interjections`。
  - 创建群组 `POST /groups` 至少 2 名成员；`handoff=task` 必须带 `workspace_path`；`POST /groups/{id}/messages` 必须带 `sender_session_id`；支持用户插话（`group_interjections`）与群组结果裁决（`group_outcome`）。

### 4.9 Task、预算与监督

- **Task / Turn / Delivery 分离**：`tasks` 是完整工作；`turns` 是一次模型推理+工具执行；`deliveries` 是一次 Agent 间投递。三者独立 ID，`turns/deliveries/tool_calls/collaborations` 均带 `task_id`；`task_sessions` 关联参与会话。一个 Task 可包含多 Agent、多 Turn、多次 Delivery。
- **预算（`runtime/budget.py`）**：四类硬上限 `BUDGET_KEYS = (max_tokens, max_model_calls, max_wall_seconds, max_tool_calls)`；用量 `>=` 上限即触发（非 `>`）；触发后 `pause` 任务并写 `budget_blocked` + `budget_events`；没有永久 override，人工 `force_budget` 才能继续并留审计（`harness_budget_grants`）。`task_id` 只能经 collaboration/group 传入 turn（`session_worker` 读 `collab.task_id`；群组仅 `handoff=task` 建任务）。
- **Harness 预算与台账**：`harness_budget_accounts / usage / events / grants` 独立记账，本轮修复了 usage 未落库（D-09）。
- **监督（`runtime/supervisor.py` + `supervisor_integration.py` + `policy_engine.py` + `progress.py`）**：Supervisor 读取 `execution_events` 与预算/进度，产出策略建议；`GET/POST /supervisors` 管理配置（本轮加字段校验，坏输入 400 而非 500）。Supervisor 在 V1.0 范围内冻结为只读监督。

### 4.10 状态机（`domain/state_machines.py`）

五张合法迁移表：`session / turn / task / delivery / collaboration`。

| 实体 | 关键路径 | 终态 |
| --- | --- | --- |
| session | idle ⇄ queued/running/tool/paused，任一 → failed/ended，ended → idle（可复用） | — |
| turn | queued → running → completed/failed/interrupted/cancelled；interrupted → running/cancelled | completed/failed/cancelled |
| task | draft → queued → running ⇄ paused，→ completed/cancelled/failed；failed → queued/running | completed/cancelled |
| delivery | queued → claimed → running → completed/failed/uncertain；failed → queued；uncertain → queued/failed | completed |
| collaboration | running ⇄ paused → ended/failed | ended/failed |

- 当前定位（R1 约束）：`check_transition` **只告警不阻断**，不改变既有写路径；`tests` 已改为穷举闭包 + 与枚举（SessionStatus/TurnStatus/DeliveryStatus/CollaborationStatus）一致性校验，修复了 delivery.queued 曾允许 `cancelled` 的“表外状态”（D-02）。
- 后续演进方向：告警清零后再讨论升为硬约束。

### 4.11 外部副作用幂等（`runtime/side_effects.py`）

- **稳定键**：`v2:<scope>:<tool>:<canonical_args_hash>`；`scope` 优先 `delivery:<id>`，否则 `turn:<id>`；`canonical_args` 去掉 `retry_safe` 等非语义字段后规范化哈希。
- **策略（`policy_for`）**：

  | 工具/命令 | 策略 | 复用 |
  | --- | --- | --- |
  | `write_file`、`apply_patch` | `local_cache` | 同键可直接复用结果 |
  | 只读命令（`is_read_only_command` 判定；`>`、`Out-File` 等重定向视为写） | 不入库（READ_ONLY） | — |
  | 非只读 `run_command` / 外部写 | `uncertain_only` | **不缓存**，结果未知一律 `uncertain`，禁止静默重放 |

- 记录表 `external_effects` 保存幂等键、参数哈希、执行状态、策略、尝试次数与人工处置；启动恢复把 `started` 置 `uncertain`。
- 诚实边界：没有 HTTP/API 写工具时 `server_idempotent` 分支只是预留，不得宣称“所有外部副作用绝对幂等”。

### 4.12 执行守卫（`runtime/guard.py` + `harness_checkpoints`）

- `GuardConfig`：`enabled=True`、`checkpoints_enabled=True`、`max_steps=0`（不限制）、`repeat_tool_threshold=3`；从 `harness_settings` 读取，`enabled:false` 是回滚开关。
- 只拦两类“无进展循环”：
  1. **内容证据**：同一读取目标（`read_file` / `read_symbol`）+ 同一内容摘要连续出现 `threshold` 次；
  2. 旧规则：同指纹重复且上次无进展。
- 命中抛 `GuardBlockedError`（turn 失败并写 `turn_errors` + `harness_guard_events`）；`on_read_advice` 仅在工具返回里附建议，不直接失败。
- 断点/回滚：`harness_checkpoints`（单文件上限 64KB）记录检查点，支持 `policy_version`。

### 4.13 上下文与记忆

- **会话历史**：官方 `pydantic_ai_harness.conversation_store.SqliteConversationStore`（`runtime/conversation.py::ConversationManager` 封装，独立 `conversations.db`）；`load_bound` 绑定 `sdk_bindings`（如 Codex 线程 id）。
- **上下文压缩**：`runtime/agent_builder.py` 复用官方 `TieredCompaction(ClearToolResults → SummarizingCompaction(keep_messages=12, preserve_first_user_message=True))`。
- **记忆**：`runtime/memory.py::MemoryService` 封装官方 `SqliteMemoryStore`（`memory.db`），三层作用域：
  - 项目记忆 `project-<id>/workbench/MEMORY.md`；
  - 共享任务记忆 `task-<task_id>/workbench/MEMORY.md`；
  - 会话记忆 `session-<session_id>/workbench/MEMORY.md`。
  每轮注入项目/任务背景（`agent_builder` 中 `deps.memory_context` 追加到 instructions，并声明“当前工具结果与用户指令优先”）；任务轮次完成自动追加交接摘要；授权与访问审计见 `memory_spaces / memory_grants / memory_workgroup_members / memory_access_log`；`application/services/memory.py` 提供 CRUD 与状态化接口（本轮修复条目不存在 500、`offset` 溢出 500，D-10/D-23）。
- **上下文清单**：`context_manifests` 记录每轮注入的上下文摘要（任务/记忆/技能等），供审计。

### 4.14 断线、超时与强杀恢复

| 场景 | 行为 |
| --- | --- |
| 流式中断/超时/500 | `providers/errors.classify` 归类 → turn `failed` → `turn_errors` 落库（`GET /sessions/{id}/errors` 返回 `{items, latest}`，`latest` 含 `category`/`turn_id`）→ 会话回到 `idle` 可继续发新消息 |
| 用户停止 | `POST /sessions/{id}/stop` 取消当前 turn → `cancelled`，会话可继续 |
| 刷新页面/重启后端 | 历史消息、turn、工具表从 SQLite 重放；进行中 turn 重启后为 `interrupted`，不自动重放 |
| 外部副作用在途 | `started` → `uncertain`，只能人工 accept / discard / requeue（显式 force） |
| 投递在途 | `claimed/running` → `uncertain`；`queued` 由启动扫描与 180s watchdog 补偿 |

---

## 5. 数据模型

### 5.1 SQLite 文件分工

| 文件 | 位置（数据目录） | 内容 |
| --- | --- | --- |
| `workbench.db` | `<data-dir>/data/workbench.db` | 主业务库，62 张表，WAL 模式，Migration 27 |
| `conversations.db` | 同目录 | 官方 `SqliteConversationStore` 的模型消息历史 |
| `memory.db` | `<data-dir>/memory/memory.db` | 官方 `SqliteMemoryStore` 记忆 |
| `index/<hash>/index.db` | 每工作区 | 文件/符号索引 |

数据目录默认 `%LOCALAPPDATA%\AgentWorkbench`（可用 `--data-dir` 或 `AGENT_WORKBENCH_DATA_DIR` 覆盖；注意应用会在其下再建一层 `data/`）。

### 5.2 62 张表按域分组（活库实测）

| 域 | 表 |
| --- | --- |
| 身份与配置（9） | `agents`, `model_configs`, `secrets`, `settings`, `permission_grants`, `harness_settings`, `memory_settings`, `memory_grants`, `subscription_wake_grants` |
| 会话与轮次（16） | `sessions`, `turns`, `messages`, `turn_errors`, `turn_verifications`, `tool_calls`, `session_events`, `session_inbox`, `session_subscriptions`, `session_deletions`, `session_wake_ledger`, `archived_session_memories`, `conversations`, `conversation_messages`, `sdk_bindings`, `context_manifests` |
| 协作与投递（5） | `collaborations`, `collaboration_members`, `collaboration_edges`, `deliveries`, `event_outbox` |
| 任务与预算（7） | `tasks`, `task_sessions`, `budget_events`, `harness_budget_accounts`, `harness_budget_events`, `harness_budget_grants`, `harness_budget_usage` |
| 群组（8） | `agent_groups`, `group_members`, `group_member_policy`, `group_routes`, `group_run_state`, `group_sessions`, `group_session_members`, `group_interjections` |
| 记忆（4） | `memory_entries`, `memory_spaces`, `memory_workgroup_members`, `memory_access_log` |
| 执行审计与恢复（5） | `execution_events`, `external_effects`, `recovery_actions`, `harness_checkpoints`, `harness_guard_events` |
| 代码图谱与画布（7） | `codegraph_workspaces`, `codegraph_generations`, `codegraph_jobs`, `canvas_documents`, `canvas_revisions`, `canvas_operations`, `canvas_views` |
| 迁移元数据（1） | `schema_migrations` |

### 5.3 关键关系（简化 ER）

```
agents 1──N sessions 1──N turns 1──N tool_calls / turn_errors
               │            └──N execution_events
               ├──N session_events / session_inbox / session_subscriptions
               └──N deliveries ──N collaborations 1──N collaboration_members / collaboration_edges
tasks 1──N task_sessions N──1 sessions
tasks 1──N turns / deliveries / budget_events / harness_budget_*
agent_groups 1──N group_members / group_sessions / group_routes / group_interjections
codegraph_workspaces 1──N codegraph_generations 1──N codegraph_jobs
canvas_documents 1──N canvas_revisions / canvas_operations / canvas_views
```

- 所有迁移在 `storage/migrations.py` 的 `MIGRATIONS: list[(version, sql)]` 中按版本顺序执行，事务化；`workbench.db` 实测 `max(version)=27`。
- 所有仓储在 `storage/repositories.py`（3,310 行，按聚合拆分 `SessionRepository / TurnRepository / TaskRepository / ModelRepository / ...`）；事务边界由 `storage/database.py` 统一管理；`application/` 不直接拼 SQL（R2.3 已做 SQL 下沉）。

---

## 6. 代码图谱与项目画布（横切能力）

### 6.1 定位

画布不是孤立模块，而是“代码事实 → 业务思维导图”的横切链路：`codegraph/`（纯逻辑，9 文件 1,105 行）→ `application/services/canvas.py`（用例，668 行）→ `storage/canvas_repository.py` → `api/routers/canvas.py`（12 端点）+ `tools/canvas_tools.py`（工具）+ `web/src/features/canvas/*`（React 视图）。数据落在 Migration 27 的 7 张 `codegraph_* / canvas_*` 表。

### 6.2 关键实现方法

| 关注点 | 实现 | 文件 |
| --- | --- | --- |
| 快照边界 | 白名单扩展名过滤；强制排除 `.git / node_modules / .venv / *.db / *.pem / *.key / id_rsa*`；拒绝软链；manifest 记录 sha256；TOCTOU 以“扫描时哈希 + stale 标记”兜底 | `codegraph/snapshot.py` |
| 完整性校验 | 空项目 → `EMPTY`；非空但解析不到任何 `File/Function` → 拒绝发布（不允许用空图谱覆盖旧代） | `codegraph/integrity.py` |
| DB 隔离 | `verify_db_binding` 拒绝全局 `%USERPROFILE%\.codegraphcontext` 与非 `aw_` context | `codegraph/isolation.py`（**生产路径零调用**，见 D-03） |
| CGC 接入 | `cgc_gateway.py` + `cgc_worker.py`（554 行）独立进程/独立 venv 调 CGC 0.6.13；缺失或失败抛 `ProviderUnavailable("CGC 未安装或未配置（503 CGC_UNAVAILABLE）")` | `codegraph/cgc_gateway.py`、`application/services/canvas.py` |
| 索引作业 | `CanvasService.request_index` → 后台 `_run_index_job`：snapshotting → indexing → validating → 原子 publish → 投影为 loading 文档；进度经事件与 `codegraph_jobs` 可查 | `application/services/canvas.py` |
| 文档模型 | 事实层节点 `origin=cgc_static` 只读（`nodesConnectable=false`，禁止 add/rename/delete 事实关系）；业务节点 `origin=user/agent_proposed`；`business_child` 必须单根树，删除非空子树需 cascade（服务端校验） | `canvas_repository.py`、`canvas.py` |
| 乐观锁 | 所有修改走 `repo.cas_document`（基于 revision 的 CAS），并发冲突 409；每次修改写 `canvas_operations` 与 `canvas_revisions` | `storage/canvas_repository.py` |
| 补丁操作 | `canvas_patch` 支持 `add_business_node / rename_business_node / remove_business_node / undo_last`；需 `canvas_edit` 权限（独立开关，未授权 403） | `tools/canvas_tools.py`、`canvas.py` |
| 双向引用 | 消息 `MessagePayload.canvas_refs` 最多 10 个；服务端 `validate_canvas_refs` 核验过期/跨会话/未知节点 → 409；metadata 持久化 | `application/services/canvas.py`、`messages` |
| 前端 | `RightDock` 共用容器（检查器 / 项目画布页签）；`CodeGraphView` / `MindMapView`（React Flow）/ `SourcePreview`（禁 `dangerouslySetInnerHTML`）/ `GraphToolbar` / `graph-layout.ts`；`open_intent=true` 且当前会话才自动切页签 | `web/src/features/canvas/*` |

### 6.3 已知差距

- 本机未安装真实 CGC，`qa` 只验证到“CGC 缺失 → 503 provider_unavailable”与假/降级路径；真实“成功索引”路径未在本轮验收（`docs/canvas/architecture.md` 记录 G0 阻塞 B1/B2/B3：CGC 当前只返回 Repository 级事实）。
- D-03：`verify_db_binding` 已实现但未接线，属于架构改动，需评审后接入 `canvas.request_index`。

---

## 7. API 与实时协议

### 7.1 总体约定

- **基地址**：`http://127.0.0.1:<port>`（活服务 8766）。本地回环监听。
- **鉴权**：全部 REST router 统一挂 `Depends(make_http_dependency(state.token))`，`Authorization: Bearer <token>`，失败 401；WebSocket `/events` 单独校验（见 §7.3）。
- **错误信封**：`{"error": {"code": "...", "message": "...", "trace_id": "..."}}`；`api/app.py` 统一异常映射：

  | 异常 | HTTP | code |
  | --- | --- | --- |
  | `KeyError` | 404 | `not_found` |
  | `ValueError` | 400 | `invalid_request` |
  | `PermissionError` | 403 | `forbidden` |
  | `ProviderUnavailable`（本轮新增） | 503 | `provider_unavailable` |
  | Pydantic 校验失败 | 422 | — |

- **OpenAPI**：`/openapi.json`；活服务实测 145 path / 167 操作（87 read + 80 write）。

### 7.2 端点分布（按 tag，实测）

| tag | 操作数 | 代表接口 |
| --- | --- | --- |
| memory | 29 | 记忆条目 CRUD、空间、授权、访问日志、工作组成员 |
| tasks | 25 | `POST/GET /tasks`、`/tasks/{id}/usage`（扁平 `{turn_count,total_tokens,model_calls,tool_calls,...}`）、`/tasks/{id}/budget`、`/tasks/{id}/budget-events`、`/tasks/{id}/execution-control`、`/tasks/{id}/budget-requests` |
| sessions | 23 | 建/删/改会话、`messages`、`tool-calls`、`errors`、`stop`、`cancel`、`contexts/{id}/cancel`；删除后读接口返回 404 |
| groups | 19 | `POST /groups`（≥2 成员；`handoff=task` 必须带 `workspace_path`）、`/groups/{id}/messages`（必须带 `sender_session_id`） |
| collaboration | 15 | 协作创建/成员/边/启停/投递查询 |
| canvas | 12 | 索引 GET/POST、documents CRUD、source、view、expand、relations、search |
| settings | 12 | 全局设置、`/harness/guard/events?session_id=`（limit ≤ 500）、harness 设置 |
| system | 10 | `/health`（pid、db_version、web_mode 等）、`/system/heartbeat`、诊断、shutdown、crash |
| models | 9 | 模型配置 CRUD、`/models/probe`；删除被引用模型 400；字段边界见 `api/schemas.py`（`context_limit ∈ [1000, 10_000_000]`、`max_output ∈ [1, 1_000_000]`、`timeout_s ∈ (0, 3600]`） |
| supervisors | 9 | 监督配置 CRUD（校验 `name/model_config_id/target_session_ids`） |
| accounts | 8 | Web 账号与 Codex 账号登录/状态 |
| agents | 7 | Agent 默认权限与配置 CRUD |
| messaging | 5 | 收件箱/投递相关 |
| （无 tag） | 1 | `/` 根信息（HTML 导航时返回 SPA） |

> 说明：`GET /harness/budget/events` 不存在（404），预算事件在 `/tasks/{id}/budget-events` 与 `/settings` 域；`POST /sessions` 必须带 `agent_id` 或 Agent 已授权。

### 7.3 实时事件（WebSocket）

- 连接：`ws://127.0.0.1:<port>/events?token=<token>[&session_id=...][&kinds=a,b]`。
- 服务端由 `EventHub.serve` 推送 `EventBus` 事件，载荷固定为 `{"type":"event","kind","session_id","data","ts","occurred_at","event_id","seq","trace_id"}`；客户端可发 `subscribe` 改过滤；服务端每 15s `ping`，慢客户端队列（4000）溢出发送 `resync` 触发重取快照；前端 `web/src/app/socket.ts` 断线自动重连并重取快照（Playwright 已验证 `Connected` 状态与恢复）。

---

## 8. 前端架构

### 8.1 React SPA（`web/`，114 文件 / 20,056 行）

- **目录**：`app/`（App.tsx、connection.ts、socket.ts、shell/AppShell、Sidebar、StatusBar、TabBar、TopBar、GlobalDialogs、NavItems…）、`api/`（client.ts、endpoints.ts、queries.ts、types.ts、ws.ts）、`stores/`（app.ts、canvas.ts、events.ts）、`features/`（canvas、console、groups、memory、scaffold、sessions、settings、supervision、system、tasks、topology、workbench）、`components/`、`events/`、`lib/`、`styles/`、`test/`。
- **页面路由**：`/settings`、`/workbench/{sess_id}`、`/groups`、`/tasks`、`/topology`、`/memory`、`/supervision`、`/console`（默认英文 UI）。
- **设计约束**：UI 只通过 `AppStore` / `api/client.ts` 访问后端，不直连；画布共用 RightDock（检查器 / 项目画布）；分隔条可调宽度（aria-label `Resize session sidebar` / `Resize inspector`）；命令面板 `Control+k`。
- **测试**：`web/playwright.config.ts`（baseURL 取 `AW_WEB_URL`）+ 14 个 spec（smoke/shell/lifecycle/groups/tasks/memory/settings/timeline/topology/supervision/agent-sidebar/composer-states/qa-chat/qa-canvas）。本轮新增 `qa-chat.spec.ts`（建会话→发消息→流式→停止→续跑→刷新→重启恢复）与 `qa-canvas.spec.ts`（画布 CRUD + revision 409 + 越权 403 + CGC 缺失 503）。

### 8.2 Flutter 桌面壳（`frontend/`，53 文件 / 19,658 行）

- Flutter 3.50.1 / Dart 3.14.0，组件入口 `material_ui ^1.1.0`（禁止再 `package:flutter/material.dart`）。
- 主 isolate 只做界面；网络与调度在后端 Python 进程；Release 产物 `frontend/build/windows/x64/runner/Release/agent_workbench_ui.exe`；探针 `--page=0..6`、`--capture=<dir>`、`--probe=font`。
- 与 Web SPA 共用同一后端；本轮未对 Flutter 壳做 UI 自动化（诚实声明）。

---

## 9. 安全设计

| 面 | 机制 | 边界/限制 |
| --- | --- | --- |
| 凭据加密 | `security/dpapi.py` 用 ctypes 调 Windows `CryptProtectData / CryptUnprotectData`（附加熵 `AgentWorkbench:v1:dpapi`），密文存 `secrets`；`CredentialStore` 运行时解密到内存；`mask_secret` + `utils/redact.py` 日志脱敏 | 仅 Windows 可用（非 win32 抛错）；按当前 Windows 用户绑定 |
| 本地 API 鉴权 | 随机 `secrets.token_urlsafe(32)`（未传 `--token` 时生成）；HTTP Bearer + WS token 全量常量时间比较；`validate_local_headers` 校验 Host/Origin | 仅面向本机回环，不是多用户服务 |
| Web 托管 | `webboot.py`：SPA 注入随机 token 的 `__AW_BOOTSTRAP__` + CSP；仅 `Accept: text/html` 的 UI 路径返回 HTML；目录浏览 `browse_roots` 仅授权根 | 避免把 token 暴露给任意网页 |
| 工具权限 | 默认只读（`read=True`，`write/terminal/dangerous=False`）；会话不能越过 Agent 默认权限（400）；画布编辑独立 `canvas_edit` | 终端是高风险能力，路径守卫不约束任意 shell |
| 路径守卫 | `workspace_tools.is_no_workspace_reason` 拒绝工作区外路径；官方 `Workspace.run`（`WindowsWorkspaceBackend`）执行终端 | 只约束文件工具与工作区根 |
| 代码图谱隔离 | `codegraph/isolation.py::verify_db_binding` 拒绝全局 `~/.codegraphcontext` 与非 `aw_` context；快照排除敏感文件 | **未接线**（D-03） |
| 数据隔离 | 画布/消息/记忆按 session 隔离；删除会话后读接口 404；删除被引用模型 400 | — |
| 沙箱 | 无进程级沙箱；提醒不要在工作区放无关凭据 | 明确声明 |

---

## 10. 运行与部署

### 10.1 活服务实测（2026-12-21）

| 项 | 值 |
| --- | --- |
| 地址 | `http://127.0.0.1:8766/`（8765 被另一项目 `G:\a2a-python-main` 的 mcp bridge 占用） |
| 进程 | PID 26684，`ready`，`db_version 27`，`web_mode true` |
| API Token | `aw-live-20261205-token`（由启动参数传入） |
| 数据目录 | `%LOCALAPPDATA%\AgentWorkbench\data`（应用内再建 `data\workbench.db`） |
| Web Dist | `G:\aw-merge\web\dist` |
| CGC exe | `%LOCALAPPDATA%\AgentWorkbench\tools\cgc-venv\Scripts\cgc.exe` |
| 日志 | `%TEMP%\aw-live-server.log` / `aw-live-server-err.log` |
| 验证 | `GET /`（`Accept: text/html`）→ 200，613 字节，`<title>AgentWorkbench</title>`，含 `__AW_BOOTSTRAP__` |

### 10.2 启动方式

```powershell
# 推荐：一键启动（会自动清理 8766 端口，读真实数据目录）
powershell -File G:\aw-merge\scripts\run_live.ps1

# 手工等价命令（独立进程，不随会话退出）
$env:PYTHONUTF8 = '1'
$env:AGENT_WORKBENCH_DATA_DIR = "$env:LOCALAPPDATA\AgentWorkbench\data"
$env:AGENT_WORKBENCH_CGC_EXE = "$env:LOCALAPPDATA\AgentWorkbench\tools\cgc-venv\Scripts\cgc.exe"
Start-Process -FilePath 'G:\AgentWorkbench\.venv\Scripts\python.exe' `
  -ArgumentList '-m','agent_workbench.api.server','--port','8766','--token','aw-live-20261205-token','--web-dist','G:\AW-MERGE\web\dist' `
  -WorkingDirectory 'G:\AW-MERGE' -WindowStyle Hidden
```

- `agent_workbench.api.server` CLI 参数：`--host(127.0.0.1) --port(0=系统分配) --token(空=自动生成) --parent-pid --data-dir --log-dir --handshake <backend.json> --web-dist --shutdown-timeout(10s) --log-level(warning)`。
- 前端构建：`cd web; npm run build`（产物 `web/dist`）；Flutter 构建：`flutter build windows --release` 到 `frontend/build/windows/x64/runner/Release/agent_workbench_ui.exe`；`start-gui.cmd` 启动桌面端。
- 环境变量：`AGENT_WORKBENCH_DATA_DIR`、`AGENT_WORKBENCH_IDLE_SCAN_SECONDS`（默认 180）、`AGENT_WORKBENCH_MAX_PARALLEL_TOOLS`（4）、`AGENT_WORKBENCH_CGC_EXE`。
- 停止：`Stop-Process -Id <pid>`；`POST /system/shutdown`（需 token）。

---

## 11. 质量保障与测试

### 11.1 仓库原生测试

- `tests/`：85 文件 / 12,925 行 pytest（含 `test_event_catalog.py` AST 强制登记、状态机闭包、群组、画布、Codex、Web Agent 等）；运行需独立数据目录：`$env:AGENT_WORKBENCH_DATA_DIR="$env:TEMP\aw-dev"; .\.venv\Scripts\python.exe -m pytest -q`。
- `tests/` 的验收红线（AGENTS.md §6）：不允许 Mock 当端到端；不允许 HTTP 200 当模型能力验证；不允许“服务可用”冒充“模型执行中”；不允许静默重放 `uncertain`；不允许日志/数据库明文出现 API Key。

### 11.2 本轮新增的四套自动化工具链（`G:\aw-merge\qa\`）

| 组件 | 作用 | 入口 |
| --- | --- | --- |
| Fake LLM Server | 本地模拟 `/v1/chat/completions`（SSE/非流式）+ `/__control/*`；消息内联 `[[S:scenario]]` 切场景：normal, tool_call, tool_chain, illegal_tool, bad_args, duplicate_call, timeout, disconnect, truncate, error_500, error_400, budget_burn, slow, empty | `qa/fake_llm/server.py` |
| 隔离环境 harness | 每 label 一套独立 data-root / workspaces / logs / evidence / 随机端口；`up|down|status`、`smoke`、`diag` | `python -m harness.env up --label web` |
| Hypothesis 套件 | 领域不变量（状态机闭包/预算/权限）、代码图谱不变量、供应商 13 场景矩阵、有状态 API（随机 5 步） | `qa/hypothesis/` |
| Schemathesis 契约扫描 | read/write 两阶段，排除 `/system/shutdown`、`/system/crash`、`/models/probe`、`/web-accounts*`、`/codex/accounts/login*`；报告 JUnit/JSON/HTML | `qa/schemathesis/` |
| Playwright QA + 既有 e2e | 真实浏览器走主链路与画布 | `web/e2e/qa-*.spec.ts` |
| 一键入口 | `qa/run-all.ps1 -Label web [-Only hypothesis|schemathesis|playwright]` | `qa/README.md` |

### 11.3 最终回归结果（2026-12-05，`qa/reports/回归报告.md`）

| 套件 | 用例 | 结果 | 耗时 |
| --- | --- | --- | --- |
| Hypothesis 全量 | 54 | **51 passed, 1 skipped, 2 xfailed** | 286s |
| ├ 领域不变量 | 24 | 24 passed | 4s |
| ├ 代码图谱不变量 | 15 | 13 passed + 1 skip（Windows 不能建目录软链）+ 1 xfail（D-03） | 8s |
| ├ Fake LLM 场景矩阵 | 13 | 12 passed + 1 xfail（D-04 截断流） | 200s |
| └ 有状态 API | 2 | 2 passed（3 组随机 5 步） | 29s |
| Schemathesis（145 path / 167 操作） | — | **0 critical**；6 类 medium（ST103/204/205/201，共 132 项文档债） | ~3min |
| Playwright | 2 | 2 passed | 78s |

**已修复缺陷（17 项，14 个产品文件；D-07 为观察项无需修复）**

| ID | 问题 | 修复 |
| --- | --- | --- |
| D-01 | `mcp` 未声明、lock 缺核心依赖 | `pyproject.toml += mcp==2.3.0`；`requirements.lock` 用 `uv pip compile` 重生成 |
| D-02 | `delivery.queued` 允许表外 `cancelled` | `state_machines.py` 去掉；测试改穷举闭包 |
| D-05/D-06 | 幻觉工具、非法参数被记 `success` | `execution_pipeline.py` 文本判定 → `denied` / `error` |
| D-09 | 同步 `record_usage` 被 await，用量不落库 | `inspect.isawaitable` 兼容 |
| D-10/D-23 | memory 条目不存在 500；offset 溢出 500 | `KeyError→404`；`offset le=1_000_000` |
| D-11/D-12/D-14~D-19 | tasks/budget、整型溢出、contexts/cancel、supervisors、heartbeat、tasks 外键、models 溢出、删除被引用模型 共 8 个 critical 5xx | 逐端点存在性校验 / `Depends(get_log)` / 字段边界 / 外键捕获 → 400/404/422 |
| D-21 | 删除会话后读接口仍 200 | sessions 读接口校验存在 → 404 |
| D-22 | CGC 缺失 canvas index 返回 500 | `ProviderUnavailable → 503 provider_unavailable` |
| — | 两处 5xx 之外的状态机/审计一致性问题 | 同上 |

### 11.4 仍未关闭（有意的红灯，已用 `xfail(strict)` 锁定）

| ID | 问题 | 现状与建议 |
| --- | --- | --- |
| **D-03** | `codegraph.isolation.verify_db_binding` 已实现但生产路径零调用 | 架构改动：需评审后接入 `CanvasService.request_index`；修复后测试会 XPASS 强制更新状态 |
| **D-04** | 供应商截断流被当作成功（收到 `AgentRunResultEvent` 即 `completed`） | 需先确认真实供应商正常结束标记语义，避免把正常 EOF 误判为失败 |
| **D-08** | 模型配置弱校验（空 `base_url/model_id` 可入库） | 改动影响既有建模型流程，待产品确认 |
| **D-13/D-20** | OpenAPI 132 项 medium 文档债（缺 summary/2xx 响应描述等） | 不影响运行，纳入接口文档治理 |

### 11.5 未覆盖（诚实声明）

- 真实 CGC 索引未在本机跑通（只验证 503 语义与降级路径）；真实外部供应商（OpenAI/Anthropic）未打真实网络；Flutter 桌面壳未做 UI 自动化。
- Web Agent / Codex Native 的深度链路由仓库原生 pytest 覆盖，本轮 QA 工具链未重复覆盖。

---

## 12. 审阅关注点与风险清单

按优先级给出建议评审时追问的点：

**P1（需决策/排期）**

1. **D-03 codegraph 隔离校验未接线**：`verify_db_binding` 形同虚设，全局 `~/.codegraphcontext` 风险仍在；接线点明确（`canvas.request_index`），属小改动但涉及生产路径，建议本轮评审拍板。
2. **D-04 截断流语义**：截断流当前记成功，会导致“静默丢输出”；需要按供应商定义结束标记后再改，避免误伤正常 EOF。
3. **CGC 真实索引未验收**：画布“成功索引”主路径只有单元/契约证据，G0 的 B1/B2/B3 阻塞需排期。

**P2（治理项）**

4. **D-08 模型配置弱校验**：空字段入库会在首次调用时变成运行期错误；影响既有建模型流程，需产品确认是否收紧。
5. **`codegraph/` 定位**：其文档与实现必须与 `application/services/canvas.py` 保持“横切链路”一致，避免被误当作孤立模块；旧文档 `ARCHITECTURE-V2.md` 仍写 PySide6，建议标记归档或更新。
6. **仓库卫生**：根目录大量 `.tmp-*`、`t.db` 与未提交工作树（14 个文件 + `qa/`）应在评审后整理提交，避免审阅基线漂移。
7. **状态机“只告警不阻断”**：是 R1 的有意约束，但意味着非法迁移目前只留日志；建议给出升级为硬约束的门槛（告警清零）。

**P3（工程债/澄清）**

8. **OpenAPI 132 项文档债**：补齐 summary / 2xx 响应，便于外部集成与自动化测试。
9. **单写者约束**：AGENTS.md 规定一棵树只能有一个写入者、验收在提交快照上跑；QA 的 `qa/.run` 产物与真实数据目录必须隔离（已有独立 data-root）。
10. **沙箱边界**：无进程级沙箱、终端权限高风险、DPAPI 仅 Windows——属于明确设计边界，需在对外说明中保留。
11. **`recording`/超时等默认值**：`DEFAULT_IDLE_SCAN_INTERVAL=180s`、`max_concurrent_inference=2`、`DEFAULT_MAX_DELIVERIES=20`、`repeat_tool_threshold=3`、`max_steps=0`（不限制）——评审确认是否符合预期。

---

## 13. 参考文档索引

| 文档 | 内容 |
| --- | --- |
| `README.md` / `AGENTS.md` / `PROGRESS.md` | 定位、开发纪律、阶段进度与恢复指引 |
| `docs/ARCHITECTURE-V2.md` | 统一 Adapter、事件驱动 Runtime、有向拓扑（注意 UI 表述已过时） |
| `docs/RELIABILITY-P0.md` / `RELIABILITY-P1.md` | 强杀/uncertain 恢复、幂等边界、Task 预算、Migration 5 |
| `docs/ADR-SESSION-CENTRIC.md` / `DATA-MODEL-SESSION-CENTRIC.md` | Session-Centric、事件日志、收件箱、Migration 8 |
| `docs/MEMORY-AUDIT.md` | 三层记忆与跨模型上下文 |
| `docs/SESSION-EXECUTION-ENVIRONMENT.md` / `SIGNAL-HUB.md` | 会话执行环境、信号中心 |
| `docs/WEB-AGENT.md` / `V1.1-WEB-SESSION-AGENT.md` / `CODEX-NATIVE.md` | Web Agent、Codex Native 接入 |
| `docs/canvas/architecture.md` / `operations.md` / `acceptance.md` / `cgc-compatibility.md` | 画布与实际实施差异、CGC 兼容性 |
| `docs/audit/CORE-ARCHITECTURE-UNIFICATION-2026-12-05.md` | G1–G6 核心执行架构统一整改（基线提交 `02b034a`） |
| `docs/audit/*.md` | 各轮验收、门禁、消息架构审计、群组修复记录 |
| `qa/README.md` + `qa/reports/{覆盖矩阵,缺陷报告,整改记录,回归报告}.md` | 自动化测试工具链与真实执行结论 |