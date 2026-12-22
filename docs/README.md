# AgentWorkbench 文档中心

本目录是 AgentWorkbench 的文档总入口。**首次阅读建议按「使用者 → 维护者 → 架构细节」顺序**；历史审计与阶段验收材料保留在 `docs/audit/`、`docs/harness/`、`docs/migration*/` 等目录，用于追溯当时证据，不作为当前操作手册。

## 1. 说明文档（推荐先读）

| 文档 | 适合谁 | 内容 |
|---|---|---|
| [docs/guide/PRODUCT.md](guide/PRODUCT.md) | 所有人 | 产品定位、核心概念、能力地图与边界 |
| [docs/guide/USER-GUIDE.md](guide/USER-GUIDE.md) | 使用者 / 运营 | 启动、会话、群组、任务规划、审批、角色、权限、记忆 |
| [docs/guide/PLANNING-APPROVAL.md](guide/PLANNING-APPROVAL.md) | 使用者 / 开发者 | 基线、stage、事件流、`approval_policy`、只读审批者、人工 veto |
| [docs/guide/DEVELOPER-GUIDE.md](guide/DEVELOPER-GUIDE.md) | 开发者 | 目录分层、模块职责、事件与数据库、测试、门禁、提交规范 |
| [docs/guide/OPERATIONS.md](guide/OPERATIONS.md) | 维护者 / 运维 | 启动方式、数据目录、备份恢复、迁移、健康检查、安全注意事项 |

## 2. 现有权威设计与规范

- [../README.md](../README.md)：项目首页与快速开始
- [../AGENTS.md](../AGENTS.md)：开发纪律、不可违反的边界与接手说明
- [ARCHITECTURE-V2.md](ARCHITECTURE-V2.md)：事件驱动多会话 Runtime 架构
- [ADR-SESSION-CENTRIC.md](ADR-SESSION-CENTRIC.md)：Session-Centric、订阅、协作图
- [DATA-MODEL-SESSION-CENTRIC.md](DATA-MODEL-SESSION-CENTRIC.md)：数据模型与迁移
- [RELIABILITY-P0.md](RELIABILITY-P0.md) / [RELIABILITY-P1.md](RELIABILITY-P1.md)：恢复、幂等、预算
- [MEMORY-AUDIT.md](MEMORY-AUDIT.md)：记忆与跨模型上下文
- [contract/README.md](contract/README.md)：REST / WS / 状态机契约
- [design/groups/DESIGN.md](design/groups/DESIGN.md)：群组会话设计
- [canvas/architecture.md](canvas/architecture.md)：CodeGraph Canvas
- [audit/V0.1.0-FOLLOWUPS-2026-12-21.md](audit/V0.1.0-FOLLOWUPS-2026-12-21.md)：V0.1.0 收口记录（含 Migration 36 审批策略）

## 3. 文档维护约定

1. **操作手册与设计文档分离**：操作步骤放 `docs/guide/`，历史决策与验收证据放 `docs/audit/`。
2. **接口/字段/事件变更必须同步文档**：新增迁移、API、事件 kind、审批策略或权限规则时，同时更新对应 guide 与 `AGENTS.md`。
3. **只写已验证事实**：命令、端口、路径、测试数量以当前 `main` 的代码和真实运行结果为准；未实现能力标为「规划/边界」，不写成现状。
4. **示例脱敏**：文档中不写真实 API Key、Bearer token 或生产数据库内容；使用占位符。