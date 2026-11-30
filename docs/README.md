# 文档中心（Documentation Hub）

欢迎来到仁谷本体平台文档中心。`docs/` 目录下同时沉淀了**系统化开发指南**、**产品操作手册**、**外部集成规范**以及按日期归档的**专题设计/验收记录**。请按你的角色选择入口。

## 按角色快速导航

### 1. 新接入项目工程师（从零理解代码与架构）
1. 先看项目概览与启动方式：[仓库首页 README](../README.md)
2. 梳理前后端目录与接口挂载：[01 · 系统架构与前后端模块导航](guide/01-architecture-and-modules.md)
3. 搭建本地环境与 Worker 进程：[02 · 本地开发、Worker 拓扑与部署指南](guide/02-local-dev-and-deployment.md)
4. 掌握数据模型、发布机制与迁移：[03 · 本体建模、数据源接入、版本发布与迁移指南](guide/03-data-and-ontology-model.md)
5. 掌握权限、动作 Saga、推演沙盘与 AI 工作台：[04 · 权限治理、动作编排、推演沙盘与 AI/MCP 开发指南](guide/04-execution-ai-and-integration.md)
6. 参与前端页面或样式开发：[05 · 前端开发与双主题视觉规范](guide/05-frontend-ui-conventions.md)
7. 查阅全库表结构、RLS 与初始化顺序：[06 · 数据库表全景、RLS 隔离与 Seed 体系](guide/06-database-schema-and-seeds.md)
8. 查阅公共请求头、状态机与错误码：[07 · 接口总览、状态机字典与错误码手册](guide/07-api-and-error-reference.md)
9. 了解测试体系、本地联调接收器与验收脚本：[08 · 测试体系、本地联调接收器与验收脚本指南](guide/08-testing-and-debugging-tools.md)
10. 按标准步骤扩展新表、接口、MCP 或页面：[09 · 常见需求开发配方（Developer Cookbook）](guide/09-development-cookbook.md)
11. 动手写后端代码前必读：[后端开发约定（CONVENTIONS.md）](../backend/docs/backend/CONVENTIONS.md)

### 2. 外部系统集成与 AI Agent 开发者
- **机器 API / MCP / 事件接入总合同**：[AI 集成指南（AI-INTEGRATION.md）](AI-INTEGRATION.md)
- **请求规范、核心状态机与高频错误码速查**：[07 · 接口总览、状态机字典与错误码手册](guide/07-api-and-error-reference.md)
- **本地 Webhook / 函数 / Office 接收器联调**：[08 · 测试体系、本地联调接收器与验收脚本指南](guide/08-testing-and-debugging-tools.md)
- **MCP 客户端配置与冒烟测试脚本**：[mcp-client.example.json](ai/mcp-client.example.json) · [mcp_smoke.py](ai/mcp_smoke.py)
- **AI 代理工程红线与测试授权规范**：[AGENTS.md](../AGENTS.md)

### 3. 业务建模人员与实施人员
- **从零建模到智能问数、规则执行与发布的完整手把手教程**：[本体平台完整操作手册](ontology-platform-end-to-end-guide.md)
- **通用用户指南**：[user-guide.md](user-guide.md)
- **CDC 实时同步部署与验证专题**：[CDC 部署 AI 指南](26-10-31-cdc-deployment-ai-guide.md) · [保留现有数据重新同步操作说明](保留现有数据重新同步操作说明.md)

### 4. 平台负责人与架构演进评审
- **对标 Palantir 的能力补全规划与阶段状态**：[本体平台能力补全与开发计划](palantir-gap-development-plan.md)
- **工程化差距评估（P0/P1 差距与试点验收口径）**：[仁谷与 Palantir 的工程化差距](26-11-18-palantir-engineering-gap-assessment.md)

---

## 专题设计及近期演进记录索引

`docs/` 根目录下按日期 `YY-MM-DD-*.md` 归档了各迭代批次的详细设计说明与实测报告，重点专题如下：

| 领域 | 代表文档 |
| --- | --- |
| **通用本体与所有者权限** | [通用本体边界改造记录](26-11-17-generic-ontology-boundary.md) · [所有者默认权限记录](26-11-17-owner-default-access.md) |
| **数据源、CDC 与多源** | [数据源能力清理记录](26-11-15-database-support-visibility.md) · [ES 接入说明](26-11-06-elasticsearch-data-source.md) · [达梦捕获升级](26-11-07-dm-row-image-capture.md) · [多表对象组合](26-11-05-object-composition.md) |
| **共享接口与复杂指标** | [共享属性与对象接口](26-11-07-shared-properties-interfaces.md) · [复杂指标说明](26-11-07-complex-metrics.md) |
| **条件、推演与沙盘** | [统一语义实施记录](26-11-15-semantic-runtime-implementation.md) · [持续事实维护记录](26-11-16-persistent-condition-facts.md) · [复杂方案推演记录](26-11-16-complex-plan-simulation.md) |
| **智能助手、构建与 Workshop** | [智能助手与构建助手改进](26-11-17-ontology-assistants.md) · [后台构建作业](26-11-16-background-build-jobs.md) · [构建对话持久化](26-11-16-build-conversation-persistence.md) · [操作页交付与验收](26-11-20-workshop-pages.md) |
| **规模、运维与前端重构** | [大本体规模适配记录](26-11-16-large-ontology-adaptation.md) · [运行监控与 worker 隔离](26-11-07-operations-isolation.md) · [平台界面重构验收](26-11-15-platform-interface-rebuild.md) |
