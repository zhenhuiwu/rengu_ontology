# 仁谷本体平台（Rengu Ontology Platform）

仁谷本体平台是一套面向企业数据建模、语义治理、业务动作编排与 AI 协同办理的**通用本体运行平台**（FastAPI + PostgreSQL 17 + DuckDB + Vue 3）。平台将外部数据库、业务 API 与事件流统一抽象为受控的**对象、关系、共享接口、指标、函数、业务条件、动作与自动化流程**，使业务人员、外部系统与 AI 智能体在同一权限边界和幂等契约下完成**查证 → 推演 → 审批/执行 → 独立核验**闭环。

## 核心架构概览

平台在功能权限与交互组织上分为**使用（Use）**、**构建（Build）**、**管理（Admin）**三大工作区，所有接口通过 `X-Ontology-Id` 实现工作空间隔离：

```mermaid
flowchart LR
  subgraph Build["构建区 Build（定义与数据接入）"]
    DS["数据接入（PG / MySQL / 达梦 / ES / 托管表 ont_m_*）"] --> Model["静态语义（对象 / 共享接口 / 关系 / 集合 / 指标 / 知识）"]
    Model --> Logic["执行与规则（函数 / 动作 / 事件 / 业务条件 / Saga 流程）"]
    Logic --> Release["变更单 CR 与正式发布 / 分支门槛"]
  end

  subgraph Use["使用区 Use（查询、推演与办理）"]
    QA["智能助手与有界目标工作台"] --> WS["操作页 Workshop / 实例图谱 / Scenario 沙盘"]
    WS --> Ops["告警处理 / 动作中心与对账 / 流程运行"]
  end

  subgraph Admin["管理区 Admin（治理、开放与运维）"]
    Gov["用户 / 角色与 RLS 行级过滤 / 数据治理"]
    Open["API Key / MCP / Python OSDK / OpenAPI 3.1"]
    Mon["模型配置 / 运行与监控 / 审计日志"]
  end

  Release -->|能力目录与只追加快照| Use
  Ops -->|ActionRun 与双时态写回| Model
  Admin -->|身份、RLS、脱敏与用途策略| Build
  Admin -->|身份、RLS、脱敏与用途策略| Use
```

## 技术栈

| 层级 | 核心技术 |
| --- | --- |
| **后端服务** | Python 3.12 (`uv`)、FastAPI、Pydantic v2、SQLAlchemy 2 (`asyncpg`)、Alembic（123 步线性迁移）、PostgreSQL 17 + `pgvector` + `pg_trgm`、DuckDB（请求级跨源联邦计算）、Procrastinate 3.10（`psycopg` 队列）、`sqlglot`、`unified-planning` |
| **数据源与驱动** | PostgreSQL 同库受控表 / 托管表、MySQL（镜像 + binlog CDC，`asyncmy` / `mysql-replication`）、达梦 DM8（镜像 + 触发器 CDC v2，`dmPython` / `dmsqlalchemy`）、Elasticsearch（单索引 PIT 原生查询） |
| **前端工作台** | Vue 3.5（`<script setup>` + TypeScript 5.9）、Vite 5.4、Pinia 4、Vue Router 4、Ant Design Vue 4.2.6、`@antv/x6`、ECharts 5.6 / `vue-echarts` |

## 5 分钟本地快速启动

### 1. 启动 PostgreSQL 并初始化后端

```bash
cd backend
cp .env.example .env                # 按需配置模型密钥（如 DASHSCOPE_API_KEY 或 Ollama）与只读库连接
uv sync
make up                             # 启动 PostgreSQL 17 + pgvector 容器（宿主机默认端口 5440）
make migrate                        # 执行 alembic upgrade head（至最新迁移链尾）
python scripts/init_admin_password.py   # 初始化默认管理员 admin（密码写入 .local/admin-login.txt）
```

### 2. 启动 API、后台 Worker 与前端

```bash
# 终端 1：启动后端 API（http://127.0.0.1:8000，接口文档 /docs）
cd backend
make dev

# 终端 2：启动独立目标与后台消费者（若未仅靠 API 内嵌循环运行）
cd backend
make task-worker

# 终端 3：启动前端开发服务（http://127.0.0.1:5280，代理 /api 到 8000）
cd frontend
npm install
npm run dev
```

> [!TIP]
> 在离线或单机演示场景中，也可通过 `scripts/windows/start_windows.py`（或 `exports/` 下的便携部署包 `RenguOntology.exe`）在同一端口同源托管前端构建产物与后端 API。详细环境配置与各类专用 Worker 启动方式见 [本地开发、Worker 与部署指南](docs/guide/02-local-dev-and-deployment.md)。

## 文档导航中心

为了便于不同角色快速阅读，仓库文档按用途分为**开发者手册**与**专题/参考文档**：

| 阅读目标 | 推荐入口 |
| --- | --- |
| **文档总目录（按角色导航）** | [docs/README.md](docs/README.md) |
| **系统架构与前后端代码地图** | [docs/guide/01-architecture-and-modules.md](docs/guide/01-architecture-and-modules.md) |
| **本地开发、Worker 拓扑与 Windows 部署** | [docs/guide/02-local-dev-and-deployment.md](docs/guide/02-local-dev-and-deployment.md) |
| **本体建模、数据源接入、发布与迁移规范** | [docs/guide/03-data-and-ontology-model.md](docs/guide/03-data-and-ontology-model.md) |
| **权限治理、动作 Saga、推演沙盘与 AI/MCP 集成** | [docs/guide/04-execution-ai-and-integration.md](docs/guide/04-execution-ai-and-integration.md) |
| **前端双主题规范、三层布局与检查清单** | [docs/guide/05-frontend-ui-conventions.md](docs/guide/05-frontend-ui-conventions.md) |
| **数据库 182 表全景、RLS 隔离与 Seed 体系** | [docs/guide/06-database-schema-and-seeds.md](docs/guide/06-database-schema-and-seeds.md) |
| **API 端点速查、状态机字典与错误码手册** | [docs/guide/07-api-and-error-reference.md](docs/guide/07-api-and-error-reference.md) |
| **测试基建、本地联调接收器与验收脚本指南** | [docs/guide/08-testing-and-debugging-tools.md](docs/guide/08-testing-and-debugging-tools.md) |
| **常见需求开发配方（Developer Cookbook）** | [docs/guide/09-development-cookbook.md](docs/guide/09-development-cookbook.md) |
| **机器集成与全能力 API 合同** | [docs/AI-INTEGRATION.md](docs/AI-INTEGRATION.md) |
| **端到端业务建模与操作手册** | [docs/ontology-platform-end-to-end-guide.md](docs/ontology-platform-end-to-end-guide.md) |
| **后端编码约定（Mixin / 时钟 / 错误 / Seed）** | [backend/docs/backend/CONVENTIONS.md](backend/docs/backend/CONVENTIONS.md) |
| **AI 代理开发总规与工程边界** | [AGENTS.md](AGENTS.md) |

## 仓库目录结构

```text
rengu_ontology/
├── AGENTS.md                 # AI 代理必读规则：通用本体边界、禁止过度防御、视觉与测试授权约束
├── README.md                 # 本文件：项目总览与快速入口
├── backend/                  # FastAPI 后端（app/core、db 182 表、common、contracts、modules、jobs、seeds）
│   ├── migrations/           # Alembic 线性迁移链（共 123 个版本）
│   ├── scripts/              # 管理员初始化、导出脱敏、定向检查与本地测试接收器（100 个 Python 脚本 / 110 个文件）
│   └── tests/                # Pytest 回归与契约测试集（364 个 test_*.py，使用独立测试库 rengu_test）
├── frontend/                 # Vue 3 + TypeScript + Ant Design Vue 前端工作台
│   ├── src/                  # nav.ts、router/、stores/、api/、layouts/、components/、pages/、agent/
│   └── scripts/              # 自动化布局/样式/权限/行为验证脚本（155 个 .mjs / 159 个文件）
├── docs/                     # 文档中心：开发指南（docs/guide/）、集成指南、操作手册与演进验收记录
├── scripts/                  # 跨模块脚本：Windows 一体化启动器、数据库恢复与协作辅助工具
├── database/exports/         # 脱敏数据库结构与演示快照归档
└── exports/                  # Windows x64 便携部署包产出
```

## 质量校验与测试约定

> [!IMPORTANT]
> 本项目严格区分代码交付与执行验证：自动化测试、静态构建和页面试操作均需在获得**用户明确测试授权**后运行；功能测试须通过前端真实界面完成闭环验收。

- **后端校验**：`cd backend && make check`（依次执行 `ruff check .`、`ruff format --check .`、`alembic check`、`pytest -q`）。
- **前端校验**：`cd frontend && npm run build`（执行 `vue-tsc --noEmit && vite build`）及对应模块的 `node scripts/check-*.mjs`。
