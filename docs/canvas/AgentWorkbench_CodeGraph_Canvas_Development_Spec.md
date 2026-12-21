# AgentWorkbench V2 · AI 驱动的代码图谱与会话画布

**开发实施规格书 / v1.0**  
日期：2026-12-04 ｜ 面向开发 Agent ｜ 适用：Windows 本地 Web 工作台

**交付目标：** 用户在现有会话中提出代码架构分析、调用关系分析或项目思维导图需求，Agent 按需调用图谱工具，真实分析当前工作区，并在会话右侧自动打开可交互画布。用户可以选择节点、展开依赖、定位源码、编辑业务规划，并将所选内容作为下一条会话指令的结构化上下文。画布不替代会话、代码执行器或群组编排器。

---

## 0. 给开发 Agent 的总指令（可直接执行）

在 `AgentWorkbench-V2` 当前实际开发分支的最新基线上实现本规格。先核查 Git 状态、现有实现及测试基线，再创建独立分支 `feat/session-codegraph-canvas`。不重建 Runtime，不另建聊天页面，不另造前端图形引擎，不替换现有文本索引，不擅自改写其他业务模块。以 CodeGraphContext（下称 CGC）为唯一外部代码图谱引擎，复用现有 React Flow、FastAPI、ToolRegistry、EventBus、WebSocket 与 SQLite 迁移体系。

按 G0–G6 逐阶段实现、测试和提交。不得用硬编码节点、假接口、固定演示 JSON 或随机图谱替代真实 CGC 集成；测试夹具只能用于测试。G0 若存在版本/平台/权限阻塞，提交可复现证据和修正方案，不得静默降级或伪造通过。其余不受阻功能可继续开发，但不得宣布全功能完成。最终必须以真实 Python/TypeScript 小仓库及当前 AgentWorkbench 仓库进行验收，提交源码、测试、迁移、运行文档、屏幕截图与日志，未经用户授权不得推送 main、合并或发布。

## 1. 现状锚点与决策

### 1.1 已核对的仓库入口

2026-12-04 通过 GitHub 读取 `KK-SUPERstar/AgentWorkbench-V2` 的 main 文件树（tree SHA `7bb566dc33873d94164b2a3abc3f2dadd4eacfd8`，不是 commit SHA）及部分源码。以下为已确认存在的接入点。实施前以本地 HEAD 重新核对签名，本文新增文件和接口是目标设计，不声称已经实现。

| 真实路径 | 接入要求 |
|---|---|
| `web/src/features/workbench/WorkbenchPage.tsx` | 现有 direct 会话页面，已有 conversationId=`direct:${activeId}`，复用中间对话区域 |
| `web/src/features/workbench/InspectorPanel.tsx` | 已有右侧检查器、ResizeHandle、inspectorVisible/Width 偏好；改为右侧容器的一个页签，保留所有旧功能 |
| `web/src/features/topology/TopologyCanvas.tsx` | 已采用 `@xyflow/react`；复用渲染技术与主题，不复用 Agent 拓扑业务状态 |
| `web/package.json` | 已有 React、React Flow (`@xyflow/react`)、Zustand、TanStack Query、Vitest、Playwright |
| `web/src/features/workbench/composer-refs.ts` | 当前引用类型 workspace/session/url/clipboard，需扩展 graph_node 并为服务端验证建立结构化载体 |
| `web/src/features/workbench/Composer.tsx` | 保留原发送流程，新增可移除的画布引用 chip |
| `web/src/events/dispatcher.ts` | 现有 WS 事件分发，加入 canvas 事件 |
| `src/agent_workbench/api/app.py` | 已有鉴权 router 装配，新增 canvas router 到相同 guard |
| `src/agent_workbench/api/events.py` | EventHub 从事件总线广播 envelope，事件 kind 来自 CATALOG |
| `src/agent_workbench/events/catalog.py` | 注册新增事件及字段，维护现有事件契约测试 |
| `src/agent_workbench/tools/registry.py` | 已有 ToolSpec/ToolRegistry、权限筛选与超时控制，扩展默认 registry |
| `src/agent_workbench/tools/context.py` | SessionDeps 已包含 session_id/workspace_root/permissions/turn_id 等，注入最小画布服务能力 |
| `src/agent_workbench/mcp_client.py` | 已有 LocalMCPClient，固定连接 AW 自身 MCP server；禁止直接修改其目标为 CGC，避免破坏原工具 |
| `src/agent_workbench/application/workspace_service.py` | 复用现有工作区解析与授权边界（G0 核对具体方法） |
| `src/agent_workbench/storage/migrations.py` | SQLite 版本化迁移；追加下一可用版本，禁止硬编码旧版本号 |
| `src/agent_workbench/runtime/` | 现有执行管控、SessionWorker、预算等保留，工具接入不重建执行引擎 |

### 1.2 冻结技术选型

| 层 | 决策 |
|---|---|
| 代码解析/图数据库 | CGC 官方包，G0 锁定实际验证过的精确版本及哈希 |
| CGC 集成 | 后端私有 HTTP Gateway（每个活跃隔离索引一个受管进程），同一进程执行索引和查询；AW ToolRegistry 暴露受控工具。MCP 工具经 HTTP tool bridge 使用；不另启动第二个同库 MCP 进程 |
| 本地图数据库 | 独立 CGC 环境中的 KuzuDB 优先；G0 若 Windows/Python 不兼容，则验证官方支持的 LadybugDB，记录选型，不允许无感回退到其他库 |
| 前端 | 现有 `@xyflow/react`、现有主题 token 和 ResizeHandle；CGC 自带可视化仅作调研参照，不嵌入外站、不另开页面 |
| AW 数据持久化 | 现有 SQLite 保存画布文档、视图、索引元数据及操作幂等记录；CGC 独立持久化事实图谱，不在 SQLite 重造全量代码图谱 |
| 通信 | AW REST 为权威数据接口、现有 EventBus/WS 为变更通知；前端不直连 CGC |
| AI | 仍由现有模型、Agent Adapter 和 Harness 负责判断与执行；CGC 不负责模型推理或项目调度 |

选择 HTTP bridge 而不是裸 MCP 透传，是因为既要访问 CGC 的索引/查询工具，也要生成稳定的结构化节点边数据给前端；Agent 无需理解供应商内部 schema。CGC 文档中 HTTP、MCP 共享图谱实现。官方文档当前生成工具目录标注 v0.6.13；此版本仅是参考，不等于已在本项目安装或兼容验证。

## 2. 产品范围与交互

### 2.1 V1 必交付范围

- 直接会话（direct）：右侧检查器与画布共用容器，可切换页签、关闭、拖动、展开至大画布，左侧与中间聊天原有功能完整保留。
- AI 按需生成三种画布：`structure`（目录/文件/类/函数层级）、`dependency`（调用/导入/继承）、`mindmap`（业务功能/任务规划）。手动按钮也可打开画布。没有相关需求时不自动扫描代码。
- 真实源码定位、符号搜索、按节点展开、选择并引用到下一条消息、画布持久化、历史会话恢复、索引刷新与过期提示。
- 业务思维导图支持新增/重命名/移动/删除节点、层级连线、绑定已验证代码引用；用户与 AI 共享版本化文档。代码事实图只允许改变视图，不允许篡改实际调用关系。
- 索引失败、取消、工作区变更、无权限、CGC 未安装时展示真实状态，常规聊天不受影响。

V1 不做：新项目管理主页面、群组画布共享、多人实时合并、自动分配执行任务、图上删节点即删文件、自动写源码、全量实时 watcher、云端图谱。群组/任务会话保留 conversation_id 扩展位，但 V1 不注册其画布写入能力，下一阶段独立验收。

### 2.2 布局规格

```text
┌──────────────┬─────────────────────────┬──────────────────────────┐
│ 现有会话列表  │ 现有 Agent 会话         │ 检查器 | 项目画布  ⛶  ×  │
│              │                         │ 视图选择 | 搜索 | 刷新    │
│              │ 用户：分析后端结构       │ 索引状态 / 来源版本        │
│              │ AI：已生成代码结构图     │         根节点             │
│              │     [查看画布]           │      ┌────┼────┐          │
│              │                         │    API   Runtime  Storage │
│              │ [引用: Runtime]          │          选中节点详情     │
│              │ 输入框 / 原发送逻辑      │ 源码定位 / 展开 / 引用     │
└──────────────┴─────────────────────────┴──────────────────────────┘
```

默认右侧不因普通消息自动打开。画布默认宽度取 48% 可用主区并约束 360–960px，保证聊天最小可用宽度 320px；窗口不足时以现有 dialog/overlay 实现大画布，不挤压聊天。检查器保持原 280–520px 规则；画布宽度独立偏好。画布关闭不删除文档、不停止 Agent、不终止索引；展开/缩放/平移/节点折叠不执行源码变更。复用主题，浅/深色均须可读；键盘可导航、按钮有 aria-label。普通聊天路由切换不被强制跳转。后台会话事件只更新对应会话缓存，绝不能弹出当前其他会话的画布。

### 2.3 典型端到端流程

1. 用户输入“用思维导图展示当前项目后端架构”。Agent 先判断是否需要工具；若需要事实图谱，查 `codegraph_status`，无新鲜索引则申请 `codegraph_index`。
2. 索引受理返回 job_id，不代表完成。Agent 可回复已受理，UI 展示进度。用户当前明确请求展示图谱时允许 `canvas_open` 建立 loading 文档并绑定 job_id；完成后 CanvasService 依据该受理记录自动生成指定事实视图并更新同一文档，不产生新 AI turn，不触发群组接力。失败显示错误及重试。
3. 就绪时 Agent 调 `canvas_open`（带视图查询参数）；服务端从 CGC 获取结构化事实，完成归一化、落库和广播；当前会话右侧打开。对话只显示简短摘要和文档引用，不塞入全量图谱。
4. 用户选中 Runtime 节点，点击“引用到会话”，输入“审查这个模块”，发送结构化引用。后端重新确认会话、工作区、版本与节点来源，再将受限上下文交给当前 turn。
5. Agent 仍经现有代码工具和 Harness 执行审查或编辑，完成后标记索引 stale；需要新图谱时用户或 Agent 重新索引。图谱本身不能触发写代码。

## 3. 分层架构与边界

```mermaid
flowchart LR
    UI[现有会话 + RightDock] --> API[AW FastAPI Canvas Router]
    UI <-->|现有 WS| EB[EventBus / EventHub]
    RT[现有 Agent Runtime / Harness] --> TR[ToolRegistry 受控工具]
    TR --> CS[CanvasService]
    API --> CS
    CS --> AR[CanvasRepository / SQLite]
    CS --> GI[CodeGraphService]
    GI --> PM[CGC ProcessManager]
    PM --> GW[CGC 私有 Gateway]
    GW --> DB[隔离的 CGC 图数据库]
    GW --> SNAP[受控代码快照]
    CS --> EB
    GI --> EB
    RT --> FS[现有文件/命令工具]
    FS --> SRC[真实本地工作区]
    SRC --> SNAP
```

依赖方向：API/Tool → Application Service → Repository/Provider 接口。`codegraph` 适配层不得 import 前端、API router 或 RuntimeManager；服务不得直接构造 React Flow 对象。前端不认识 CGC 原始结果，不直接查询图数据库。禁止把实现堆入 `runtime/manager.py`、`WorkbenchPage.tsx` 或 `api/app.py`，入口文件只做装配与路由。

事实层与业务语义层严格分离：CGC 的代码关系是静态分析结果（非运行时观测）；业务模块是人工/AI 建模，有可验证代码绑定才显示关联，不能把模型推测写成真实调用关系。边的来源和置信类别要可见。动态调用、反射、依赖注入等未解析情形显示“不确定/未解析”，不能将空结果当成无依赖证明。

## 4. 推荐文件落点

新增路径按实际仓库风格微调；若发现已有等价模块则复用，记录差异，不并行建重复实现。

```text
src/agent_workbench/
  codegraph/
    __init__.py
    contracts.py              # provider 内部模型/错误类型
    provider.py               # Protocol
    cgc_gateway.py            # 唯一上游协议映射、schema 验证
    process_manager.py        # 启停/健康检查/独立进程/回收
    snapshot.py               # 范围、排除、哈希、快照建立
    normalize.py              # 标准节点边、证据及裁剪
    queries.py                # 固定只读查询模板（禁止模型输入 Cypher）
  application/services/
    codegraph.py              # 工作区索引、作业、刷新
    canvas.py                 # 画布 CRUD、投影、引用、操作与发布
  storage/
    canvas_repository.py      # SQLite 持久化与事务
    migrations.py             # 追加 migration
  api/routers/canvas.py        # 受鉴权的 REST
  tools/canvas_tools.py        # Agent 工具函数
  tools/registry.py           # 注册 ToolSpec
  tools/context.py            # 最小服务回调或协议
  events/catalog.py           # 新事件登记
web/src/
  features/canvas/
    RightDock.tsx
    CanvasPanel.tsx
    CodeGraphView.tsx
    MindMapView.tsx
    GraphToolbar.tsx
    GraphNode.tsx
    GraphNodeDetail.tsx
    SourcePreview.tsx
    graph-layout.ts
    graph-mappers.ts
    canvas-types.ts
  stores/canvas.ts             # 仅会话视图/UI 状态
  features/workbench/WorkbenchPage.tsx
  features/workbench/Composer.tsx
  features/workbench/composer-refs.ts
  api/endpoints.ts             # 统一 API client
  api/queries.ts
  events/dispatcher.ts
shared/contracts/canvas.ts     # 依照现有跨端契约机制，避免双重类型漂移
```

测试：沿用项目 pytest 测试目录；`web/src/features/canvas/*.test.ts[x]`；`web/e2e/canvas.spec.ts`；`scripts/acceptance_canvas_real.py`；`artifacts/acceptance/canvas/`；文档放 `docs/canvas/`。测试报告不得含源码秘密、Token、完整机器私有路径；图数据库和快照不入 Git。

## 5. CodeGraphContext 实际接入规范

### 5.1 G0 强制兼容验证

在独立 Python venv 中安装官方发布包，不在 AW 主环境升级依赖；优先选择 CGC 明确支持的 Windows/Python 版本。通过 `cgc --version`、`cgc doctor`、`cgc api start --help`、健康检查、`/openapi.json`、`/api/v1/tools` 捕获真实安装契约。

官方参考命令（上下文选项放置、后端配置值、实际包版本由 G0 验证，勿照抄不兼容参数）：

```powershell
# 示例：在 AW 私有 data/tools 目录创建独立环境；不改系统 Python
py -3.12 -m venv <aw-data>\tools\cgc-venv
& <aw-data>\tools\cgc-venv\Scripts\python.exe -m pip install "codegraphcontext==<G0验证版本>"
& <aw-data>\tools\cgc-venv\Scripts\cgc.exe doctor
& <aw-data>\tools\cgc-venv\Scripts\cgc.exe api start --help
# 在指定独立 context/cwd 下由 AW 启动，示例端口非固定
& <aw-data>\tools\cgc-venv\Scripts\cgc.exe api start --host 127.0.0.1 --port <allocated-port>
```

官方公开的 gateway 入口：`GET /health`、`GET /api/v1/status`、`GET /api/v1/tools`、`POST /api/v1/tools/call`、`POST /api/v1/query`。请求 envelope、结果字段、认证支持及 Cypher 参数绑定须以 G0 捕获的 OpenAPI 和真实 fixture 验证后冻结，不能把本文 AW 自定义 DTO 当 CGC API。

CGC 工具调用 arguments 示例（真实工具名，当前公开目录为参考）：

```json
{"name":"add_code_to_graph","arguments":{"repo_path":"<受控快照绝对路径>"}}
{"name":"check_job_status","arguments":{"job_id":"<上游返回ID>"}}
{"name":"find_code","arguments":{"query":"SessionWorker","repo_path":"<受控快照绝对路径>"}}
{"name":"analyze_code_relationships","arguments":{"query_type":"find_callers","target":"run","context":"<已验证符号所在文件路径>","repo_path":"<受控快照绝对路径>"}}
```

G0 产物：`docs/canvas/cgc-compatibility.md`、精确版本锁文件及 hashes、OpenAPI/工具 schema 的脱敏 fixture、实际数据库引擎名称、真实 Python 和 TS 索引/查询结果、两个工作区同名函数隔离测试。确认 gateway 的查询端点有可归一化的属性/路径/边返回；如实际 schema 不匹配，修正固定模板并记录，不使用推测的 CGC 内部 API。如果 gateway 不能提供必要的事实边，必须报告阻塞；只允许采用经过单独测试的 CGC 公共查询接口作为替代，不重写解析器。

### 5.2 安装、隔离与数据边界

- 使用 AW 已授权的 workspace_root；无工作区、无 read 权限或本地目录不可访问则拒绝。不允许 Agent 提交任意 repo_path、CGC URL、系统命令、数据库路径。
- V1 使用隔离的受控源码快照，不直接把整个原仓库交给 CGC。扫描当前实际工作树（包含符合规则的未提交与未跟踪源码），使用 Git ignore/项目规则与 AW 强制排除的交集。拒绝 symlink、Windows junction/reparse point、路径穿越、UNC/设备路径（V1 不支持）。路径校验使用实际文件身份及 `Path.resolve`，不能仅字符串 startswith。复制时防止 TOCTOU，检查源文件句柄和内容变化；任何无法安全确认的条目跳过并统计。
- 排除 `.git`、`.env*`、密钥/证书文件、凭证目录、数据库、日志、构建产物、缓存、node_modules、vendor、虚拟环境和 AW 数据目录。默认只纳入支持的文本源码扩展名及必要且经审查的项目清单；秘密扫描或高敏规则命中则跳过。扩展名过滤不是秘密检测保证，UI 必须告知索引可能包含业务源码。源码快照与图数据库保留在本地，不上传。
- 计算 manifest（排序后的相对路径+内容 SHA-256，包含扫描策略版本）；复制与哈希使用实际字节。扫描期间工作树改变，重新核验或标记 stale。记录 git HEAD（如存在）仅用于溯源，不能代替未提交内容哈希。
- 存储建议 `<aw-data>/codegraph/<workspace_id>/<generation_id>/{source,db,...}`。CGC 采用 G0 已验证的独立 context（named context 指定 db path，或在受控快照内使用 per-repo context）。每代只有一个服务进程持有嵌入式数据库写锁；禁止多个进程共用同一 Kuzu DB。禁止使用 `switch_context` 在活跃共享进程内跨项目切换。忽略项目自带 CGC 配置与凭证（官方配置 `CGC_IGNORE_PROJECT_ENV=1`，需验证）；所有环境变量使用最小 allowlist。G0 必须证明实际生效的数据库路径与上下文符合预期。
- Gateway 绑定 loopback，不接受远程地址；端口由 AW 分配和管理，先验证实际进程归属再使用。若支持 API key 则生成每进程随机密钥，通过已验证配置注入并禁止日志泄露。浏览器不接触密钥/地址。loopback 不是同机恶意进程的安全边界；CGC 是本地受信依赖，若要隔离不可信代码/进程需额外 OS 沙箱与网络限制，V1 不承诺抵御同权限恶意进程。
- CGC 只解析源码；禁用第三方包下载、外部仓库拉取、任意查询工具、自动执行项目代码及外部可视化 URL。若可选 SCIP 会触发构建/下载，V1 默认不启用。关机/取消使用有所有权的进程句柄清理子树（Windows Job Object 或验证过的等效方式），不得按进程名杀系统进程。

### 5.3 Provider 接口（AW 自定义，不是 CGC 官方 Python API）

```python
class CodeGraphProvider(Protocol):
    async def start(self, spec: IndexGenerationSpec) -> ProviderInfo: ...
    async def submit_index(self) -> str: ...
    async def poll_index(self, provider_job_id: str) -> ProviderJobStatus: ...
    async def search(self, query: str, limit: int) -> SearchResult: ...
    async def project(self, request: GraphQuery) -> GraphSnapshot: ...
    async def close(self) -> None: ...
```

`IndexGenerationSpec` 由 AW 创建，包含 workspace_id、generation_id、snapshot_root、database_path、manifest_hash、backend。每实例绑定一个 generation；所有方法均禁止外部传入根路径。provider 只接受固定 query 枚举和已验证节点 ID。`GraphQuery` 的 mode 为 structure/callers/callees/imports/inherits/impact；limit/depth 在 AW 层强制封顶。`impact` 是限定深度的反向静态依赖，不宣传为完整动态影响分析。

查询映射：搜索用 find_code；callers/callees 优先官方 analyze_code_relationships，精确边数据不足时由固定只读查询模板补充。结构视图通过 CGC 查询事实文件/符号，再按真实相对路径确定性聚合目录。导入、继承、调用边使用实际版本图 schema。官方图模型描述了 Repository/File/Class/Function 与 CONTAINS/IMPORTS/CALLS/INHERITS 等概念，实际 labels、属性、方向、存储路径必须通过 fixture 校验。不能把文档示例当成数据库的保证。Cypher 只能使用经审查模板，参数绑定以真实 API 为准；不支持绑定时禁止拼接用户字符串，改为有限模板结果在受控 AW 端过滤或使用受支持的安全接口。

上游响应错误统一识别：HTTP 非 2xx、MCP isError、嵌套错误、非预期字段、截断和空结果分别处理。`job_id` 仅表示受理；索引成功须确认上游完成、预期 fixture 查询正确、实际索引根正确。不能依据 HTTP 200 断言成功。

### 5.4 状态机与并发

索引作业：`queued → snapshotting → indexing → validating → ready`；非终态可转 `failed/cancelled/interrupted`。索引版本：`ready → stale → superseded`。第一次建立前没有 active_generation；失败后保留上次成功代并展示 stale。重建使用新代数据库/快照，在验证成功后单事务切换 active_generation。老代存在引用时标记 superseded，并按保留策略清理，不自动删用户源文件。

同一 workspace 同时最多 1 个构建作业；默认全局 1 个构建、最多 2 个活跃 gateway（Windows 资源可配置）；并发同指纹请求合并到已有作业。CGC 作业状态本身不保证重启持久，AW 在 SQLite 落库真实状态；重启发现未完成作业标记 interrupted，不伪装完成。用户重新请求可新建作业。读取正常 chat 不等待索引；HTTP job 返回 202。取消先停止构建进程，再清理临时代；若发布已原子完成，返回冲突而非报告已取消。旧代被读时采用引用计数或租约，禁止删除正在读取的 DB。

索引 stale 触发：现有 AW 文件写入/patch、命令执行后按影响范围保守标记；工作区变更立即断开旧画布；外部编辑通过用户打开画布、发起查询、发送引用前的 manifest 核查发现（可用节流 mtime 预筛，最终以哈希核验）。V1 不承诺实时文件监控。跨代重新索引必须显式刷新画布或执行用户已授权的 pending projection，旧画布可浏览但注明版本。

## 6. 领域模型与前后端契约

### 6.1 稳定身份和证据

`workspace_id` 优先复用 AW 稳定工作区身份；若当前无此 ID，则由 canonical root 的规范化 Windows 文件身份生成确定性 UUID，并将归属关系落库。不同 worktree 路径不得共享。`generation_id` 是 AW UUID。`node_id` 由 workspace_id、kind、规范相对路径、qualified_name/signature（或稳定的符号消歧字段）哈希生成；不要用上游内部数字 ID、标签显示名或绝对路径。只在确有冲突时用定义范围/序号消歧；跨代同名且消歧不充分时标记 orphan，不自动重绑定。

所有源码引用都包含相对路径、行范围（1-based inclusive，未知时为空）、源文件内容 hash、generation_id。目录/业务节点允许没有源码定位。边记录 source/target 与关系种类；`origin=cgc_static` 表示索引提取，并不代表完整运行时证据；`derived` 表示确定性聚合；`user`/`agent_proposed` 表示语义建模。

### 6.2 规范 TypeScript DTO（Python Pydantic 同步，schema_version=1）

```ts
export type CanvasKind = 'structure' | 'dependency' | 'mindmap';
export type NodeKind = 'project' | 'directory' | 'file' | 'class' |
  'function' | 'module' | 'business' | 'task';
export type Origin = 'cgc_static' | 'derived' | 'user' | 'agent_proposed';
export type EdgeKind = 'contains' | 'calls' | 'imports' | 'inherits' |
  'implements' | 'business_child' | 'business_dependency' | 'binds';
export interface SourceRef {
  generation_id: string; relative_path: string;
  start_line: number | null; end_line: number | null;
  file_hash: string; qualified_name?: string;
}
export interface GraphNode {
  id: string; kind: NodeKind; label: string; origin: Origin;
  qualified_name?: string; summary?: string; source_refs: SourceRef[];
  has_more?: boolean;
}
export interface GraphEdge {
  id: string; source: string; target: string; kind: EdgeKind;
  origin: Origin; evidence: SourceRef[];
}
export interface GraphSnapshot {
  generation_id: string | null;
  nodes: GraphNode[]; edges: GraphEdge[];
  truncated: boolean; next_cursor: string | null; warnings: string[];
}
export interface CanvasDocument {
  schema_version: 1; id: string; conversation_id: string;
  workspace_id: string; kind: CanvasKind; title: string;
  revision: number; generation_id: string | null;
  status: 'loading' | 'ready' | 'stale' | 'failed';
  pending_job_id: string | null; graph: GraphSnapshot | null;
  created_at: string; updated_at: string;
}
export interface CanvasView {
  canvas_id: string; view_revision: number;
  positions: Record<string, {x:number;y:number}>;
  collapsed_ids: string[]; highlighted_ids: string[];
  viewport: {x:number;y:number;zoom:number};
}
export interface CanvasNodeRef {
  canvas_id: string; node_id: string; canvas_revision: number;
  generation_id: string | null;
}
```

文档 revision 与视图 view_revision 分离。选中节点只在客户端当前会话临时状态保存；引用 chip 捕获文档版本。GraphSnapshot 事实投影是受限物化结果，不是第二份全量图数据库。Mindmap 图是权威的业务设计文档，其绑定由服务端验证。业务图节点可引用多个文件/符号，但仅在同工作区和可用版本内。业务层级边必须形成单根树（business_child 不得成环、每非根唯一父）；business_dependency 可形成循环且必须明确区分。事实依赖图允许循环；不能强行压成树。

### 6.3 默认限制（可配置，需测试）

初始节点 100、边 200；单次展开追加 50 节点、100 边；单画布上限 500 节点、1000 边；最大遍历深度 3。游标是不透明服务端签发值，绑定 workspace/generation/query/sort，索引更新后失效。源代码预览单次 200 行且 32KiB；Agent 查询摘要默认 12,000 字符且明确截断；HTTP graph DTO 最大 1MiB；事件通知小于 4KiB。源码文件默认单文件 2MiB，快照总量 250MiB 或 20,000 文件，超限明确列出覆盖不足并要求用户缩小范围，禁止默默标为全项目。索引上限 15 分钟、查询 15 秒、健康启动 30 秒为初始工程阈值，G0/G5 用真实测量调整并文档化。限制不是模型承诺或真实性能测试结果。

## 7. SQLite 数据设计

追加迁移，复用现有 DB 的事务接口和时间格式。以下为目标 DDL（实际会话/工作区表及 FK 名称由 G0 核实后补齐；不能凭空引用不存在的列）。必须使用参数化 SQL；在现有 FK 策略允许时建立外键，所有 owner 校验在服务层同样执行。画布存储使用当前 conversation 标识而非 agent_id，以避免同 Agent 多会话污染。

```sql
CREATE TABLE codegraph_workspaces (
  workspace_id TEXT PRIMARY KEY,
  canonical_root TEXT NOT NULL UNIQUE,
  active_generation_id TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE codegraph_generations (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL REFERENCES codegraph_workspaces(workspace_id),
  manifest_hash TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('building','ready','stale','superseded','failed','cancelled','interrupted')),
  provider_version TEXT NOT NULL,
  backend TEXT NOT NULL,
  relative_store_path TEXT NOT NULL,
  git_head TEXT,
  stats_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  completed_at TEXT
);
CREATE INDEX ix_cg_generation_workspace ON codegraph_generations(workspace_id,state);
CREATE TABLE codegraph_jobs (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL REFERENCES codegraph_workspaces(workspace_id),
  generation_id TEXT NOT NULL REFERENCES codegraph_generations(id),
  owner_conversation_id TEXT NOT NULL,
  provider_job_id TEXT,
  state TEXT NOT NULL CHECK(state IN ('queued','snapshotting','indexing','validating','ready','failed','cancelled','interrupted')),
  progress_json TEXT NOT NULL DEFAULT '{}',
  error_json TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX ux_cg_one_active_job ON codegraph_jobs(workspace_id)
  WHERE state IN ('queued','snapshotting','indexing','validating');
CREATE TABLE canvas_documents (
  id TEXT PRIMARY KEY,
  conversation_id TEXT NOT NULL,
  workspace_id TEXT NOT NULL REFERENCES codegraph_workspaces(workspace_id),
  generation_id TEXT REFERENCES codegraph_generations(id),
  kind TEXT NOT NULL CHECK(kind IN ('structure','dependency','mindmap')),
  title TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('loading','ready','stale','failed')),
  revision INTEGER NOT NULL CHECK(revision >= 1),
  schema_version INTEGER NOT NULL DEFAULT 1,
  graph_json TEXT,
  projection_json TEXT,
  pending_job_id TEXT REFERENCES codegraph_jobs(id),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX ix_canvas_owner ON canvas_documents(conversation_id,workspace_id,updated_at);
CREATE TABLE canvas_views (
  canvas_id TEXT PRIMARY KEY REFERENCES canvas_documents(id) ON DELETE CASCADE,
  view_revision INTEGER NOT NULL DEFAULT 1,
  state_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE canvas_operations (
  conversation_id TEXT NOT NULL,
  request_id TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  response_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY(conversation_id,request_id)
);
```

`active_generation_id` 必须同 workspace，使用复合 FK 或事务内强校验加测试；job/document generation 必须与其 workspace 一致。画布操作原子执行：读取 owner+revision → 校验操作 → CAS 更新 `WHERE revision=expected_revision` → 写幂等记录 → commit → 发事件。相同 request_id+hash 返回已保存结果，不重复修改；相同 ID 不同 payload 返回 409。失败事务不得广播成功事件。业务图建议保存最近 20 份 revision 快照或使用已有版本设施，V1 必须支持撤销最后一次业务编辑（以新 revision 恢复，而非递减）。如采用独立表在迁移中追加，包含 canvas_id、revision、graph_json、created_at 唯一键。视图布局不污染文档历史。

会话删除接入现有 deletion 流程：只删除该 conversation 的画布/视图/引用和幂等记录；共享工作区的图谱不能随某一会话删除。工作区解绑立即停止访问旧画布；重新绑定相同已授权 workspace 可恢复。清理无引用老代默认保留最近两代及 7 天（有引用则保留，需磁盘治理提示）；删除必须检查存储路径在 AW 数据根内、非链接、无活跃句柄。幂等记录建议保留至少 7 天并考虑现有重放窗口。全量清理/重建需用户可见确认，不直接暴露 CGC 删除工具。

## 8. AW REST 接口设计

以下均为 **AW 新增契约**，复用 `api/app.py` 现有鉴权、错误 envelope 与 trace id。采用现有 API 前缀约定；此处用 `/api/v1/sessions/{session_id}/canvas` 表示逻辑路径，若现有前缀不同，G0 统一修正并更新前后端契约，不允许两套重复接口。所有 session_id 必须由已授权实际会话解析成 direct conversation 与当前工作区。

| Method / 相对路径（基于上述 prefix） | Request | Response / 行为 |
|---|---|---|
| GET `/index` | 无 | 当前索引状态、generation、job、覆盖统计 |
| POST `/index` | `{request_id, force:false}` | 202 job 或复用 ready/job；force 需已有用户明确刷新意图 |
| GET `/jobs/{job_id}` | 无 | 状态、真实进度、错误，禁止跨 workspace 获取 |
| POST `/jobs/{job_id}/cancel` | `{request_id}` | owner 授权、真实取消结果；共享作业非 owner 不可取消 |
| GET `/documents` | cursor, limit | 仅当前 conversation+workspace 文档列表 |
| POST `/documents` | `{request_id,kind,title,query?,job_id?}` | 201 文档；loading 必须绑定合法作业 |
| GET `/documents/{id}` | 无 | CanvasDocument + CanvasView |
| POST `/documents/{id}/expand` | `{request_id,expected_revision,node_id,mode,depth,cursor?}` | 限量投影合并，更新 revision |
| POST `/documents/{id}/refresh` | `{request_id,expected_revision}` | 使用当前 ready generation 重投影或返回 stale/index_required |
| PATCH `/documents/{id}` | `{request_id,expected_revision,ops}` | 业务图原子修改；事实图不能改事实节点/边 |
| PATCH `/documents/{id}/view` | `{request_id,expected_view_revision,positions?,collapsed_ids?,highlighted_ids?,viewport?}` | 视图更新独立 CAS |
| GET `/documents/{id}/source/{node_id}` | ref_index,start_line?,end_line? | 按绑定版本验证并返回受限源码 |
| POST `/search` | `{query,limit}` | 搜索结果及 generation/truncated |
| DELETE `/documents/{id}` | expected_revision + request_id（按现有客户端约定） | 仅删除当前画布，不修改源码、不删索引 |

`ops` 使用判别联合类型，支持 `add_business_node`、`rename_business_node`、`move_business_node`、`remove_business_node`、`add_business_dependency`、`remove_business_dependency`、`bind_source`、`unbind_source`、`undo_last`。删除父节点默认拒绝非空子树，明确 `cascade:true` 才删其业务子节点；不可删除唯一根。业务绑定输入为已验证的事实 node_id 和 generation_id，不接受模型提交未经验证的文件路径。一次 PATCH 最大 50 个操作，事务全成全败。`undo_last` 必须独立操作。事实投影可展开、过滤、折叠、高亮，禁止 add/rename/delete 事实关系。用户编辑业务依赖不能改变 CGC。

错误状态：400 参数非法；403 权限不足；404 对象不存在或归属不可见；409 `REVISION_CONFLICT`/`INDEX_STALE`/`WORKSPACE_CHANGED`/`REQUEST_ID_CONFLICT`；413 `GRAPH_LIMIT_EXCEEDED`；422 `UNSUPPORTED_QUERY`；503 `CGC_UNAVAILABLE`；504 `CGC_TIMEOUT`。保持项目既有 error envelope，扩展稳定 code/details（不回传原始 traceback、密钥或 CGC 私有地址）。

## 9. Agent 工具协议与硬性控制

注册到实际 ToolRegistry（Pydantic AI callable 或现有适配器真实入口），禁止只把工具名称写进系统提示词。对每个工具通过 `SessionDeps` 取得可信 session_id/workspace/permissions/turn_id；服务端重新核验最新会话绑定与权限，不信模型参数。Agent 可使用的只有下列 AW 工具，不能直接访问 gateway 的任意 MCP、Cypher 或进程管理接口。

| Tool | 参数（无任意路径、无任意会话 ID） | 实现/权限 |
|---|---|---|
| `codegraph_status` | 无 | 读索引元数据，read |
| `codegraph_index` | force=false | 受理 job，read + 索引副作用审查；不允许隐式 force |
| `codegraph_search` | query, limit=20 | 只读搜索，返回稳定 ID/证据摘要 |
| `codegraph_relations` | node_id, mode, depth=1, limit=50 | 只读有界查询，拒绝越界/失效节点 |
| `canvas_open` | kind,title,query?,job_id?,request_id? | 生成文档并发 open 事件；事实图由服务端查询，read + UI 副作用 |
| `canvas_get` | canvas_id | 当前文档摘要、revision |
| `canvas_expand` | canvas_id,node_id,mode,expected_revision | 增量投影，read + UI 副作用 |
| `canvas_patch` | canvas_id,expected_revision,ops | 业务文档改动，独立 canvas_edit 授权 |
| `canvas_highlight` | canvas_id,node_ids,expected_view_revision | UI 视图改动，read + UI 副作用 |

`canvas_edit` 是新能力开关，默认关闭；用户在权限面板明确启用后 Agent 可编辑业务文档。现有源码 `write` 不自动等于 `canvas_edit`，反之亦然。用户在 UI 上手工编辑自己的业务文档不授予 Agent 权限。索引产生本地缓存而非源码写入；标注 side_effect=true 且复用现有 side-effect/幂等规则。工具超时、预算、取消沿用执行控制面；index 工具只提交 job，禁止阻塞 turn 等待整个索引。用户明确要求展示/分析当前项目时才可调用索引，普通聊天不要自动调用。Agent 不得关闭用户画布或删除用户文档（V1 不暴露删除工具）。

G0 必须核实 `ToolRegistry.for_session`、工具实际调用链、`SessionDeps` 构造点（所有适配器）、`tool_allowed` 与权限 UI。不可只注册 ToolSpec 而不落实运行时校验。V1 首先保证现有原生工具调用适配器（仓库有 `adapters/pydantic_ai.py`）可用；其他 adapter 如未支持 AW 工具桥接，明确标记 `unsupported`，不虚报全支持。不得绕过平台权限、Guard 或预算暂停。调用被拒绝不触发任何后台索引或画布更新。

工具结果统一示意：

```json
{"ok":true,"canvas_id":"cv_123","revision":1,"status":"ready","summary":"后端结构已生成","node_count":37,"edge_count":36,"truncated":false}
```

上例为协议示意，不是实际 CGC 结果。工具结果摘要不能用作下一次权限凭证。幂等 request_id 优先从可信 tool_call_id 派生（如实际上下文未暴露则在工具执行中间件补充），不要用模型随机字符串作为唯一重放保护。相同 turn 的重试不重复生成文档。Agent 工具入口与 HTTP 入口调用同一 CanvasService，不能产生两份状态机。

## 10. 事件、会话归属、恢复

新增 CATALOG 事件 kind（按现有事件契约扩展）：`codegraph.index.started`、`codegraph.index.progress`、`codegraph.index.finished`、`canvas.opened`、`canvas.updated`、`canvas.view.updated`、`canvas.deleted`。索引完成事件明确状态 ready/failed/cancelled/interrupted，不用 finished 暗示成功。

事件复用现有 envelope，不直接广播完整图谱：

```json
{
  "type":"event", "kind":"canvas.opened", "session_id":"s_123",
  "event_id":"evt_123", "seq":107,
  "data":{"conversation_id":"direct:s_123","workspace_id":"w_123","canvas_id":"cv_123","revision":1,"status":"ready","open_intent":true},
  "ts":"<按现有时间字段规范>"
}
```

数据落库后再发通知；若 DB commit 与 event journal 不在同一事务，必须接受丢通知的可能并通过 GET 恢复，不声称 exactly-once。客户端依靠 revision/view_revision 与现有 event_id/seq 去重，忽略重复、过时通知；重连或发现事件 gap 时重新拉权威 REST，不从聊天文本解析画布状态。自动打开只发生在当前会话、当前 workspace、未处理的 `canvas.opened` 且 `open_intent=true`；刷新/重放旧事件不重新弹窗，用户关闭后普通 update 不强制打开。UI 手工打开不需要启动 Agent。事件投递/查询响应必须再次匹配当前会话和 workspace（防止异步响应污染新会话）。

作业完成时若原会话已解绑、删除、权限撤销、文档不再 loading 或 revision 已变，禁止自动生成或更新该文档；共享索引可按授权继续，但不能向旧会话发送源码。已受理的纯投影属于之前用户请求的非源码副作用，完成不产生新对话轮次，也不修改原 turn 的 terminal 状态。用户取消该请求时撤销 pending projection；共享作业不能被其他会话随意取消。权限撤销后缓存 UI 必须清除受限内容。

## 11. 前端实现规格

- `RightDock` 是现有 WorkbenchPage 的右侧唯一容器。将 InspectorPanel 改为可嵌入内容，抽出容器尺寸/标题控制；保留检查器原功能与全局偏好语义。画布用独立 `canvasWidth` 和会话 scoped activeCanvasId；旧 `inspectorVisible` 不应错误控制所有会话的画布。
- `CanvasPanel` 负责查询文档、状态、工具栏、视图切换、详情抽屉。`CodeGraphView` 与 `MindMapView` 共用 React Flow renderer 和稳定 mapper；不使用 TopologyCanvas 的 Agent Session 类型或群组连接逻辑。布局使用确定性目录/树布局；依赖图 V1 可使用分层/SCC 折叠布局，避免对环递归死循环。必要时经审查引入布局库，不增加第二套图形框架。
- 首次 fitView、搜索跳转时 fit/center；普通增量刷新不重置 viewport/拖拽位置。位置保存 debounce 300ms，结束拖拽 flush；CAS 冲突重取最新视图，用户可重试，不静默覆盖。展开显示 loading；失败保持已有图。节点/边来源可见；高亮与状态不依赖单一颜色。截断显示“部分结果”和继续展开入口。
- React Query 管理服务器数据，查询键至少包含 session_id、workspace_id、canvas_id；Zustand 仅管理打开状态、页签、选中节点、临时布局和引用。不要把全部 CGC 数据塞入全局 live turn store。路由切换取消/忽略旧请求；WS dispatcher 只 invalidation 和受控打开，不重建对话消息列表。
- `SourcePreview` 调 AW source API，使用现有安全文本/高亮组件，禁止 dangerouslySetInnerHTML 渲染未转义源码。通过 SourceRef 按已验证哈希读取当前工作树；若与索引版本不同，标记 stale，显示旧快照预览（明确标注）或要求刷新，不能拿旧行号假装跳到新源码。
- 业务节点操作通过 PATCH；用户明确点击保存或编辑操作才改变文档。拖动只是 view 坐标变化；连接 business_child/business_dependency 有校验，事实图关闭 connect/edit 模式。
- 设置页增加 CGC 安装诊断/实际版本/引擎/缓存大小/索引开关（若功能未安装则显示 unavailable 与安装指引）。默认不自动下载安装执行第三方代码；便携包集成作为 G6 可选交付，不阻塞常规启动。

## 12. 双向会话上下文注入

扩展现有 `ComposerReference` 类型新增 `graph_node`。不能只把完整源码、节点内容或伪造文件路径拼成消息正文当可信上下文。实现新的可选 `canvas_refs: CanvasNodeRef[]` 字段（最多 10 个）进入现有发送请求，沿用现有会话/消息 API、原文本字段保持向后兼容。G0 核对真实 message ingress、持久化与 replay 入口（包括 direct conversation 与旧 session send 路径），统一一处校验，不能新增另一条绕过 Runtime 的消息发送链。

```json
{
  "content":"审查这个模块的消息传递边界",
  "canvas_refs":[{"canvas_id":"cv_123","node_id":"n_runtime","canvas_revision":3,"generation_id":"gen_001"}]
}
```

以上 content 字段是逻辑示意；以当前发送 DTO 的真实字段名实现。发送时服务端解析 refs：验证 owner/workspace/read 权限、revision、generation、节点存在及 source hash；过期引用返回 409 并让用户重新确认或刷新。将最小已验证摘要（节点、类型、相对路径、符号、行号、关系范围、来源版本）持久化为消息附件/元数据（复用已有 metadata 或追加迁移），再在现有 context assembly 中以明确 `untrusted code/context data` 数据区注入；不是系统指令。业务文字与源码注释中可能包含 prompt injection，一律不提升权限。不得通过引用自动调用写工具或执行命令。预算默认总 4,000 字符，超过时明确截断；用户原始文本不因引用被截断。历史显示引用 chip，重试重放必须再核验权限与版本，禁止把失权历史内容注入新 turn。

## 13. 测试矩阵与验收标准

| ID | 验收内容 | 通过标准 |
|---|---|---|
| A01 | CGC 真集成（Python） | 在真实 fixture 中已知 A→B 调用边、文件/类/函数可查且能定位源码；不是 fake provider |
| A02 | CGC 真集成（TS/TSX） | fixture 真实导入及可支持的调用关系与预期一致；记录语言覆盖缺口 |
| A03 | 两仓同名符号 | 不同 workspace 含同名函数和独有标记；搜索/边/源码互不泄露，实际 DB 路径独立 |
| A04 | AI 自动打开 | 真实工具调用路径生成画布、落库、WS 通知、当前会话右侧可交互；普通聊天不自动开 |
| A05 | 加载中与作业完成 | 初次无索引时可聊天，job 真状态；完成投影更新且不多生成 turn |
| A06 | 图交互 | 缩放/拖拽/搜索/展开/折叠/源码定位/截断提示；旧检查器仍可使用 |
| A07 | 用户引用 → Agent | 选中节点发送后可信 metadata 与实际 turn 输入匹配；没有多发消息 |
| A08 | 业务 mindmap 编辑 | 新增/移动/连接/删除/撤销/绑定，重启恢复，事实层未篡改、源文件 hash 不变 |
| A09 | 权限与路径 | 无 read 拒绝；无 canvas_edit 拒绝 AI 编辑；跨会话/工作区/路径穿越/链接逃逸/伪造 node ID 全拒绝 |
| A10 | 重放并发 | 重复 request_id 不增 revision；同 revision 并发写仅一方成功；重复/乱序 WS 不强开旧画布 |
| A11 | 修改与刷新 | 增删函数、修改未提交文件及 import；旧代 stale；新代真实收敛；失败保留旧代 |
| A12 | 取消/崩溃恢复 | 真实 gateway 杀进程、作业中断、AW 重启，不伪造 ready；无孤儿进程或 DB 双写 |
| A13 | 会话隔离 | 两会话切换、后台完成、解绑/删会话；不弹错图、不读取旧工作区、不删共享索引 |
| A14 | 限制与异常 | CGC 未安装、超时、错误 envelope、空/截断结果、超量、非法边均正确处理，普通聊天正常 |
| A15 | 视觉/可用性 | Windows Web 浅深色、拖宽、窄屏 overlay、文本清晰、键盘可用；截屏存证 |
| A16 | 现有功能回归 | 会话发送/暂停/停止、工具权限、预算恢复、群组接力、旧拓扑、检查器、原索引测试不回退 |
| A17 | 安全边界 | 真实 fixture 含 .env、密钥、链接目录、恶意源码指令；不泄露排除内容、不执行注释指令、不外传源码 |
| A18 | 当前仓库实际验收 | 对 AgentWorkbench 当前 HEAD 的受控快照索引，查询至少 3 个已人工核验真实符号/关系；报告覆盖率、耗时、峰值内存、磁盘占用 |

性能验收采用固定机器与 fixture 记录基线：100 节点/200 边图加载后交互流畅；目标 ready 后首次画布 2 秒内（本地条件下测 p95）、连续操作不出现长时间阻塞；超时和裁剪必须生效。大型索引耗时依机器与项目规模而定，不能用虚构固定秒数作承诺。所有 fake/mock 测试结果与真实集成结果分开记录。A01/A02/A03/A04/A09/A12/A17/A18 必须提供真实集成或真实权限边界测试证据，不能仅用截图证明。

## 14. 分阶段开发与交付门禁

| 阶段 | 工作内容 | 门禁 |
|---|---|---|
| G0 调研冻结 | `git status`、基线 commit、读取真实发送/权限/工具/事件/迁移代码；CGC 独立环境、契约、两工作区隔离与 Python/TS fixtures | `docs/canvas/cgc-compatibility.md`、lock、真实结果、基线测试记录。未通过不得宣称 CGC 可用 |
| G1 后端图谱 | provider、process manager、snapshot、隔离索引、错误/作业/生命周期、查询归一化 | A01–A03、A11/A12/A17 相关后端用例通过；无源码写入 |
| G2 画布服务 | DTO、migration、repository、CanvasService、REST、CAS、授权、引用校验基础 | API schema、迁移升级/空库测试、A09/A10/A14 后端部分 |
| G3 前端画布 | RightDock、双视图/三类型、React Flow、查询/状态、源码与布局交互 | A06/A15、旧检查器保留；typecheck/build/vitest |
| G4 AI 闭环 | ToolRegistry、实际适配器接入、WS、loading 自动投影、Composer graph_node 结构化注入 | A04/A05/A07/A13 真实 E2E；无额外 turn |
| G5 业务图和加固 | 编辑/撤销/绑定、权限/重放/取消/恢复、性能与安全回归 | A08–A18 全部适用项有证据；未通过项列阻塞 |
| G6 交付 | 安装/诊断/卸载指引、完整测试报告、截图、部署可选开关、Windows 兼容与回滚验证 | clean build，实际仓库验收，最终 Git diff 审查 |

各阶段独立提交，例如 `feat(codegraph): isolate CGC provider and index lifecycle`、`feat(canvas): add versioned session documents` 等。分支建立前有未提交改动不得清理或覆盖；先保存现状并记录，必要时在独立 worktree 开发。不要擅自 `git reset --hard`、`git clean -fdx` 或改用户环境。使用仓库实际 package manager；若当前锁文件为 npm 则使用 `npm ci`。命令以 G0 核查项目真实入口为准：

```powershell
# 仓库根目录
python -m pytest -q
# 有对应脚本时执行现有架构边界、事件契约、迁移门禁
python scripts/check_boundaries.py
# Web
cd web
npm run typecheck
npm run lint
npm run test
npm run build
npm run e2e -- canvas.spec.ts
```

现有失败测试要区分基线与新增问题；不允许删改原测试来通过。Windows 本地使用实际后端、真实 CGC、真实浏览器；Fake 模型可用于确定性工具调用 E2E，但必须另有可用真实模型工具调用证据或明确缺少模型凭证的阻塞。G6 文档包含启动 CGC 的设置、精确依赖、健康诊断、禁用特性的方法、磁盘清理步骤、已知限制；feature flag 关闭后旧版本聊天功能不依赖 CGC。回滚优先禁用功能并保留新增表数据，禁止启动时破坏性降级 migration。

## 15. 最终交付清单与验收报告模板

- 完整可运行代码、可重复安装的 CGC 锁定依赖、SQLite migration、Python/TS 契约、真实集成测试和 E2E 测试。
- `docs/canvas/architecture.md`：实际实施与本规范的差异；`cgc-compatibility.md`：版本、实际引擎、真实 schema；`operations.md`：安装、诊断、重建、关闭和回滚；`acceptance.md`：A01–A18 逐项结果。
- `artifacts/acceptance/canvas/`：脱敏日志、测试摘要、真实图谱小样本、索引覆盖和性能记录、右侧画布/源码预览/引用/恢复截图。不提交整个数据库、快照或 secrets。
- 最终报告逐项填写：基线 commit、新 commit 列表、变更文件、已完成/未完成、执行命令与退出码、测试计数、真实模型/假模型区分、已知限制、回滚方法。未经实际运行不写 passed。未解决问题应包含复现步骤、错误、影响和建议。

## 16. 资料与边界声明

仓库证据（实施时以本地最新代码为准）：

- [AgentWorkbench-V2 / WorkbenchPage](https://github.com/KK-SUPERstar/AgentWorkbench-V2/blob/main/web/src/features/workbench/WorkbenchPage.tsx)
- [InspectorPanel](https://github.com/KK-SUPERstar/AgentWorkbench-V2/blob/main/web/src/features/workbench/InspectorPanel.tsx)
- [TopologyCanvas](https://github.com/KK-SUPERstar/AgentWorkbench-V2/blob/main/web/src/features/topology/TopologyCanvas.tsx)
- [ToolRegistry](https://github.com/KK-SUPERstar/AgentWorkbench-V2/blob/main/src/agent_workbench/tools/registry.py)
- [EventHub](https://github.com/KK-SUPERstar/AgentWorkbench-V2/blob/main/src/agent_workbench/api/events.py)
- [Composer references](https://github.com/KK-SUPERstar/AgentWorkbench-V2/blob/main/web/src/features/workbench/composer-refs.ts)

CGC 官方参考（查询日期 2026-12-04）：

- [官方仓库](https://github.com/CodeGraphContext/CodeGraphContext)
- [HTTP API](https://codegraphcontext.github.io/reference/api/)
- [MCP workflows](https://codegraphcontext.github.io/reference/mcp/)
- [MCP 生成工具目录](https://codegraphcontext.github.io/reference/mcp-catalog/)
- [图模型](https://codegraphcontext.github.io/concepts/graph-model/)
- [配置上下文](https://codegraphcontext.github.io/guides/contexts/)
- [配置变量](https://codegraphcontext.github.io/reference/config/)

本规格基于对当前公开 main 部分源码和 CGC 官方文档的核对，不是对本地未提交代码、Windows 运行环境或 CGC 实际版本的运行验证。API DTO、DDL、限制、阶段、隔离架构为本次制定的目标设计；G0 强制验证真实 upstream transport、字段、数据库、依赖及权限，并将差异形成版本化实施契约。未执行代码修改、安装、测试、推送。对 CGC 当前许可证及依赖许可证在 G0 锁版本时核验并保留声明。

**最终验收一句话：** 在现有 AgentWorkbench 会话里说“展示当前仓库的代码架构”，AI 通过受控真实工具生成可验证图谱，右侧自动展开；选中节点后继续对话，权限、源码证据、会话隔离和既有执行控制均由程序保证，而不是由模型自觉遵守。
