# 02 · 本地开发、Worker 拓扑与部署指南

[返回文档中心](../README.md) · [上一篇：系统架构与模块导航](01-architecture-and-modules.md) · [下一篇：本体建模、数据源与迁移](03-data-and-ontology-model.md)

## 本地开发环境搭建

### 1. 前置依赖
- **Python**：`>=3.12,<3.13`（使用 `uv` 管理虚拟环境与锁文件 `backend/uv.lock`）
- **Node.js**：用于构建和运行前端（`frontend/package.json`）
- **PostgreSQL 17 + `pgvector` + `pg_trgm`**：本地可使用 `backend/docker-compose.yml` 一键拉起（默认宿主机端口 `5440`，可通过 `RENGU_PG_PORT` 修改）

### 2. 数据库初始化与管理员账号

```bash
cd backend
cp .env.example .env
uv sync
make up                                  # 启动 pgvector/pgvector:pg17（端口 5440）
make migrate                             # 执行 alembic upgrade head
python scripts/init_admin_password.py    # 首次初始化 admin 密码（默认 admin123，写入 .local/admin-login.txt）
```

> [!CAUTION]
> 演示种子命令 `make seed` 仅用于空白开发/演示库（空间 1），**严禁在生产库或已有业务数据的环境中运行**；生产环境首次安装请使用 `python -m app.cli system-init --database <数据库名>` 先只读检查，确认后再加 `--apply`。

### 3. 核心环境变量速查（`backend/.env`）

| 变量名 | 作用 | 默认值 / 注意事项 |
| --- | --- | --- |
| `RENGU_ENV` | 运行环境（`dev` / `test` / `prod`） | `dev`（`test` 模式会启用固定时间与测试夹具约束） |
| `RENGU_DATABASE_URL` | 主数据库异步连接串 | `postgresql+asyncpg://rengu:rengu@127.0.0.1:5440/rengu` |
| `RENGU_QA_READONLY_DATABASE_URL` | 问数 NL2SQL 专用只读连接串 | 必须配置为只授权业务表的受限只读账号，不配置时问数 SQL 网关会直接拒绝执行 |
| `DASHSCOPE_API_KEY` | OpenAI 兼容模式默认大模型密钥 | 用于问数与自动建模；本地使用 Ollama 时改配 `*_LLM_PROVIDER=ollama` |
| `QA_LLM_*` / `AUTO_ONTOLOGY_LLM_*` | 问答与构建助手独立模型/地址/超时配置 | 可通过前端「管理 → 模型与系统配置」持久化覆盖 |
| `RENGU_EMBEDDED_WORKERS_ENABLED` | 是否随 API 进程启动内嵌消费循环 | 默认 `true`；生产建议拆为独立 Worker 并控制各进程连接池预算 |
| `RENGU_PACKAGED_QA_EVAL_ENABLED` | Windows 启动器托管问答评测消费者 | 默认沿用 `RENGU_EMBEDDED_WORKERS_ENABLED`。另行部署专用评测 worker 时设为 `false`。应用停止时会关闭它托管的消费者 |
| `RENGU_GOAL_WORKER_CONCURRENCY` | 目标消费者步骤并发数 | 默认 `4`（允许 1–20，实际受主连接池预算约束） |
| `RENGU_GOAL_READ_LIMIT` | 通用目标每 60 秒滑动窗口读取额度 | 默认 `512` |
| `RENGU_DS_REAL_CONNECT` / `RENGU_DS_ALLOWED_HOSTS` | 是否允许真实外部数据源连接及主机白名单 | 启用真实连接时配置；同库回环演示使用 `RENGU_DS_LOCAL_CONNECT=1` |
| `RENGU_INTEGRATION_REAL_CONNECT` / `RENGU_INTEGRATION_ADAPTERS` | 是否启用真实外部 HTTP 写回及适配器凭据 | 适配器键采用 `{ontologyId}/{systemCode}` |
| `RENGU_LEGACY_UNSCOPED_ONTOLOGY_IDS` | 保留无工作空间前缀历史键的本体 ID 集合 | 仅存量旧空间兼容用；新建空间统一使用带工作空间编码 |
| `RENGU_AGENT_PUBLIC_ONTOLOGY_IDS` | 匿名公共问答助手允许访问的本体 ID 列表 | 默认 `[]`（关闭） |
| `RENGU_AUTH_ALLOWED_ORIGINS` | 跨机/代理访问时允许的浏览器 Origin 列表 | 生产保持 `RENGU_AUTH_ALLOW_ANY_ORIGIN=false` |

---

## 后台消费进程（Worker）拓扑

### 1. API 进程生命周期内嵌协程（`app/main.py`）
API 启动时默认拉起：`mirror_scheduler`（达梦定时全量同步）、`external_cdc`（DM/MySQL CDC）、`authoring`（构建后台作业）、`assistant_queue`（助手队列）、`functions`（若 `RENGU_FUNCTION_JOBS_ENABLED=true`，限 2 并发）以及 `unified_runtime`（若 `RENGU_EMBEDDED_WORKERS_ENABLED=true`）。

### 2. 独立 Worker CLI 入口

多进程生产部署或需要隔离某类任务负载时，可在 `backend/` 目录运行以下专用入口：

```bash
# 1. 统一后台消费者（动作派发、沙盘批次、Saga 流程、QA 任务、事件、Outbox 与周期对账/规则）
uv run python -m app.jobs.unified_worker [--once] [--ontology <ID>]

# 2. 目标与质量/办公任务专属消费者
uv run python -m app.modules.qa.task_worker [--queue all|quality|office] [--ontology <ID>] [--read-only]

# 3. 事件投递独立 Worker（首次需 --install-schema；限定起点的安全启动方式如下）
uv run python -m app.modules.event.worker --ontology <ID> --event-type <编码> --subscriber <订阅名> --after-event <事件编码>

# 4. 规则与 QA 页面定时任务隔离 Worker（各自单并发）
uv run python -m app.modules.dynamic.worker
uv run python -m app.modules.qa.page_worker

# 5. 外部动作派发与 15 分钟周期对账 Worker
uv run python -m app.modules.integration.worker [--ontology <ID> --rule <编码> --system <编码> --after-run <ACT编号>]

# 6. 异步函数（需在 API 设 RENGU_FUNCTION_JOBS_ENABLED=false）、构建作业与 QA 评测独立 Worker
uv run python -m app.modules.functions.worker [--ontology <ID>]
uv run python -m app.modules.auto_ontology.worker [--ontology <ID>]
uv run python -m app.modules.qa.eval.worker [--ontology-id <ID> --run-code <评测号> --queue-job-id <队列号>]
```

### 3. 运维队列准备、心跳监控与孤儿恢复
- **队列运维准备**：首次建表或升级 `ops_0062_observability` 后，执行 `uv run python -m app.jobs.operations_setup --install-schema` 与 `--prepare`。
- **进程可观测**：Worker 每 **20 秒**上报心跳至运维注册表，超过 **65 秒**未上报判为离线（可在「管理 → 运行与监控」查看 7 天分钟级健康样本）。
- **孤儿周期外壳自动清理**：Procrastinate 3.10 Worker 启动时及每 30 秒检查自身所属队列：仅当原生心跳超 **120 秒**失联、处于 `doing`、参数仅含周期 `timestamp` 且未持有归属 advisory 锁时，才标记为 `failed`，不误伤活任务，也不重放中断的写操作。
- **工作空间后台暂停**：在工作空间管理页暂停后台（`workersPaused=true`）后，查询与编辑照常可用，新流程/镜像/CDC 返回 `AUTOMATION_PAUSED` / `WORKSPACE_PAUSED`。

---

## Windows 便携部署与同源托管

仓库提供 `scripts/windows/start_windows.py` 与 `RenguOntology.cs`（导出产物位于 `exports/rengu-ontology-deploy-windows-x64-*`）：
- 将构建好的前端 `frontend/dist` 与 FastAPI 后端整合在同源端口监听（默认 `127.0.0.1:8080`，由 `RENGU_BIND_ADDRESS` 与 `RENGU_WEB_PORT` 控制）；
- 启动时强校验：`public.alembic_version` 必须与程序最新迁移链尾一致，且 `RENGU_QA_READONLY_DATABASE_URL` 连通可用；
- 数据库备份恢复配套脚本位于 `scripts/windows/database/`（`prepare-roles.sql`、`Restore-Database.ps1`、`rebind-local.sql`）。

---

## 常用校验命令（须在用户授权后执行）

| 目标 | 目录 | 命令 |
| --- | --- | --- |
| 后端代码规范 + 迁移一致性 + 全量测试 | `backend/` | `make check`（包含 `ruff check .`、`ruff format --check .`、`alembic check`、`pytest -q`） |
| 单独检查迁移链与模型一致性 | `backend/` | `uv run alembic check` 与 `uv run alembic heads` |
| 前端 TypeScript 检查与生产构建 | `frontend/` | `npm run build`（等价于 `vue-tsc --noEmit && vite build`） |
| MCP 协议端到端冒烟验证 | 仓库根目录 | `RENGU_API_KEY=... RENGU_ONTOLOGY_ID=<ID> python docs/ai/mcp_smoke.py` |

---

## 常见报错与开发排查速查

| 现象 / 错误码 | 常见原因 | 排查与处理方式 |
| --- | --- | --- |
| `ONTOLOGY_CONTEXT_REQUIRED` | 业务请求缺少 `X-Ontology-Id` 请求头 | 确保请求带正整数工作空间编号（前端路由需含 `?ontology=<id>`） |
| `401 UNAUTHORIZED` | 未登录 Cookie 失效或 Bearer Key 无效 | 重新登录；跨机 Vite/代理访问需检查 `RENGU_AUTH_ALLOWED_ORIGINS` 与 `credentials: 'include'` |
| `403 READONLY` | 处于 `?ver=` 历史回放或 `?previewAs=` 预览态执行写操作 | 切回当前版本并退出预览；检查只读查询接口是否误挂了写守卫 |
| `409 VERSION_CONFLICT` | 乐观锁 `lockVersion` / `baseDigest` 已过期 | 重新获取最新资源版本号后重试，保留用户输入草稿 |
| `422 DATA_NOT_CONFIGURED` | 对象已定义但未配置受控绑定或镜像未同步就绪 | 在「数据连接 → 库表」配置只读绑定、执行首轮同步或初始化托管表 `ont_m_*` |
| `403 SQL_REJECTED` | 问数 SQL 含非法语法、未登记表或未配置只读库 | 检查 `RENGU_QA_READONLY_DATABASE_URL` 是否已配置，以及对象是否已完成受控绑定 |
| `503 QA_TASK_SCHEMA_NOT_READY` | 任务/队列数据库表未应用最新迁移 | 先核对并执行 `uv run alembic upgrade head`，接口不会自动建表 |
| `AUTOMATION_PAUSED` / `WORKSPACE_PAUSED` | 当前本体已暂停后台消费者 | 由工作空间所有者在工作空间管理页恢复启用（`:resume-workers`） |
| 动作进入 `结果未知` | 外部 HTTP 写回超时或缺失确定回执 | **停止重复提交**；到「使用 → 运行 → 动作中心」按原 `runId` 对账确认外部真实结果 |
| 前端接口走 mock 或连不上后端 | `frontend/.env.local` 配置了 `VITE_API_MODE=mock` | 将 `VITE_API_MODE=real`、`VITE_API_PROXY_TARGET=http://127.0.0.1:8000` 写入 `.env.local` |
| `alembic check` 报模型与迁移不一致 | 新增 ORM 模型未导入 `app/db/models.py` 或缺迁移 | 检查 `app/db/models.py` 是否导入新模型，并从链尾生成增量迁移 |
