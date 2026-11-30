# 01 · 系统架构与前后端模块导航

[返回文档中心](../README.md) · [下一篇：本地开发与部署](02-local-dev-and-deployment.md)

## 整体请求与数据流

仁谷本体平台采用**单仓前后端分离 + 持久化异步任务队列**架构，所有业务数据与语义元数据均围绕工作空间编号（`X-Ontology-Id`）进行行级安全（RLS）和权限隔离。

```mermaid
flowchart TB
  Browser["前端工作台（Vue 3 · :5280 / :8080）"] --> ApiGw["FastAPI 网关（app/main.py · :8000）"]
  External["外部系统 / AI MCP 客户端"] -->|Bearer API Key / X-Ontology-Id| ApiGw

  subgraph Middlewares["请求守卫链"]
    MW1["RequestId / ApiKeyCalls / Telemetry 中间件"]
    MW2["ReadonlyGuardDep (?ver= / ?previewAs= 写拦截)"]
    MW3["ApiKeyGuardDep & OntologyGuardDep & RLS 上下文"]
    MW1 --> MW2 --> MW3
  end

  ApiGw --> Middlewares
  Middlewares --> Routers["业务模块路由（/api/ontology|qa|data|admin|biz|agent/v1）"]

  Routers --> PG[("主库 PostgreSQL 17\n元数据 · 镜像 · 账本 · 队列")]
  Routers --> ReadonlyPG[("受限只读连接\nNL2SQL 安全执行")]
  Routers --> Duck["请求级 DuckDB\n异构跨源联邦计算"]
  Routers --> Ext["外部数据源 & HTTP 接收端\n（DM8 / MySQL / ES / Webhook）"]

  Workers["后台消费进程（内嵌协程 / unified_worker / 专用 CLI Worker）"] <--> PG
  Workers <--> Ext
```

---

## 后端代码结构（`backend/app/`）

### 基础层与跨模块契约

| 目录 | 定位 | 关键文件与职责 |
| --- | --- | --- |
| `app/core/` | 运行底座 | `config.py`（`RENGU_*` 配置）、`clock.py`（全仓唯一时间源）、`errors.py`（统一 `AppError` 信封）、`schema.py`（`ApiModel` 自动 camelCase）、`enums.py`（`LabelEnum`）、`state.py`（状态机校验） |
| `app/db/` | 存储底座 | `session.py`（主库连接池 + `qa_readonly` 引擎）、`base.py`（`IdMixin`/`CodeMixin`/`MutableTableMixin`/`AppendOnlyTableMixin`）、`ddl.py`（`enable_append_only` 触发器）、`models.py`（全量 ORM 汇总供 Alembic 发现）、`dialects/postgres.py`（分批 upsert 与事务锁） |
| `app/common/` | 跨领域治理 | `auth.py`（身份与 `row_filter`）、`row_filter.py`（JSONB 行过滤表达式编译）、`sql_guard.py`（NL2SQL AST 校验与表注入）、`outbox.py`（事务发件箱）、`context.py`（只读预览拦截）、`source_read.py`（来源读取证据）、`relation_resolver.py`、`metricflow_engine.py` |
| `app/contracts/` | 模块解耦契约 | `versioning.py`、`actions.py`、`functions.py`、`rules.py`、`qa.py`、`preview.py`（Protocol 接口，避免业务模块互相循环导入） |
| `app/jobs/` | 任务调度底座 | `__init__.py`（`JOBS` 注册表）、`worker.py`（Procrastinate 3.10 绑定）、`unified_worker.py`（统一消费循环）、`observability.py`（心跳注册表）、`recovery.py`（孤儿周期任务回收） |
| `app/seeds/` | 演示数据框架 | `registry.py`（12 阶段顺序）、`loader.py`（按业务键幂等 upsert）、`bootstrap.py` |

### 业务模块与路由挂载（`backend/app/api.py`）

> 代码按业务模块组织在 `backend/app/modules/<module>/`，路由通过 `app/api.py` 的 `MOUNTS` 统一挂到对应 `/api/<group>/v1` 前缀下。

| 前缀分组 | 挂载的模块目录 | 主要业务能力 |
| --- | --- | --- |
| `/api/auth/v1` | `admin/login.py` | Cookie 登录、当前会话、退出、改密与持久限流 |
| `/api/agent/v1` | `agent/` | 独立公共匿名问数适配器（按 `RENGU_AGENT_PUBLIC_ONTOLOGY_IDS` 显式放行） |
| `/api/ontology/v1` | `ontology/` | 工作空间 CRUD、成员角色绑定、异步 Worker 暂停/恢复、空间永久清理 |
| `/api/ontology/v1` | `versioning/` | 整版只追加快照发布（`create_version`）、版本查询、回滚、预检与分支影响分析 |
| `/api/ontology/v1` | `static/` | 对象类型、属性、关系、指标口径、维度字典、业务知识、能力目录与血缘 |
| `/api/ontology/v1` | `interfaces/` · `delivery/` | 共享属性与对象接口、对象集合、交付包导出/安装、分支合并、Python OSDK 与 OpenAPI 3.1 |
| `/api/ontology/v1` | `semantics/` | 统一业务条件定义/核验、持续事实维护与配置、复杂方案推演合同 |
| `/api/ontology/v1` | `action/` · `dynamic/` · `automation/` · `event/` | 六类编辑规则、动作运行与告警、规则与调度、可视化 Saga 编排与审批、事件类型与投递历史 |
| `/api/ontology/v1` | `functions/` · `auto_ontology/` · `machine/` · `notifications/` | 本地/远程/异步/LLM 函数、构建助手持久对话与后台作业、机器接口、站内订阅通知 |
| `/api/qa/v1` | `qa/` | 智能助手统一分发（`/workbench/dispatch`）、MCP 端点（`/mcp`）、共用队列（`/assistant-queue`）、目标运行时与额度窗口、质量目标、Workshop 操作页与报表、评测 v2 门槛 |
| `/api/qa/v1` | `ontology_algebra/` · `static/metric_execution_api.py` | 对象集代数求值与 DuckDB 联邦引擎、双时态账本时间线、反事实推演、Scenario 虚拟沙盘、实例图谱、分页指标查询与下钻 |
| `/api/data/v1` | `data/` · `integration/` | 数据源连接与内省、外部绑定与 DM/MySQL CDC、ES 原生、托管表 `ont_m_*`、多源组合、数据质量、外部系统目录、HTTP 映射与对账 |
| `/api/biz/v1` | `biz/` · `dashboard/` | 演示业务数据（门店/商品/订单）与看板统计 |
| `/internal/v1` | `event/ingress.py` | 外部事件入站端点（`POST /internal/v1/events`） |

---

## 前端代码结构（`frontend/src/`）

### 导航与三区路由体系
- **唯一导航源**：`frontend/src/nav.ts` 集中定义 `use` / `build` / `admin` 三大工作区及所有二级页面元数据（`key`、`title`、`path`、`group`、`permissionKey`）。
- **路由守卫（`frontend/src/router/index.ts`）**：
  1. 校验登录会话及首次改密要求；
  2. 清理已退役的模拟身份参数（`as` / `previewAs`），兼容旧版书签重定向；
  3. 强制补全并校验 `ontology` 工作空间参数，切换本体时通过 `invalidateWorkspaceRequests()`、`resetDraftEdits()` 和 `app.workspaceEpoch` 清空跨空间残余状态；
  4. 按 `app.can(area)` 与预览存储约束控制区访问与 `?ver=` 历史只读横幅。

### 核心目录分工

| 目录 | 说明 |
| --- | --- |
| `src/api/` | 强类型 HTTP 客户端（`http.ts` 统一处理 `credentials: 'include'`、`X-Ontology-Id`、`X-Data-Purpose` 与上下文中断），涵盖 `qa.ts`、`qaPages.ts`、`scenarios.ts`、`automations.ts`、`conditions.ts`、`datasources.ts`、`delivery.ts` 等 |
| `src/stores/` | Pinia 状态：`app.ts`（工作空间/权限/历史版本/助手停靠开关）、`auth.ts`（真实用户会话）、`confirm.ts`（确认动作模态框）、`preview.ts`（只读预览投影） |
| `src/layouts/` & `src/components/layout/` | 全站外壳（`AppLayout.vue`、`TopBar.vue`、`SideNav.vue`）与三层原语（`CatalogPage.vue` 目录页、`DetailPage.vue` + `EntitySwitcher.vue` 双模式详情页、`SubPage.vue` 子页编辑、`FormModal.vue`） |
| `src/pages/qa/` | 智能助手工作台（`Workbench.vue`）、目标工作台（`BusinessGoals.vue`）、操作页与报表（`MyPages.vue`、`pages/Workshop*.vue`）、虚拟沙盘抽屉（`scenarios/`） |
| `src/pages/ops/` | 告警处理（`Alerts.vue`）、动作中心（`Actions.vue`、`ActionReview.vue`）、流程运行与我的待审批（`AutomationRuns.vue`） |
| `src/pages/ontology/` | 本体总览（`OntologyOverview.vue`）、数据血缘（`Lineage.vue`）、对象/接口/集合/关系/动作/指标/维度/知识/事件/规则/业务条件/发布/依赖包/问数调优页面，及 `parts/AutomationCanvas.vue`、`parts/InstanceGraphWorkspace.vue` |
| `src/pages/data/` & `src/pages/functions/` | 数据连接与同步诊断面板、外部系统目录、数据质量、本地 Python / AI 语义函数编辑器及异步任务监控 |
| `src/pages/admin/` | 用户、角色与行权限、数据治理、模型与系统配置、API Key 开发者集成、运行监控、审计日志 |
| `src/agent/` | 独立的匿名公开问数挂件入口（配合 `frontend/agent.html` 构建） |
