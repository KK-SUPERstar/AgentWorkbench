# AgentWorkbench

Windows 本地优先的多会话智能 Agent 工作台：多模型会话、群组协作、双层任务规划、阶段门禁、只读 Agent 审批者、上下文/记忆与完整审计。一个后端进程（FastAPI + asyncio）管理所有 Session；主要交互界面为 React Web UI，仓库同时保留 Flutter 桌面外壳。

> 当前版本 `0.1.0`，数据库 schema **36**（2026-12-22）。  
> 已有能力与边界见 [产品说明](docs/guide/PRODUCT.md)；操作见 [使用说明](docs/guide/USER-GUIDE.md)；开发见 [开发说明](docs/guide/DEVELOPER-GUIDE.md)；运维见 [运维说明](docs/guide/OPERATIONS.md)。

## 核心能力

- **多会话与模型**：每个 Session 独立模型、工作区、提示词、上下文与工具权限；支持 API Agent（Pydantic AI）、Web Agent（Playwright）、Native Agent（Codex app-server）；API Key 经 Windows DPAPI 加密。
- **本地工具与权限**：文件读写/搜索、`apply_patch`、终端、Git、验证执行等；默认只读，写/终端/危险权限需显式开启；工具调用有 `tool_calls` / `execution_events` 审计。
- **群组与协作**：有向协作拓扑、relay 自动接力 / active 主动通信、@成员、暂停/继续/停止、预算；群组是薄控制器，复用同一 Runtime 与消息总线；成员支持结构化意图与业务角色 `role`。
- **双层任务规划**：不可变基线版本 + 稳定 `plan_item_id` 的 stage 执行；Agent 可提案但不能直接改写人类基线；阶段生成手动且幂等。
- **审批策略与只读审批者**：任务级 `approval_policy`（`human_only` 默认 / `agent_reviewer` / `auto`）、`requires_human_approval=["baseline"]` 人工 veto；只读审批者只能调用只读审计工具 + `decide_task_baseline`（accept / reject / escalate），不能自批、不能改规则。
- **阶段门禁与验证**：独立 verifier 只读隔离，以退出码为权威，强制 producer ≠ reviewer；因果一致性校验；push 门禁可审计；`auto_push_on_pass` 默认关闭；人工可 revert。
- **上下文与记忆**：项目/任务/会话记忆；ContextManager 分层压缩、pinned facts、90% 保护与阻断冷却。
- **可靠性与恢复**：SQLite WAL、持久化投递去重、Task 四类预算硬上限、外部副作用幂等键、强杀恢复、`uncertain` 不自动重放、人工处置留痕。
- **可观测**：`plan_events` / `stage_events` / `execution_events` / `verification_reports`；健康检查与指标接口。

> **边界**：通用权限申请 / 按 scope 的写授权 / 权限审批队列（以及“大老板 Agent”设想）目前只是设计讨论，尚未实现；当前已实现的是 task 级基线 `approval_policy` 与只读基线审批者。详见 [规划与审批](docs/guide/PLANNING-APPROVAL.md)。

## 快速开始

要求：Windows、Python 3.12、Node.js/npm（构建 Web 前端）。

```powershell
# 1) 安装后端（已有 venv 可跳过）
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 2) 构建 Web 前端
cd web
npm install
npm test -- --run
npm run build          # 产物位于 web/dist
cd ..

# 3) 启动后端并托管 Web UI（token 自定，仅本机使用）
.\.venv\Scripts\python.exe -m agent_workbench.api.server `
  --host 127.0.0.1 --port 8766 `
  --token <local-token> `
  --web-dist .\web\dist
```

浏览器打开 `http://127.0.0.1:8766/`。健康检查：`GET /system/health`（携带 `Authorization: Bearer <local-token>`）。

前端开发模式：`cd web; npm run dev`，`/api` 代理到 `AW_BACKEND_URL`（默认 `http://127.0.0.1:8765`）。

运行数据默认位于 `%LOCALAPPDATA%\AgentWorkbench`（可用 `AGENT_WORKBENCH_DATA_DIR` 或 `--data-dir` 重定向），与源码和用户工程隔离。Flutter 桌面外壳仍可通过 `start-gui.cmd` 启动打包产物（需先 `cd frontend; flutter build windows --release`）。

## 验证与门禁

```powershell
# 后端测试（务必使用独立数据目录，勿碰活库）
$env:AGENT_WORKBENCH_DATA_DIR="$env:TEMP\aw-dev"
.\.venv\Scripts\python.exe -m pytest -q

# 前端
cd web
npm test -- --run
npm run build
cd ..

# 仓库门禁
.\.venv\Scripts\python.exe scripts\check_boundaries.py --strict-size
.\.venv\Scripts\python.exe scripts\check_feature_parity.py --root .
.\.venv\Scripts\python.exe scripts\scan_producer_reviewer_conflicts.py --db <db-path>
```

## 文档导航

| 文档 | 内容 |
|---|---|
| [docs/README.md](docs/README.md) | 文档总入口与现有设计/契约/历史审计索引 |
| [产品说明](docs/guide/PRODUCT.md) | 定位、核心概念、能力地图与边界 |
| [使用说明](docs/guide/USER-GUIDE.md) | 启动、会话、群组、规划、审批、角色、记忆、FAQ |
| [规划与审批](docs/guide/PLANNING-APPROVAL.md) | 基线/阶段、事件流、`approval_policy`、只读审批者、权限审批设计边界 |
| [开发说明](docs/guide/DEVELOPER-GUIDE.md) | 架构分层、模块职责、数据流、迁移、测试、门禁、提交流程 |
| [运维说明](docs/guide/OPERATIONS.md) | 启动与健康检查、备份恢复、升级迁移、发布与安全清单 |
| [AGENTS.md](AGENTS.md) | 开发纪律、不可违反的边界、最新变更记录 |
| [docs/audit/V0.1.0-FOLLOWUPS-2026-12-21.md](docs/audit/V0.1.0-FOLLOWUPS-2026-12-21.md) | 阶段验收与真实测试/迁移记录（含 Migration 36） |

## 目录

```text
src/agent_workbench/   后端：api / application / runtime / adapters / providers / tools /
                       messaging / storage / events / security / codegraph
web/                   React + TypeScript + Vite Web UI（主界面）
frontend/              Flutter 桌面外壳（保留/打包）
tests/                 后端 pytest 套件
scripts/               门禁、迁移验证、验收脚本
docs/                  说明文档（guide/）与架构/契约/历史审计
```