# AgentWorkbench QA 测试工具链

四套工具，全部打真实后端（真 SQLite、真事件总线、真 worker、真工具执行），
只把"模型"替换成本地 Fake LLM，因此失败可以直接定位到产品代码。

| 套件 | 解决什么问题 | 入口 |
| --- | --- | --- |
| Fake LLM 场景矩阵 | 供应商异常（超时/断流/截断/500/空响应/幻觉工具）下系统是否收敛、是否误记成功 | `pytest hypothesis/test_provider_scenarios.py` |
| Hypothesis 领域不变量 | 状态机 / 预算硬上限 / 守卫 / 副作用幂等 / 代码图谱隔离的纯逻辑性质 | `pytest hypothesis/test_domain_invariants.py hypothesis/test_codegraph_invariants.py` |
| Hypothesis 有状态 API | 会话生命周期（建→发→改名→归档→删）与消息隔离 | `pytest hypothesis/test_api_stateful.py` |
| Schemathesis 契约扫描 | 145 个 OpenAPI path 的只读全量 + 写操作白名单两轮扫描，抓 5xx 与契约漂移 | `python schemathesis/run_contract.py <label> <max-examples>` |
| Playwright | 真实浏览器：聊天/工具/停止/续跑/刷新；画布作业状态机、revision 锁、会话隔离 | `npx playwright test e2e/qa-chat.spec.ts e2e/qa-canvas.spec.ts` |

## 一键运行

```powershell
cd G:\aw-merge\qa
.\run-all.ps1                       # 起隔离环境 + 四套全跑
.\run-all.ps1 -Only hypothesis      # 只跑一套
.\run-all.ps1 -Label qa2 -SkipEnv   # 复用已有环境
```

产物：

- `qa\.run\<label>\`：`data-root`（独立 DB）、`workspaces`、`logs`、`env.json`、`backend.json`
- `qa\reports\`：`hypothesis-junit.xml`、`schemathesis\{read,write}\{junit.xml,report.json,html}`、`playwright\`、`run-summary-<label>.json`

## 隔离保证

- 后端以 `AGENT_WORKBENCH_DATA_DIR` + `--data-dir` 双参数指向 `qa\.run\<label>\data-root`，`harness/env.py` 在启动前断言该路径位于 `qa\.run` 下且不等于真实数据目录。
- 端口由系统分配，每次 `up` 都会变，**一律以 `qa\.run\<label>\env.json` 为准**，不要硬编码。
- 危险端点不参与 fuzz：`/system/shutdown`、`/system/crash`、`/models/probe`、`/web-accounts*`、`/codex/accounts/login*`。
- 每个场景独立 model / session / workspace，避免串味。

## 常用命令

```powershell
$env:PYTHONPATH='G:\aw-merge\src'
python -m harness.env up --label dev [--web-dist G:\aw-merge\web\dist]
python -m harness.env status --label dev
python -m harness.env down --label dev
python -m harness.smoke dev        # 冒烟：模型流式 + 真实 list_files + 落库
python -m harness.diag <scenario>  # 单场景取证：会话/消息/工具/错误
```

## 已知产品约束（写测试必须遵守）

1. 会话权限不能越过 Agent 默认权限：要 write/terminal/canvas_edit，必须先建 Agent 并授权，否则 `POST /sessions` 返回 400。
2. 预算只对"任务轮"生效：裸会话没有 `task_id`；要验证预算必须走 `POST /groups`（`handoff=task` + `budget`）或协作路径。
3. `GET /sessions/{id}/errors` 的 `latest` 只有 `category`/`turn_id` 等字段，没有 `message`；超时断言应看 `category == "Timeout"`。
4. Fake LLM 用消息前缀 `[[S:scenario]]` 切换场景，控制面 `POST /__control/{scenario,reset,log}`。
