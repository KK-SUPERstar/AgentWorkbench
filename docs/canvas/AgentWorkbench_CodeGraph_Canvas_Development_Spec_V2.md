# AgentWorkbench V2 · AI 代码图谱与会话画布

**开发实施规格书 V2.0｜增量整改与真实集成交付**  
日期：2026-12-04｜执行对象：开发 Agent / 审查 Agent / 验收 Agent  
目标平台：Windows 11 x64、本地 Web 工作台

> 本文是 V1.0 的增量实施规范，不是新项目立项。V1 未被明确修订的产品范围、工具契约、API、权限、画布交互、验收要求全部继续有效。本文在 CGC 接入路线、作业生命周期与发布门禁上优先于 V1。禁止将本次整改演变成全系统重构。

## 0. 开发 Agent 总指令

在 `feat/session-codegraph-canvas` 分支已完成 G1–G6 的代码基础上，创建独立整改分支 `fix/codegraph-provider-integration`，按 R0–R6 顺序实施。先查证实际 HEAD、工作区状态、现有实现及测试，不覆盖用户未提交改动。保留第一版已完成的 CanvasService、CanvasRepository、RightDock、React Flow、ToolRegistry、消息引用和事件系统。保留 Migration 27 已有数据。

目标是解决真实图谱引擎不出事实、作业不推进、数据库不隔离的问题，完成原 A01–A18 的真实验收。优先修复 CGC 0.6.13 的可验证运行链，以 AW 管理的 CLI/独立 worker 替代 HTTP gateway 强依赖；若证据证明 CGC 不适合，按本文引擎退出门禁提交替代方案，未经用户批准不得切换正式引擎。

**强制执行：** 不因进程返回码 0、健康检查 200、npm build 成功、fake provider 测试通过而宣布真实功能完成；不得擅自初始化、清空、删除、替换任何既有数据库；不得修改全局 CGC 配置；不得启动项目代码、构建脚本或下载第三方依赖来解析业务源码；不得把失败包装为 ready。所有阶段独立测试、提交、留证；未通过门禁仅允许继续不依赖该门禁的工作，必须保留阻塞状态。未经授权不得合并 main、发布、推送或修改生产环境。

## 1. 基线、证据与验收债务

### 1.1 来源和当前事实

本规范以以下三份原文为依据：

- V1：`AgentWorkbench_CodeGraph_Canvas_Development_Spec.md`（555 行，§0–§16）。
- 第一轮 `docs/canvas/acceptance.md`（用户提供的 `acceptance.md`）。
- 第一轮 `docs/canvas/cgc-compatibility.md`（用户提供的同名报告）。

报告基线 `main@0782e75`；报告分支 `feat/session-codegraph-canvas`；用户报告提交：

| 提交 | 内容 | V2 处置 |
|---|---|---|
| a45b1ad | G1 Provider/快照/manifest/normalize | 复用，新增真实 worker 与验证 |
| 716f37e | G2 Migration 27、Repository、Service、REST | 复用，必要时追加迁移 |
| 813614f | G3 RightDock、React Flow、源码预览 | 复用，补真实交互验收 |
| 22a965c | G4 九个工具、canvas_refs、事件 | 复用，补真实调用闭环 |
| fb8fdcf | G5/G6 报告、差异、运维、验收脚本 | 保留历史，追加 V2 证据 |

这些提交与结果来自用户提供报告，V2 编制时没有访问本地分支或执行测试。R0 必须用 `git log`、`git show`、实际源码和测试基线核验，不把报告描述当作已独立验证的事实。

### 1.2 已知阻塞与结论边界

| ID | 已观察事实 | 尚待证明的根因 | V2 处理 |
|---|---|---|---|
| B1 | Gateway 索引 60 秒持续 pending，processed_files=0 | 报告定位 run_coroutine_threadsafe 与未运行 loop；仍需实测 loop 状态 | 默认停用 gateway 索引；AW worker 负责作业 |
| B2 | CLI 返回成功约 69 秒；查询仅 Repository，无 File/Class/Function/CALLS | 发现、解析、写库或索引/查询上下文不一致，尚未定位 | 建立逐段诊断；真实事实为成功门禁 |
| B3 | 配置 falkordb，观察到全局 Kuzu 路径 | Windows 回退/配置优先级/context 是否生效，尚未证明不支持独立库 | 显式 context、独立配置与 DB，失败即关闭 |
| B4 | GBK 下 doctor/stats 崩溃；stdio E2E 未完成 | 编码问题和 stdio 问题分别调查 | UTF-8；不强制 stdio，保持边界 |

报告环境：CGC 0.6.13、Python 3.12.16、Windows 11 x64；独立 venv。历史 OpenAPI/工具目录是真实捕获，但不证明功能可用。默认数据库路径 `%USERPROFILE%\.codegraphcontext\global\db\kuzudb` 只作为禁止触碰的既有资产，禁止为测试而删除或重建。

第一轮报告：A01/A02/A03/A18 阻塞；A05/A11/A12 部分通过；其余 11 项包含 AW 侧/构建级通过。665 passed / 1 skipped 排除既有挂起进程级 E2E；AW 侧真实脚本 7/7（A04/A07/A09/A10/A13/A14/A16）不等同于所有完整场景通过。V2 重新验收全部 18 项，不修改原编号、不下调原标准。

## 2. 冻结范围及 V1 → V2 差异

| V1 决策 | V2 决策 |
|---|---|
| HTTP Gateway 为默认传输 | CGC CLI/受管独立 worker 为优先路线；gateway adapter 保留但默认禁用 |
| CGC 后台 job 为索引状态来源之一 | AW 持久化作业为唯一权威；外部进程只提供阶段证据 |
| 每代独立 context/DB | 保持要求，增加物理路径证据、隔离失败 fail-closed |
| CGC 结束后校验 | 强化 manifest 覆盖、节点/边、source hash、读回验证；退出码仅必要非充分条件 |
| 进程回收设计 | Windows Job Object 或经实测等效机制，含 AW 崩溃与重启 |
| Provider Protocol | 保持实际现有签名；兼容新增内部实现，不更换上层 API |
| 原 9 工具、7 事件、REST、DTO | 保持向后兼容；新增可选诊断字段，不另造会话协议 |
| CGC 唯一外部引擎 | 仍优先 CGC；增加有证据的引擎退出决策门禁，未经授权不替换 |

仍仅交付 direct 会话右侧画布；群组共享画布、任务调度拓扑、自动写代码、全量实时 watcher、云端图谱均不在本轮范围。业务 mindmap 与静态代码事实分离；CGC 故障时用户仍可使用业务导图和原检查器，不得将目录树或 AI 推测伪装成调用图谱。

## 3. 目标架构与职责

```mermaid
flowchart TD
  UI[现有 Workbench / RightDock] --> API[Canvas REST]
  AG[现有 Agent Runtime / Harness] --> TOOL[9 个既有 ToolSpec]
  API --> CAN[CanvasService]
  TOOL --> CAN
  CAN --> REP[CanvasRepository / SQLite]
  CAN --> CG[CodeGraphService / Job Coordinator]
  CG --> REP
  CG --> PRO[现有 CodeGraphProvider Protocol]
  PRO --> WORK[CGC Worker Provider]
  PRO -. 保留且默认禁用 .-> GW[Gateway Provider]
  WORK --> PM[Process Manager / Windows Job Object]
  PM --> CLI[锁定版本 CGC CLI 或独立 Python Worker]
  CLI --> DB[每 workspace/generation 独立图数据库]
  CLI --> SNAP[只读受控源码快照]
  CG --> VAL[Integrity Validator]
  VAL --> DB
  VAL --> SNAP
  CAN --> EB[现有 EventBus / WS]
  CG --> EB
  EB --> UI
```

- AW 控制作业受理、授权、隔离、超时、取消、重试、资源预算、版本发布及清理；CGC 只负责受控源码解析与图谱存取。
- 每个 provider 实例/worker 命令上下文绑定固定 workspace_id + generation_id；不接受模型提供的任意 path、URL、命令、Cypher 或 context。
- 同一图数据库同一时刻最多一个持有嵌入式数据库句柄的进程，索引完成后释放所有句柄再顺序执行读回查询；若使用常驻 worker，所有查询经同一进程串行化。
- 业务图谱服务仅依赖规范化 GraphSnapshot，不依赖 CGC CLI 输出格式。渲染、会话、消息及 Runtime 不直接接触上游内部接口。

## 4. R0：基线审计、环境冻结与安全隔离

### 4.1 分支及基线

```powershell
git status --short
git branch --show-current
git log -10 --oneline
git rev-parse HEAD
# 确认实际 G1–G6 提交均包含于 HEAD 后，且工作区干净或采用独立 worktree：
git switch -c fix/codegraph-provider-integration
```

若已有同名分支，检查其基线后使用它或记录新分支名，不覆盖。未提交文件不 stash/删除/强制 checkout，采用经授权的独立 worktree。检查 `src/agent_workbench/codegraph/`、`application/services/canvas.py`、实际 CodeGraphService、`storage/canvas_repository.py`、Migration 27、`tools/canvas_tools.py`、`web/src/features/canvas/`、`events/catalog.py` 和已有测试。输出实际接口签名、状态枚举、调用链、迁移版本、未完成项；不存在的文件不假设已实现。

保存原测试命令与排除理由；核对 `pyproject.toml`/lock、Web lock 和既有进程级 E2E。不得删改旧测试以获取绿色结果。

### 4.2 资产防护和实验环境

- 所有测试使用新建 AW 专属实验根 `.../codegraph-lab/<run_id>/`，里面包含 `config/`、`fixtures/`、`stores/`、`logs/`，每次 run 唯一。根目录登记在实验资产 manifest；只允许清理明确拥有且已经释放的临时资产。
- **禁止接触真实业务 DB。** 不执行 initdb、drop、truncate、reset、删除库目录或全局 context 切换。实验 SQLite 使用新文件，迁移升级测试用专门 fixture 或经批准的脱敏副本，严禁指向现有 ERP/PostgreSQL/其他用户数据库。
- 子进程独立 venv、最小环境白名单，UTF-8：`PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`。禁止继承 API key、DB 凭证、代理认证、项目 `.env` 等。优先用 CGC 实际支持的隔离配置路径；如不支持，使用独立 Windows 账户/受限环境或版本化补丁。不能仅设置 HOME 就假定 Windows 平台目录已隔离。
- 在首次运行会创建数据库的 CGC 命令之前，先静态核对该版本路径解析实现与配置来源，并通过受限目录/权限或隔离测试环境确保不会写全局资产。检查实际生效路径；不安全则停止该实验。
- 源码快照只读：拒绝 symlink、junction、reparse point、UNC/设备路径、路径逃逸与 TOCTOU；继续执行 V1 §5.2 的强制排除及内容哈希。CGC 禁止执行仓库脚本、安装包或联网索引；依赖安装仅限明确的独立 venv 准备阶段。

### 4.3 冻结真实 CGC 契约

在隔离环境检查 `cgc --version`、`cgc --help`、`cgc context --help`、`cgc context create --help`、`cgc index --help`、`cgc query --help`、诊断与配置查看入口；只有 help 或对应版本源码确认存在才执行具体命令。候选命令形式（**不是已验证 0.6.13 参数**）：`cgc context create <name> --database kuzudb --db-path <path>`。必须确认 context 参数位置、非交互选择方式、DB 路径配置优先级、机器可读输出以及是否落回全局。

锁定 CGC 发行包、Python、Kuzu/Ladybug 等候选数据库、tree-sitter 及各语言 grammar 版本/哈希。优先复现原 0.6.13，再逐项更换经证据支持的依赖或版本，每次只改变一个变量。获取匹配发行版源码或实际安装包（记录 tag/commit/wheel hash）；不要用 main 的 API 猜测旧版行为。

产物：`docs/canvas/v2/baseline.md`、`cgc-contract.md`、lock/哈希、`artifacts/acceptance/canvas-v2/r0/` 命令/环境/路径证据。R0 门禁：安全隔离可证明、接口可复现、基线明确；否则停止真实 CGC 实验，不阻塞纯 AW 测试。

## 5. R1：B2 根因追踪及事实验证

### 5.1 最小可复现实验

新增/复用 `scripts/make_cgc_fixtures.py`（存在则扩展）生成两个 Python 项目及两个 TS/TSX 项目；每个项目至少含跨文件导入、类/方法、明确直接调用、同名符号、独有标记。全部为人工创建测试源码，不用用户业务数据。

```text
fixture_py_a/
  app.py           # handler_a -> helper_b；TinyService
  helpers.py       # helper_b；unique_py_a
fixture_py_b/
  app.py           # 同名 handler_a、helper_b；unique_py_b
fixture_ts_a/
  src/gateway.ts   # entryPoint -> routeTo；Gateway
  src/routes.ts    # routeTo；unique_ts_a
  src/View.tsx     # 明确 import 与组件函数
fixture_ts_b/      # 对应同名符号与 unique_ts_b
```

fixture 期待值以 checked-in JSON/测试断言保存：路径、qualified_name、kind、行范围、调用方向、导入目标及源码 hash。对简单直接调用必须核验真实关系；动态调用不可解析另作负向测试，不强行补边。不要通过模型生成期待值后当作实际事实。

### 5.2 调试顺序（不可跳过）

| 阶段 | 取证 | 通过条件 |
|---|---|---|
| 0 配置一致性 | index/query 的有效 context、backend、DB 实际路径 | 同一 generation 同一库，非 global |
| 1 discover | manifest、实际发现路径、忽略规则、工作目录、后缀统计 | 已知源文件均被发现 |
| 2 parse | grammar 初始化、AST root、解析错误/异常 | Python/TS/TSX 最小文件可解析 |
| 3 extract | File/Class/Function 记录及直接调用候选 | 已知符号完整提取 |
| 4 write_nodes | 节点计数、写入异常、事务提交 | 已知节点实际持久化 |
| 5 resolve/write_edges | 候选、已解析/未解析、边计数、提交 | 已知直接调用/导入方向正确 |
| 6 readback | 关闭句柄后同库重开；独立读取结果 | 真实节点、边、路径、行号正确 |

优先调查“index 和 query 实际访问不同数据库”这一假设，不能仅凭 Repository 节点断言解析器失效。捕获异常栈、文件数量、阶段时间和统计。诊断日志可通过受控 wrapper/版本化补丁增强；禁止吞异常或仅抓 stdout 成功文本。涉及 B1 时记录事件循环 is_running、任务调度与执行证据；不强制修 gateway，因为已改变默认传输。

### 5.3 修复策略及验证

顺序：显式配置修复 → 经验证的兼容依赖组合 → 官方已修复发行版（若存在） → 最小源码补丁。若需补丁，保留许可证、上游 commit、补丁 diff、版本标识、可重复构建 wheel 和针对失败路径的回归测试，不能直接改生产 site-packages。上游报告可准备 issue 草稿但未经授权不发布、不上传业务源码。

索引校验由 AW 独立执行，最少包含：manifest 中合法文件存在、非空可解析 fixture 有 File/符号、已知直接边存在、边端点合法、所有源码路径属于快照、source hash 匹配。空项目可返回明确 `EMPTY_WORKSPACE`/业务允许的空结果，不能凭空要求所有真实项目都有 Class/Function；真实非空项目必须根据语言/文件覆盖与实际解析统计判定，不将任意单个节点作为全覆盖证明。记录 eligible_files、discovered_files、parsed_files、indexed_files、failed_files、unresolved_calls；上游无法提供的值使用 null + warning，禁止填 0 冒充测量。支持范围内关键文件缺失或无法核实必须失败，不发布新代。

R1 门禁：Python、TS/TSX 真 fixture 通过已知事实断言；反向测试（仅 Repository、错误 DB、解析失败、部分写入、无效路径）均失败且无 ready。未通过可继续 R2/R3 的独立基础设施，但不能开放真实 provider。

## 6. R2：工作区与 generation 数据库隔离

数据根沿用 V1 概念：

```text
<aw-data>/codegraph/<workspace_id>/<generation_id>/
  source/          # manifest 对应快照，只读
  db/              # 独立图数据库
  config/          # 独立配置/上下文
  manifest.json
  generation.json  # AW 所有权与绑定元数据，不是 CGC 原生配置
```

使用现有 workspace 身份与 generation UUID；实际 root canonicalization 继续执行 V1。每代记录 provider version/backend、相对 store path、配置 fingerprint、manifest_hash、DB 实际规范路径和必要的文件身份。AW 所有权记录不得由模型或上游输出自行决定。context 名称由 AW 生成，不调用全局 `switch_context` 改默认状态。

隔离三层：配置路径隔离（不会读项目/用户全局配置）+ 物理 DB 隔离（不同 canonical path 与文件身份）+ 查询/业务授权（session→workspace→generation）。使用受管的专属 context；如果 CLI 不允许每命令显式绑定，则采用独立 worker 在进程内一次性注入配置，并证明不会回退 global。只要实际 DB 路径不明、与允许路径不符或后台回退，即 `PROVIDER_ISOLATION_VIOLATION`，禁止查询和发布。

实验：A/B 同名符号，独有标记互不可见；同一 workspace G1/G2 不共享 DB；并发、串行、重启均复测；拒绝伪造 generation、路径穿越、跨 workspace 读写及旧代覆盖；在隔离环境的模拟全局配置设置哨兵，确认未被修改。原用户全局 CGC DB 不参与哨兵实验。物理路径不同不等于授权通过，必须有负向 REST/工具测试。

R2 门禁：A03 完整通过（实际物理隔离 + 业务隔离），不同代互不污染；不能证明则 provider 禁用。不得将全局数据库按 repo 属性过滤作为替代交付。

## 7. R3：CGC Worker Provider 和受控进程管理

### 7.1 文件职责（以 R0 实际代码为准）

```text
src/agent_workbench/codegraph/
  provider.py              # 保持既有 Protocol
  contracts.py             # 兼容扩展内部诊断模型
  cgc_gateway.py           # 原 adapter，默认禁用
  cgc_worker.py            # 新 provider；所有上游协议映射在此
  process_manager.py       # 启动、取消、超时、进程树、句柄回收
  isolation.py             # DB/配置绑定验证与所有权检查
  integrity.py             # 索引读回、覆盖率、事实校验
  snapshot.py              # 复用原快照/manifest
  normalize.py             # 复用原节点/边归一化
  queries.py               # 固定只读查询模板
src/agent_workbench/application/services/
  codegraph.py             # 已存在则增量修改，否则按实际服务分层抽取
  canvas.py                # 保持业务接口，修正 job 完成及投影
src/agent_workbench/storage/
  canvas_repository.py    # 作业 CAS、原子发布、恢复
  migrations.py           # 仅需要时追加下一可用迁移
```

禁止在 RuntimeManager、CanvasPanel 或 router 内拼装 CGC 命令。上游 worker 的启动不由 AI 控制；UI/工具仅发起既有受控索引请求。

### 7.2 Provider 契约

V1 目标签名如下；R0 以已落地签名为准，新增 provider 适配它而不是强迫所有消费者改写：

```python
class CodeGraphProvider(Protocol):
    async def start(self, spec: IndexGenerationSpec) -> ProviderInfo: ...
    async def submit_index(self) -> str: ...
    async def poll_index(self, provider_job_id: str) -> ProviderJobStatus: ...
    async def search(self, query: str, limit: int) -> SearchResult: ...
    async def project(self, request: GraphQuery) -> GraphSnapshot: ...
    async def close(self) -> None: ...
```

`submit_index` 只受理本地 worker 任务并返回 AW 内部可映射 job 标识，不等待完整索引；`poll_index` 从 worker 管理状态获取进展，不依赖 CGC gateway job 进度。若需 `cancel_index`，使用可选能力接口或内部 ProcessManager，保证旧 provider 兼容。`close` 幂等，释放所有句柄。读请求必须绑定已验证代次，禁止在 building DB 上查询。工作区路径、context、DB 路径只来自 AW 创建的 spec。

CLI 适配优先使用实际验证过的机器可读输出。如果 CLI 仅返回 rich 表格、混杂日志或不支持稳定结果，则使用独立 venv 中的版本锁定 Python worker 封装经过验证的 CGC 接口；禁止解析任意自然语言终端输出当事实。worker 采用固定 JSON 协议（stdin/stdout 单次请求或 JSON Lines），stderr 专供日志；上游原始结构需先 schema 验证，再转换为既有 AW DTO。示例为 **AW 自定义协议，不是官方 CGC 命令/API**：

```json
{"protocol_version":1,"request_id":"req_001","op":"project","mode":"callees","node_id":"n_123","limit":50,"depth":1}
```

```json
{"protocol_version":1,"request_id":"req_001","ok":true,"result":{"nodes":[],"edges":[],"truncated":false,"warnings":["No resolved static edges in requested scope"]}}
```

worker 的 generation 配置在启动时固定；请求没有 root、db_path、raw_cypher 或任意命令字段。内部节点 ID、label、属性、边方向来自 R1 实际 schema。所有响应限制字节、深度、记录数并验证 request_id；未知字段/操作、协议版本不符、畸形 JSON、嵌套错误、超限一律拒绝。合法空结果需警告，不证明无依赖。若无安全参数绑定，禁止拼接用户字符串；采用有限固定查询后本地过滤，或者经过验证的官方参数化接口。

### 7.3 进程管理实施要求

- 使用绝对路径指定经锁定的 venv 解释器/入口，参数数组启动，`shell=False`，固定 cwd、环境白名单、超时、输出上限。禁止用 PATH 猜测任意 `cgc`，禁止模型输入命令参数、`cmd /c`、PowerShell 脚本拼接。
- Windows 优先 Job Object（KILL_ON_JOB_CLOSE），在子进程执行用户态业务前完成 job 绑定；验证无 breakaway 逃逸；若采用等效实现，必须通过父进程强制退出/多级子进程/快速退出/PID 重用测试。仅 `taskkill /IM` 或按名称清理不合格。若当前运行环境不能保证进程树所有权，拒绝开启真实索引。
- stdout/stderr 并发排空，防止管道死锁，限制单行、总字节与日志留存；超时和取消时先请求受控停止，短暂 grace 后强制终止所属进程树，等待句柄释放，验证无存活后落终态。
- 记录 run_id、pid、进程创建时间、实际 executable、owner token/标识、开始时间、generation、exit code；不能仅依据 PID 杀进程。AW 重启发现遗留记录时，只有能证明所有权和同一进程身份才清理；不能证明则 quarantine 对应 DB、标记 interrupted，不触碰未知进程。
- 同一数据库建立跨进程互斥（不能只有 asyncio.Lock）；默认全局 1 个索引作业，每 workspace 1 个；读操作对同一 DB 串行或同进程服务；不得让两个进程同时打开 Kuzu/Ladybug 数据库。锁持有范围包括 open、query、close；验证取消/异常均释放。禁用 provider 时不启动第三方进程。
- 沿用 V1 初始阈值：启动 30s、查询 15s、索引 15min，均为配置默认值而非实测保证；资源压力下可拒绝新作业。索引不占满 FastAPI event loop，不阻塞普通聊天；进程控制/阻塞 IO 放到适当异步子进程或受控 executor。

R3 门禁：真实 fixture 经 AW provider 索引并查询；无 HTTP gateway 依赖；取消、超时、输出异常、进程树测试通过；仅使用 fake 进行的单测必须单独标注，不能通过 R3 真实门禁。

## 8. R4：作业生命周期、数据迁移及原子发布

### 8.1 状态机（兼容 V1，不改名造成历史数据损坏）

保留 V1 已定义的 `queued → snapshotting → indexing → validating → ready`。若实际 Migration 27 采用不同枚举，记录映射并追加迁移，禁止直接编辑已执行的迁移。V2 不引入含糊的 running 取代 snapshotting/indexing；UI 可把二者归为运行中。

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> snapshotting
  snapshotting --> indexing
  indexing --> validating
  validating --> ready: 真实读回 + 原子发布
  queued --> cancelled
  snapshotting --> cancelled
  indexing --> cancelled
  validating --> cancelled
  snapshotting --> failed
  indexing --> failed
  validating --> failed
  queued --> interrupted
  snapshotting --> interrupted
  indexing --> interrupted
  validating --> interrupted
```

所有非终态均可因合法失败、取消、崩溃进入相应终态（图示不穷举）；终态禁止反向跃迁，重试创建新 job/new generation。generation building→ready→stale/superseded，异常为 failed/cancelled/interrupted。索引任务不等于 Agent turn；任务完成不启动新的 AI turn、群组接力、消息发送或源码执行。预算暂停/停止语义沿用现有 Harness；索引是受理后的独立本地 job，取消其投影与取消共享 job 分开，不能擅自停止其他会话正在使用的索引。

### 8.2 存储与迁移

复用 Migration 27 实际 tables（workspaces/generations/jobs/documents/views/operations/revisions）。仅当现有字段不能表达要求时，追加下一未使用版本，支持旧数据原样读取；禁止重新初始化 SQLite 或改写旧 migration。建议新增内部元数据（实际列名 R0 核对）：

| 数据 | 建议字段/用途 |
|---|---|
| generation | provider fingerprint、backend、manifest hash、隔离证明、validation report、coverage、完成时间 |
| job | run token、owner、cancel_requested、状态版本或 CAS 条件、worker identity、deadline、最近进展、错误码 |
| workspace | active_generation、当前构建标识或可验证发布栅栏 |
| pending projection | canvas_id、expected_revision、原 workspace/generation 绑定、授权及取消状态（复用现有记录） |

诊断字段优先复用现有 stats/progress/error JSON，避免无意义迁移；需要约束/索引的字段才独立列化。job 唯一在途约束必须覆盖 queued/snapshotting/indexing/validating；相同 workspace+manifest+provider fingerprint 的并发非 force 请求可合并，force 不隐式触发、不能抢占已有 job。所有 SQL 参数化，跨 workspace 关系服务端二次校验；SQLite 写事务不能跨进程执行/网络请求持有。

### 8.3 真实成功判定与发布协议

1. 安全快照 + manifest 完成，绑定新 generation；旧 active 保持可读。
2. 启动 worker，捕获阶段数据；外部退出码 0 只进入 validating。非零、超时、取消进入明确终态。
3. 释放写句柄，独立重新打开同库；验证 backend/路径、snapshot/manifest、真实事实、来源、完整性与覆盖。重新检查当前工作树指纹；构建期间内容变化不得把旧快照宣传为最新版本（本轮默认拒绝发布为 ready，记录 `WORKSPACE_CHANGED_DURING_INDEX`，保留旧 active 并提示重建）。
4. 用同一 SQLite 事务锁定/核对 workspace、job 状态和 run token、取消标记、generation 所有权、发布栅栏；确保无更新作业已成功、无取消已赢得竞争。CAS 写 job=ready、generation=ready、active_generation=new；旧 active 置 superseded/stale（依现有语义）。失败回滚，不发 ready。
5. commit 后发送 `codegraph.index.finished`；随后按原 pending projection 记录受控生成画布。每个投影事务再次核对会话/当前 workspace/权限/文档 revision/取消状态；投影失败是文档失败，不回滚已验证图谱。断线/事件丢失经权威 GET 恢复，不承诺 exactly-once。

伪代码（内部逻辑示意，方法名与实际仓库适配）：

```python
result = await worker.run_index(spec, cancellation)
require_successful_exit(result)
await worker.release_index_handles()
evidence = await validator.readback(spec, manifest)
require_verified_facts_and_isolation(evidence)
require_current_manifest(spec)
with repository.transaction():
    repository.assert_publish_fence(job_id, run_token, generation_id)
    repository.mark_generation_verified(generation_id, evidence)
    repository.swap_active_generation(workspace_id, generation_id)
    repository.finish_job_ready(job_id, run_token)
# only after commit
await publish_finished(job_id, status="ready")
await materialize_authorized_pending_projections(job_id)
```

取消与发布必须有单一线性化点：取消标记在发布事务前成功则永不 ready；发布已成功则取消返回现有 conflict，不回滚已完成代。锁、进程树与租约在 finally 路径释放。失败/取消/interrupted 不能删除旧代，不能覆盖旧图；未验证目录只标记 quarantine 或在满足所有权与无句柄条件后清理。

### 8.4 重启、stale 与引用保留

- AW 启动扫描未终结 job；核对所有权、回收可确认子树、标记 interrupted、恢复原 active 指针及 loading 文档状态。不得根据历史 stdout/DB 存在推断 ready。若上次事务已 commit，则维持已提交状态，经 GET 恢复；不会再次索引或重复投影。
- 复用 V1 文件写入/patch/命令后的保守失效触发；外部修改在打开画布、查询、引用发送前检查 manifest（可节流但涉及真实引用时重新核验 hash）。不增加全量 watcher。过期旧图明确标 stale；刷新使用新 generation，失败保留旧图。
- 旧代快照/DB 保留至无读取租约及无有效文档依赖，遵循 V1 retention 策略；清理只能处理 AW 所有、位于受控根内、路径身份核验通过的资源。不自动删除用户工作区或 CGC 全局目录。
- V1 旧画布可以恢复业务图；若旧 provider 曾产生未验证事实，不得被升级时自动认证为 ready。标记 unavailable/stale 并提示重新索引。读写权限撤销时立即拒绝新查询并清理相应 UI 缓存。

R4 门禁：作业故障注入、提交前后崩溃、取消竞态、同指纹并发、外部变更、旧代保留、DB 锁与重启恢复；A05/A11/A12 后端真实通过。

## 9. 兼容前端、REST、工具、事件及消息契约

### 9.1 既有接口不重造

以实际 OpenAPI 和 V1 §8 的 REST 路由、现有实现为准；保留 9 个工具：`codegraph_status`、`codegraph_index`、`codegraph_search`、`codegraph_relations`、`canvas_open`、`canvas_get`、`canvas_expand`、`canvas_patch`、`canvas_highlight`。不向模型开放 provider 切换、任意查询、进程操作、全局 context 或删除 DB 工具。`read`、`canvas_edit` 和源码 `write` 继续独立；工具及 REST 共享 service 校验，拒绝操作不得产生任何副作用。现有 adapters 不支持工具桥接时明确标记 unsupported。

现有 7 个事件：`codegraph.index.started`、`codegraph.index.progress`、`codegraph.index.finished`、`canvas.opened`、`canvas.updated`、`canvas.view.updated`、`canvas.deleted`。不新建 WebSocket，不增加无必要事件类型。进度字段追加 optional phase、progress_counts、error_code，保持旧字段可用。事件仅通知、不能直接广播全量图谱；延续 event_id/seq 去重、revision 判断及 GET 恢复。

状态 API 保留现有 `provider_ready` 语义并明确：只有当前已安装 provider 的能力门禁与隔离自检通过才 true；不等于当前 workspace 已有有效索引。建议可选 `provider_state: disabled|unavailable|ready`、`provider_version`、`backend`、`reason_code`、`active_generation_id`、`job_state`、`coverage`、`warnings`。不要把进程路径、配置秘密、原始 stderr 或绝对用户文件路径暴露给模型。文档 status/索引 job state 继续分离；暂无图谱时文档为 loading/failed，不把 provider_ready=true 当画布 ready。

错误建议映射到已有 envelope 与 HTTP status（若仓库已有等价码则复用并冻结映射）：

| 错误 | 行为 |
|---|---|
| PROVIDER_UNAVAILABLE / PROVIDER_ISOLATION_VIOLATION | 禁止真实查询/索引；UI 说明，普通聊天正常 |
| INDEX_EMPTY_FACTS / INDEX_INCOMPLETE / INDEX_SCHEMA_MISMATCH | job failed；保留旧 active；脱敏诊断 |
| WORKSPACE_CHANGED_DURING_INDEX | 拒绝发布；提示刷新 |
| INDEX_TIMEOUT / INDEX_CANCELLED / INDEX_INTERRUPTED | 明确对应终态；不伪造 ready |
| WORKSPACE_REQUIRED / PERMISSION_DENIED | 既有 4xx；不得创建后台作业 |
| REVISION_CONFLICT / STALE_REFERENCE | 409；用户重新确认，不覆盖、不发消息 |
| INDEX_NOT_READY | 返回当前 job 状态或明确错误；不可隐式启动 force |

### 9.2 UI 修补与真实交互

RightDock 保持同一右侧容器，检查器和画布页签可切换；用户手动打开业务 mindmap 无需 CGC。真实事实图显示 indexing/validating/stale/failed 状态，失败时展示简短错误与手动重试，不循环自动重试；如已有旧代，展示明确版本和过期标记。支持 structure/dependency/mindmap 原三类；静态边不可编辑，业务节点可通过版本化 PATCH 编辑、撤销、绑定；所有交互不修改源码。

仅当前会话、当前 workspace、未处理的 `canvas.opened` 且 `open_intent=true` 自动切换；重连重放、后台会话、已关闭画布的普通更新不强开。消息 `canvas_refs` 沿用原结构（canvas_id/node_id/canvas_revision/generation_id）；发送时服务端核验身份、权限、版本、源码 hash；过期/跨会话/未知节点拒绝，不能仅依赖前端 chip。真实元数据与 context assembly 一致，注释/业务文字作为不可信数据，不授予写权限、不触发新执行。参考 V1 §10–§12 保留上下文预算、最大节点数、查询裁剪、源码预览、布局与主题规格。

### 9.3 兼容限制

保留 V1 schema_version=1 的 CanvasDocument/GraphSnapshot/CanvasView/SourceRef/CanvasNodeRef。现有 `origin=cgc_static` 仅真实 CGC 静态事实使用，derived/user/agent_proposed 不冒充事实。若新增 provider 能力/覆盖字段，保持 optional；如未来替代引擎需要新增来源值或 schema_version，另经退出门禁设计兼容迁移，不在本轮悄然改变。

默认限制延续 V1：初始 100 节点/200 边，单次追加 50/100，单画布 500/1000，最大深度 3，源码 200 行/32KiB，工具摘要 12,000 字符、引用总 4,000 字符（最多 10 个），DTO 1MiB、事件 4KiB，单文件 2MiB、快照 250MiB/20,000 文件。超限显式截断与覆盖不足，不将部分结果标为完整。性能目标与真实测量分开。

## 10. R5：完整真实验收，不允许降低 V1 标准

### 10.1 A01–A18 验收矩阵

每项分别记录 `PASS / PARTIAL / BLOCKED / FAIL / NOT_RUN`，附运行日期、基线 commit、fixture/实际环境、真实 provider 标记、命令退出码、断言及证据文件；`PARTIAL`、`BLOCKED`、`NOT_RUN` 不计通过。V1 中标为构建级通过或 AW 侧通过的项目必须补足真实运行证据。单元测试、fake provider、浏览器构建、真实 provider、真实模型调用分别报告。

| 编号 | V2 强制验收条件 | 主要证据 |
|---|---|---|
| A01 | Python 真实 File/Class/Function、已知直接调用边与准确源码定位 | fixture 期待值、实际图谱查询、readback 断言 |
| A02 | TS/TSX 真实 File/Class/Function（或实际 schema 的等价符号）、跨文件 import 与受支持直接调用；如实列出语言限制 | TS/TSX fixture 图谱、源码对照 |
| A03 | 两个 workspace 独立物理 DB、同名符号/独有标记不泄漏、跨会话与跨代拒绝；重启及并发复测 | 实际规范路径、隔离测试、负向权限测试 |
| A04 | 真实工具调用经原 ToolRegistry/Runtime、CanvasService、落库、WS，右侧画布自动打开；普通聊天不自动打开 | 原生 adapter 调用日志、浏览器录像/截图、事件记录；真实模型与确定性测试区分 |
| A05 | 无索引时 job 真实推进，聊天仍可用；完成后 loading 文档自动投影为 ready，不增加 AI turn；失败显示真实错误 | 真实 worker 进度、WS/REST、turn 计数 |
| A06 | 浏览器中真实图缩放、拖动、搜索、展开、折叠、源码定位、截断提示及旧检查器可用 | Playwright 断言、截图 |
| A07 | 用户选中真实节点形成引用 chip，经原发送入口，服务端真实校验并注入可信元数据；消息只发送一次 | 请求、消息元数据、turn 上下文及负向用例 |
| A08 | 业务图新增/移动/连接/删除/撤销/绑定，重启恢复；事实层与源码不变 | PATCH/CAS、重启前后状态、源码 hash |
| A09 | 无 read / 无 canvas_edit / 跨工作区 / 路径穿越 / 链接逃逸 / 伪造 node_id 均拒绝，且无副作用 | 真实 REST 与工具权限测试，作业/文件/DB 状态对照 |
| A10 | 重复 request_id 不增 revision，冲突 payload 拒绝，同 revision 并发仅一方成功；乱序/重复 WS 不强开旧画布 | 并发事务、事件重放、浏览器断言 |
| A11 | 已知函数新增/删除、未提交文件修改及 import 变化后真实 stale→新代收敛；失败保留旧 active | generation/manifest、真实关系差异、失败注入 |
| A12 | 真实 worker 超时、取消、强制退出、AW 重启，终态正确，无孤儿进程/双写；提交前后故障与取消发布竞态 | Windows 进程树证据、作业持久化、锁及 DB 路径 |
| A13 | 两会话切换、后台完成、解绑/删除、权限撤销，不弹错图、不泄露旧工作区、不删除共享索引 | 真实浏览器、多会话和权限测试 |
| A14 | CGC 未安装、错误协议、超时、空/截断、非法边、超量及隔离不符均真实降级，普通聊天正常 | 真实缺失依赖/超时及协议负向用例；fake 补充覆盖 |
| A15 | Windows Web 浅深主题、拖宽、窄屏 overlay、键盘操作、文字可读、旧检查器功能 | 实际浏览器尺寸、截图、可访问性断言 |
| A16 | 现有会话发送/暂停/停止、工具权限、预算恢复、群组接力、旧拓扑、检查器、原索引全部无回退 | 原回归套件及 E2E；明确排除的既有挂起用例及影响 |
| A17 | 含 .env/测试密钥/链接或 junction/恶意源码注释的 fixture；排除、不注入权限、不外传、不执行源码 | 真实快照 manifest、系统行为、日志脱敏与负向权限测试 |
| A18 | 当前 AgentWorkbench 工作树的受控快照真实索引，至少 3 个独立符号/关系人工对照源码，覆盖、耗时、峰值内存和磁盘记录 | commit/manifest、查询结果、源码位置、性能报告、实际画布截图 |

A12 从 V1 gateway 杀进程场景调整为默认真实 worker；若 gateway 仍作为可启用路径交付，也必须通过相同生命周期测试，否则保持禁用并标记 unsupported。A04 允许确定性 fake 模型验证实际工具执行链，但不能以此代替 V1 要求的真实模型工具调用证据；若没有用户授权的可用模型凭证，标记该子项阻塞，不擅自读取他人密钥、不冒称真实模型已通过。

### 10.2 测试分层与建议运行入口

新增测试按当前仓库命名规范落地，不创建平行测试体系。建议在已有真实验收脚本中扩展参数，或新增 `scripts/acceptance_canvas_v2.py`，必须拒绝在 real 模式加载 fake provider。每次运行写可机器校验的 JSON 报告。

| 测试类别 | 必须验证 |
|---|---|
| 单元 | schema 归一化、错误分类、manifest、权限、CAS、终态与发布条件 |
| provider 真集成 | CGC 真实进程、真实数据库、fixture 事实、路径隔离、重开读回 |
| 进程故障注入 | timeout、cancel、父进程被强杀、子进程树、PID 重用保护、同库互斥 |
| SQLite 服务/API | 空库迁移、旧 migration 27 升级、旧文档读取、事务、并发、重启 |
| Web 单测 | 状态映射、revision、事件 scope、引用 chip、旧 InspectorPanel |
| Playwright E2E | 真实 backend/provider；UI 图谱、AI 自动调出、切换/引用/刷新/恢复 |
| 全局回归 | 现有运行控制、群组、会话、权限、测试与构建门禁 |

执行命令（根据 R0 核实的仓库脚本调整；以下不是已经运行结果）：

```powershell
python -m pytest -q
python scripts/check_boundaries.py --strict-size
python scripts/check_feature_parity.py
# 真实 provider 验收入口：必须使用独立测试根和真实 CGC
python scripts/acceptance_canvas_real.py
# 或经 R5 落地的 V2 real 验收入口
Push-Location web
npm run typecheck
npm run lint
npm run test
npm run build
npm run e2e -- canvas.spec.ts
Pop-Location
```

原挂起进程级 E2E 单独调查：记录具体文件/用例、超时、调用链、是否基线已存在及本次修改是否影响；用受控测试进程和超时运行，不能靠无限等待、删测试或虚报全量绿灯。不受本次影响且无法修复的既有挂起，须单列 release exception 供用户决定；不能用其掩盖 A12 或 A16 的新增回归。

性能沿用 V1：100 节点/200 边的交互目标；ready 后首次画布本地 p95 目标 2 秒以内。记录机器环境、真实索引耗时/阶段耗时、峰值进程树内存、磁盘、查询 p50/p95（记录样本数）、前端交互响应。不要以微型 fixture 推断大型项目索引性能；资源超限时真实拒绝或显式降级。

R5 门禁：A01–A18 全部 PASS 方可宣称原规格完整交付。缺少真实模型、Windows 环境或测试依赖即标 BLOCKED；未通过时仍可以交付已完成整改分支和证据，但禁止正式启用未验证 provider。

## 11. R6：运维、发布、回滚及引擎退出门禁

### 11.1 配置和发布

- Feature flag 默认维持安全状态；未通过 R1/R2/R3 真集成门禁的 provider 不得启用。正式启用还需 R4/R5 安全和验收门禁，并由用户决定。
- 运维页/诊断输出真实 CGC 版本、provider 类型、backend、隔离自检、能力覆盖、索引状态、已知限制及重试指引。配置只由 AW 管理端修改，不让 AI 自行安装/升级/替换引擎。
- 保留 V1 普通聊天零依赖启动要求。禁用 provider 后原会话、检查器、业务 mindmap、Runtime 和原文本索引正常。
- 部署前记录当前运行版本、数据目录及迁移版本，测试在隔离副本上启动/回滚；不得自行重启用户线上实例或占用既有端口。需要实际运行验证时使用独立测试实例/端口，避免冲突。
- 回滚优先禁用 feature flag 并停止 AW 自己的 worker；保留 SQLite 新表、已保存业务导图与历史 generation。代码回滚使用明确提交的 revert 或已授权切换分支；不得 reset --hard、清理用户工作区、降级删除表、删除用户数据库。旧版本能否读取新数据必须在副本上验证，不能凭假设承诺兼容。

### 11.2 CGC 修复失败的退出机制（需用户批准）

不要无限期等待上游，也不要无证据地连续更换引擎。完成 R0/R1/R2 的根因调查和可重复最小修复尝试后，若仍无法达到 A01/A02/A03 或安全隔离，提交 `docs/canvas/v2/engine-decision.md`：

1. 实际失败阶段、堆栈、最小复现、已验证版本/依赖组合、补丁与未解决原因。
2. 继续修复 CGC 与替换 provider 的维护成本、Windows 兼容性、许可证、语言覆盖、调用关系准确性、物理隔离、性能、打包、安全风险。
3. 候选验证：优先评估现有 AW 文本/符号索引能否复用；Tree-sitter + SCIP 作为候选组合（不是默认已可用的完整引擎）。Tree-sitter 负责语法事实，SCIP 负责适用语言的符号/引用索引，调用边仍需可验证语义解析；不能把引用边直接当 CALLS。SCIP 若要求运行项目构建或下载依赖，需独立授权与受控环境，默认不允许。
4. 以同一 Python/TS/TSX fixture、真实事实读回、隔离、取消、资源限制比较候选，禁止用目录树替代调用关系。候选 POC 只在实验分支/目录，不修改正式 provider、schema 或数据。
5. 用户批准后另立引擎替换实施方案；保留 Provider Protocol、CanvasService、UI、工具与事件体系。新来源 origin/schema 做版本化兼容，旧代不得被误标为新引擎事实。

如果 CGC 可修复，走锁定依赖/补丁路线，不触发替换。若无法修复且未获批准，保留 unavailable 状态和完整证据；不是任务成功。

### 11.3 交付物、提交及门禁

| 阶段 | 交付 | 建议 commit |
|---|---|---|
| R0 | 基线、版本契约、隔离实验环境 | docs(codegraph): freeze v2 baseline and contract |
| R1 | B2 根因、最小修复、真实事实校验 | fix(codegraph): validate real symbol and relation indexing |
| R2 | context/DB 隔离、工作区与代次验证 | fix(codegraph): enforce physical generation isolation |
| R3 | CLI/worker provider、进程管理与异常测试 | feat(codegraph): add supervised CGC worker provider |
| R4 | 作业状态机、原子发布、重启/取消/stale | fix(canvas): persist and recover verified index lifecycle |
| R5 | A01–A18 真实 E2E、全量回归与性能 | test(canvas): verify real provider and browser acceptance |
| R6 | 运维、回滚、最终报告、引擎决策（如需） | docs(canvas): finalize v2 acceptance and operations |

提交顺序须反映实际完成情况，不创建虚假的完成提交。R1 和 R2 存在依赖时允许先做隔离验证再回到 R1；记录实际顺序，不能跳过二者门禁。每阶段报告独立列出通过/失败及后续依赖。

交付目录建议：

```text
docs/canvas/
  development-spec-v1.md          # 保留历史原文（若已有，沿用文件名）
  development-spec-v2.md          # 本文
  acceptance.md                  # 保留原报告，可另建 v2 索引链接
  cgc-compatibility.md            # 保留第一轮证据
  v2/
    baseline.md
    cgc-contract.md
    root-cause.md
    isolation.md
    architecture-diff.md
    operations.md
    acceptance.md
    engine-decision.md            # 仅需时
artifacts/acceptance/canvas-v2/
  r0/ r1/ r2/ r3/ r4/ r5/ r6/      # 脱敏证据，不存原始敏感数据
```

依赖 lock、源码补丁、测试及报告必须可重现；不把整个图数据库、用户源代码快照、凭证、机器私有日志或超大构建产物加入 Git。报告中的路径脱敏但仍保留可核验的相对位置和不同数据库身份；用户本地原始证据按访问权限留存。

最终交付报告必须包括：实际起点与最终 HEAD、阶段提交、V1 差异、B1–B4 状态与根因证据、A01–A18 逐项状态、真实/模拟测试计数、全部排除项、真实浏览器证据、实际索引覆盖/性能、权限及数据库安全验证、部署/回滚操作、当前 feature flag、待用户决定事项。未跑的项写 NOT_RUN，未证实的根因写 hypothesis。

## 12. 最终完成定义（Definition of Done）

用户在 AgentWorkbench 当前 direct 会话中说“展示当前仓库的代码架构”，Agent 通过既有受控工具发起真实索引；AW 自主管理 worker、实际隔离数据库与作业生命周期；只有验证真实事实后才发布 generation，右侧自动展示可交互图谱。用户选中节点继续对话，源码、符号、关系、版本、权限与引用均可核验。修改代码后旧图标记 stale，刷新生成真实新代；失败/取消/崩溃保留最后有效图谱，普通聊天及业务 mindmap 不受影响。

**验收底线：** A01–A18 不降标；无 fake 冒充真实、无擅自初始化既有数据库、无跨工作区泄漏、无孤儿进程、无未经授权发布。任何阻塞都必须明确报告，不能以完成 G0–G6 的形式或测试总数取代实际能力。

## 13. 参考与编制声明

- 原 V1 规格书 §5.1–5.4、§6–§12、§13–§16：原 Provider Protocol、状态机、接口、数据契约、限制及验收继承依据。
- 第一轮验收报告：A01–A18 状态、665 passed / 1 skipped、AW 侧 7/7、构建与回归证据。
- CGC G0 兼容性报告：0.6.13 环境、HTTP 契约、B1–B4 观察与初步定位。
- CGC 官方仓库及文档（继承 V1 参考）：https://github.com/CodeGraphContext/CodeGraphContext 、https://codegraphcontext.github.io/guides/contexts/ 、https://codegraphcontext.github.io/reference/config/ 。具体命令、依赖和 API 以 R0 核实的安装版本为准。

本文件为设计与实施指令，不是第二轮执行结果。未重新运行用户本地代码、CGC 或 Windows 进程测试，也未独立核实用户报告分支的实际最新 HEAD；B2 根因、CGC context 命令有效性及最终可用版本留待实测。本文主动决定采用 AW 管理的 CLI/worker 优先、gateway 默认停用、保持原状态枚举、逐代原子发布及引擎替换审批门禁；若现有代码实现与目标设计不符，R0 记录差异并采用最小兼容改动。
