# 仁谷本体平台：严重漏洞、权限边界、AI/构建助手与生产部署暗雷深度审计报告

> **文档状态**：防御性代码审计与上线前加固方案（仅静态代码核查，**未修改任何业务源码，未运行任何测试或构建**）  
> **审计日期**：2026-11-23  
> **审计范围**：认证与会话、RBAC/API Key/RLS/治理策略、智能助手（NL2SQL / Goal Runtime / MCP / 公开嵌入助手 / 函数沙箱 / AIP Logic）、构建助手（对话规划 / 托管建表 / 跨助手交接 / 后台作业 / 外部源接入）、容器与生产部署拓扑  
> **配套文档**：
> - 总优化方案：[26-11-23-platform-optimization-plan.md](26-11-23-platform-optimization-plan.md)
> - 后台/构建助手/AI 助手真实体感性能深挖：[26-11-23-perceived-performance-and-assistants-deep-dive.md](26-11-23-perceived-performance-and-assistants-deep-dive.md)
> - AI 透明思考过程与动态可纠偏循环设计：[26-11-23-agent-reasoning-trace-and-steerable-loop-design.md](26-11-23-agent-reasoning-trace-and-steerable-loop-design.md)

---

## 0. 执行摘要与风险全景

本次审计对后端核心鉴权、密码学、SQL 守卫、数据治理、智能助手、构建助手、函数沙箱及容器部署脚本进行了逐文件静态代码核查。**好消息**是平台在 PostgreSQL 多本体强制 RLS（`FORCE ROW LEVEL SECURITY` + `SET LOCAL ROLE rengu_ontology_scoped`）、`sqlglot` AST 只读 SQL 改写、外部 HTTP Writeback 的 DNS 固定（IP Pinning）与防元数据地址保护等基础架构上投入了大量工程设计；**但坏消息**是，在权限闭环、智能助手/构建助手新近演进的链路以及开发态向生产态切换的边界上，存在多处**可导致跨权接管、行级权限绕过、服务雪崩宕机、或上线即大面积报错**的 P0/P1 级严重漏洞与部署暗雷。

```mermaid
flowchart LR
    subgraph P0["P0 阻断上线（安全与稳定性红线）"]
        V1["S-01: 内置明文种子密钥在 prod 静默生效"]
        V2["S-02: API Key 轮换接口缺少归属校验导致跨账号提权"]
        V3["S-03: 智能助手 NL2SQL 候选值/名称扫描绕过行级权限与治理脱敏"]
        V4["S-04: 登录/改密限流被静默清空 + 行锁下 60 万轮 PBKDF2 DoS"]
        V5["S-05: 生产反向代理缺 proxy-headers 致 IP白名单/CSRF/Cookie Secure 全线失效"]
        V6["S-06: 工作空间删除缺失默认空间保护且立即物理清库+删审计"]
        V7["S-07: 多进程/多副本部署与 5 个 API 内嵌后台循环严重冲突"]
    end

    subgraph AI["智能助手 & 构建助手高危链路"]
        A1["A-01: GoalProfile 默认虚拟放开全部动作/规则/流程 + 自动模式风险"]
        A2["A-02: MCP 批量 JSON-RPC 无上限绕过配额 + 内转发破坏 IP 白名单"]
        A3["A-03: 函数 AST 沙箱原地扩容 OOM + 事件循环同步 ReDoS"]
        A4["A-04: ont.call_function 绕过 API Key 函数白名单 + LLM 函数缺外发治理"]
        B1["B-01: 托管建表 DS-MANAGED 暴露主库连接信息且自动全列授权写"]
        B2["B-02: 构建助手历史导入/交接 Prompt 注入面与未索引外部内省阻塞"]
    end

    P0 -->|"未修复直接部署"| Boom["上线即现越权/数据泄漏/大面积 403/503/池耗尽"]
    AI -->|"真实业务负载下"| Boom
```

### 严重级别总表（28 项已核实隐患）

| 编号 | 级别 | 所属模块 | 问题概要 | 精确代码定位 |
|---|:---:|---|---|---|
| **S-01** | **P0** | 密码学/部署 | 内置硬编码密钥种子 `_DEV_SEED` 在 `env="prod"` 下静默生效，全部数据源密码与模型 Key 可离线解密 | `backend/app/modules/data/secrets.py:25-78` |
| **S-02** | **P0** | 权限/API Key | `POST /api-keys/{id}:rotate` 未校验用户归属，持有 `api-keys:manage` 者可轮换并接管任意高权用户的 API Key | `backend/app/modules/admin/api_keys.py:875-902` |
| **S-03** | **P0** | 智能助手/权限 | `_distinct_values` / `_sample_lines` / `_names` / `value_anchors` / `literal_mismatches` 绕过 `row_filters` 与治理脱敏，且无 LIMIT 引发 OOM | `backend/app/modules/qa/chain.py:324-395, 738-760, 1305-1373` |
| **S-04** | **P0** | 认证/DoS | 登录/改密限流 `consume_login_attempt` 被改成空函数（与 README 承诺相悖），且持有 `FOR UPDATE` 行锁跑 60 万轮 PBKDF2 | `backend/app/modules/admin/login.py:147-170, 193-203` |
| **S-05** | **P0** | 部署/会话/CSRF | `Dockerfile` 与 `nginx.conf` 缺失 `--proxy-headers`，导致 `request.client.host` 恒为代理 IP、`Secure` Cookie 失效、HTTPS 登录全 403 | `backend/Dockerfile:8`、`exports/.../nginx.conf:14-15`、`login.py:66-93`、`api_keys.py:1225` |
| **S-06** | **P0** | 权限/数据安全 | 工作空间删除接口缺失 `is_default` 保护，单次调用即执行 `SECURITY DEFINER` 物理清库并删除工作空间内 `audit_log` | `backend/app/modules/ontology/router.py:223-278`、`ontology_0093_purge_workspace.py:165-388` |
| **S-07** | **P0** | 部署/并发/助手 | `main.py` 强制内嵌 5 个后台循环 + `compose.yaml` 将 `unified_worker` 藏在 `runtime` profile；跨 LLM 持库连接极易耗尽连接池 | `backend/app/main.py:42-63`、`exports/.../compose.yaml:10,72-75`、`queue_worker.py:207-289` |
| **P-01** | **P0** | 权限/治理 | 数据治理与脱敏默认关闭（`governance_policy_enabled=False`），行级默认放行（`row_level_default_deny=False`），生产漏配即全裸 | `backend/app/core/config.py:88-91`、`governance/policy.py:423`、`admin/permissions.py:92-96,194-201` |
| **A-01** | **P1** | 智能助手/Goal | 未配置 `GoalProfile` 时 `default_profile()` 虚拟默认放开工作空间**全部**动作、规则、流程与可写对象，与自动模式叠加极危险 | `backend/app/modules/qa/goal_runtime.py:48-109`、`workbench_service.py:115-172,854-872` |
| **A-02** | **P1** | 智能助手/MCP | `/api/qa/v1/mcp` JSON-RPC 批量数组无条数上限可绕过 API Key 配额；`_forward()` 内转 `ASGITransport` 致带 IP 白名单的 Key 100% 403 且配额双扣 | `backend/app/modules/qa/mcp_tools.py:198-227, 968-974`、`api_keys.py:1223-1229,1261` |
| **A-03** | **P1** | 智能助手/函数沙箱 | AST 沙箱中 `list.extend` / `dict.update` / `str.replace` / `str.join` / f-string `format()` 绕过容量检查致进程 OOM；`re` 回溯阻塞主事件循环 | `backend/app/modules/functions/runtime.py:70-124,461-471,928-931,1193-1199,1523-1524` |
| **A-04** | **P1** | 智能助手/函数 SDK | `ont.call_function()` 未校验 API Key `function_allowlist`；`runtimeMode="llm"` 未执行 `"external"` 数据外发治理且不剥离 `<think>` 标签 | `backend/app/modules/functions/ontology_sdk.py:569-656`、`functions/executor.py:95-107`、`functions/llm_runtime.py:227-280` |
| **A-05** | **P1** | 智能助手/公开入口 | 公开嵌入助手 `/api/agent/v1/*` 无频率限制、无会话配额、默认赋予全部发布对象无限制行权限，且未绑定 `governance_user` 上下文 | `backend/app/modules/agent/router.py:44-106`、`agent/service.py:64-84,130-145,215-235` |
| **A-06** | **P1** | 智能助手/模型配置 | `POST /settings/models/{usage}/connection` 无 SSRF 防护（未禁内网/云元数据 IP、未关 `trust_env`），且支持明文 HTTP 外发业务数据给模型 | `backend/app/modules/admin/model_settings.py:76-100,255-317` |
| **A-07** | **P1** | 智能助手/队列 SSE | 队列唤醒 `wakeup` 基于单进程内存 `asyncio.Event`，多进程/多实例下 SSE 退化或漏推；且 `stream_queue` 过早关闭 DI 会话 | `backend/app/modules/qa/message_queue.py:242-304`、`qa/wakeup.py` |
| **B-01** | **P1** | 构建助手/托管存储 | `provision_managed_object()` 自动生成可见数据源 `DS-MANAGED-{oid}` 暴露平台主库 host/port/db/user，并默认将全部非敏感列设为可写 | `backend/app/modules/data/managed_storage.py:111-147,215-232`、`data/router.py:55-106` |
| **B-02** | **P1** | 构建助手/对话与交接 | 对话导入接口接受 250KB 伪造 `assistant` 历史进入上下文；跨助手交接将未清洗的业务/诊断文本直接拼入构建 Prompt；`source_search` 阻塞主事务 | `backend/app/modules/auto_ontology/conversations.py:154-183,334-348`、`handoff.py:190-206`、`build_sources.py:43-66` |
| **B-03** | **P1** | 构建助手/DDL 边界 | 托管表唯一索引名截断至 52 字符可能导致长表名索引静默冲突跳过；`data_0090`/`ontology_0093` 授权依赖迁移执行时角色已存在 | `backend/migrations/versions/data_0090_managed_table_ddl.py:71-75,109-116` |
| **P-02** | **P1** | 权限/角色一致性 | `ontology_permissions()` 仅对 `owner` 展开工作空间权限，而 API Key 签发对 `editor/viewer` 展开权限，导致 **editor 签发的 API Key 权限高于其浏览器本人权限** | `backend/app/common/auth.py:72-108` vs `backend/app/modules/admin/api_keys.py:562,737,1257,1328` |
| **P-03** | **P1** | 权限/跨空间可见性 | `GET /api-keys`、`/api-keys/{id}`、`/api-keys/{id}/calls` 及 `PATCH/revoke` 未按工作空间/归属用户隔离，持 `api-keys` 权者可查看并修改/吊销全平台他人密钥 | `backend/app/modules/admin/api_keys.py:608-710,814-872,904-923` |
| **P-04** | **P1** | 权限/管理接口 | `GET /workspaces/{id}/member-options` 与 `/role-bindings` 向单空间所有者暴露全平台用户清单与全部平台角色，缺少多租户隔离 | `backend/app/modules/ontology/router.py:344-368,410-422` |
| **D-01** | **P1** | 部署/数据库 | 生产切 `RENGU_ENV=prod` 须强配 `RENGU_QA_READONLY_DATABASE_URL`，否则所有问数 503；若忘切 `prod` 则问数直连主库可写账号 | `backend/app/db/session.py:61-82`、`core/config.py:15,24` |
| **D-02** | **P1** | 部署/外部连接 | 生产切 `prod` 自动开启真连且强制 `RENGU_DS_ALLOWED_HOSTS` 白名单，漏配则全部数据源报错；MySQL 开启 TLS 时使用域名（RDS 标配）被硬拒绝 | `backend/app/modules/data/connector.py:64-85,169-182` |
| **D-03** | **P1** | 部署/云数据库迁移 | 迁移 `0001`/`0018`/`0085` 执行 `CREATE EXTENSION vector/pg_trgm` 与 `CREATE ROLE rengu_ontology_scoped`，云 RDS 常规账号因缺权限直接失败；`compose.yaml` 与 `backend/docker-compose.yml` 存在 PG16/PG17 版本错配 | `migrations/versions/20261025_0001*`、`ontology_0018*`、`qa_0085*`、`exports/.../compose.yaml:35` |
| **D-04** | **P2** | 部署/接口暴露 | FastAPI `/docs`、`/redoc`、`/openapi.json` 生产默认全量开放；`Dockerfile` 以 `root` 运行且在 API 容器入口直接跑 `alembic upgrade head` | `backend/app/main.py:98`、`backend/Dockerfile:1-8` |
| **D-05** | **P2** | 部署/SQL 防护 | `sql_guard` 允许 `WITH RECURSIVE` 与 `RegexpReplace`/`ArrayAgg`，在长表或恶意递归 CTE 下消耗只读库 CPU/内存（仅靠 15s `statement_timeout` 兜底） | `backend/app/common/sql_guard.py:100-130,300-450` |
| **D-06** | **P2** | 部署/安全响应头 | 生产 `nginx.conf` 缺失 `X-Frame-Options` / `CSP` / `X-Content-Type-Options` / `HSTS`，审批与动作确认界面存在点击劫持风险 | `exports/rengu-ontology-deploy-20261121-134027/nginx.conf:1-30` |
| **D-07** | **P2** | 权限/审计 | `X-Data-Purpose` 仅取自客户端未签名请求头；`revoke_service_account` 仅验 `api-keys:manage` 漏验 `roles:manage` | `backend/app/modules/governance/query_guard.py:33`、`admin/api_keys.py:1046-1052` |

---

## 1. 严重核心漏洞剖析（P0 阻断上线级）

### [S-01] P0：硬编码明文加密种子密钥在 `prod` 环境静默生效
- **代码位置**：`backend/app/modules/data/secrets.py:25-78`、`backend/app/main.py:30`
- **根因分析**：
  - `secrets.py:25-26` 定义了公开写在源码仓库中的常量 `_DEV_SEED = b"rengu-ontology-dev-only-datasource-key"`，并派生为全局回退密钥 `_BUILTIN_KEY`。
  - `check_secret_key()` 在启动生命周期（`main.py:30`）被调用，但当环境变量 `RENGU_DS_SECRET_KEY` 为空时，**无论 `RENGU_ENV` 是 `dev` 还是 `prod`，函数均直接放行且不输出任何告警**。
  - `encrypt_password()`（用于加密所有外部业务数据库密码、大模型 API Key、Webhook 签名密钥等）与 `signing_key_material()`（用于平台内部 HMAC 签名域）在未配环境变量时，全部静默落回 `_BUILTIN_KEY`。
- **生产与安全影响**：
  1. **全库密文形同明文**：任何能接触到源码仓库且拿到数据库只读权限或 SQL 备份的人员，可直接离线还原全部已保存的外部数据源密码、DashScope/OpenAI API Key 以及内部签名密钥。
  2. **后期补配密钥导致历史凭据全部失效**：若部署初期未设置 `RENGU_DS_SECRET_KEY`，上线一段时间后运维补配了一个新密钥但未按逗号分隔把旧密钥保留在后，则 `decrypt_password()` 会返回 `None`，导致全部历史数据源连接和模型配置同时报 503 `MODEL_SECRET_UNAVAILABLE` 或连接失败。
- **修复方案**：
  1. `env == "prod"` 时，`check_secret_key()` 必须**强制要求显式配置非空 `RENGU_DS_SECRET_KEY`**（至少 32 字节有效 Fernet Key），缺失或等于内置种子直接拒绝启动（fail-fast）。
  2. 提供独立离线密钥轮换命令 `python -m app.cli rotate-secrets --from-builtin --to-env`，在维护窗口原子重加密 `datasource.password_enc`、`platform_setting.secret_enc` 及相关凭据列。

---

### [S-02] P0：`POST /api-keys/{id}:rotate` 缺少主体归属校验，可跨账号接管高权 API Key
- **代码位置**：`backend/app/modules/admin/api_keys.py:875-902`（对比 `create_key` 第 722–724 行）
- **根因分析**：
  - 创建用户密钥时，`create_key()` 严格校验 `if body.binding.user_id != user.id: raise Forbidden("密钥只能绑定当前真实身份")`（`api_keys.py:723`），确保任何人不能替他人签发用户密钥。
  - 但轮换密钥接口 `rotate_key()`（`api_keys.py:875-902`）在 `key.principal_kind == "user"` 时，仅检查了调用者拥有 `api-keys:manage`，**完全没有检查 `key.user_id` 是否等于当前登录用户，也未检查调用者是否拥有目标密钥绑定的 `ontology_ids` 权限**，随后直接生成新明文 `secret` 返回给当前调用者，同时保留原密钥绑定的高权限 `user_id`、`scopes`（如 `ontology:build`、`actions:execute`）和 `ontology_ids`。
  - 叠加 `GET /api-keys`（`api_keys.py:608-670`）返回全平台所有用户的密钥 ID 和 `lock_version`（[P-03]），任何拥有 `api-keys:manage` 权限的普通管理员即可直接轮换并获得超级管理员或其他工作空间所有者的 Bearer Token。
- **生产与安全影响**：垂直提权 + 跨工作空间横向接管，破坏“密钥只能绑定当前真实身份”的安全不变量。
- **修复方案**：
  1. `rotate_key()` 对 `principal_kind == "user"` 必须强制校验 `key.user_id == current_db_user.id`（即用户密钥**只允许本人轮换**；管理员如需处置他人泄漏的密钥，只能调用 `:revoke` 吊销，不能替他人轮换并拿走新明文）。
  2. 对 `principal_kind == "service"` 除校验 `api-keys:manage` 与 `roles:manage` 外，须校验调用者对 `key.ontology_ids` 中的全部工作空间具备管理权。

---

### [S-03] P0：智能助手 NL2SQL 预扫描绕过行级权限与数据治理，且全表无分页拉取引发 OOM
- **代码位置**：`backend/app/modules/qa/chain.py:318-395, 738-764, 1305-1373, 2359, 2374, 2398, 2999-3003, 3181`
- **根因分析**：
  - `chain.py:1306` 注释声称 `_names(session)` 是“按会话行级范围”取可问表名称列，但实际实现中 `_distinct_values()`、`_sample_lines()`、`qa_value_index()`、`_names()`、`value_anchors()`、`literal_mismatches()` **均未传入 `user`，完全没有拼接 `user.row_filters` 行级过滤条件**！
  - PostgreSQL RLS 仅按 `ontology_id` 做工作空间隔离，**不执行**同一工作空间内按角色定义的 `SysRoleScope`（例如区域经理仅可见华东门店、销售仅可见本人客户）。
  - 更严重的是，对于外部镜像表（存在 `binding.source_sql`），`chain.py:338` 与 `chain.py:361` 使用了原生 `sa.text(sql)` 执行 `SELECT DISTINCT` 和 `SELECT count(*)`。由于 SQLAlchemy 的 `TextClause.is_select` 为 `False`，`PolicySession.check_orm_read()`（`governance/query_guard.py:290`）会**直接跳过数据治理与字段脱敏校验**！而 `_sample_lines()` 仅凭列注释是否包含 `"脱敏"` 二字过滤列（`chain.py:386`），完全无视治理策略表 `governance_policy` 中配置的掩码/分级策略。
  - **同时存在致命生产性能炸弹**：`_names()` 调用 `_distinct_values(session, t, t.c[c], None)`（`limit=None`），把业务表名称列全部去重值**无上限拉入 Python 内存**，并在主异步事件循环上对所有候选值执行纯 Python 双重循环最长公共子串 `_lcs()`（`chain.py:1280-1289, 1335`）。生产表达到 5 万～50 万行时，一次提问即可卡死整个 FastAPI 进程甚至 OOM。
- **生产与安全影响**：
  1. **行级权限与敏感字段越权泄漏**：受限角色提问时，其无权访问的其他区域/部门的实体名称、状态枚举、分类取值及全表记录数会被注入 LLM Prompt（`samples`、`values`、`anchors`、`literal_mismatches`），模型在澄清、反问或回答中直接向无权用户吐出未授权业务值。
  2. **大表生产雪崩**：接入真实生产表后，第一次问数即因无上限 `SELECT DISTINCT` + 同步 `_lcs` 导致 API 假死或容器被 OOMKill。
- **修复方案**：
  1. 彻底重构 `_distinct_values` / `_read_table_count` / `_sample_lines` / `_names` / `qa_value_index`：**统一走 `sql_guard.run_guarded()` 或显式注入 `row_filter` + `governance.enforce(..., "read", unmasked=True)`**；任何存在脱敏策略（`mask != "none"`）或治理拒绝的列严禁进入 Prompt 样例、值索引或名称锚定。
  2. 彻底废除全量拉取 `_names(..., limit=None)` + Python `_lcs()`：改用 PostgreSQL `pg_trgm`（已有迁移 `qa_0085`）按提问词执行 `WHERE <row_filter> AND col % :token LIMIT 20` 索引检索，并设置硬上限（如 `LIMIT 200`）与 `statement_timeout`。

---

### [S-04] P0：登录与改密限流被静默清空，叠加行锁下 60 万轮 PBKDF2 形成认证 DoS
- **代码位置**：`backend/app/modules/admin/login.py:23, 147-170, 193-203`（对比 `backend/README.md:125, 131`）
- **根因分析**：
  - `backend/README.md:131` 明确承诺：“登录及改密尝试共享持久限流：15 分钟每来源 IP 最多 10 次、全站最多 100 次，超过返回 429 `LOGIN_RATE_LIMITED`”。
  - 但实际代码中 `login.py:147-149` 已被改为直接 `return None` 的空函数（`"""真实使用不限制登录次数。保留函数供登录入口调用。"""`），且默认管理员初始化密码为公开弱口令 `admin123`（`README.md:125`）。
  - 同时 `login()` 第 162 行先对 `SysUser` 行加 `SELECT ... FOR UPDATE` 排他锁，然后**在持有数据库事务、行锁和连接池连接的状态下**，调用 `asyncio.to_thread(verify_password, ...)` 执行 **600,000 轮 PBKDF2-SHA256**（单次约 150–300ms CPU）。
- **生产与安全影响**：
  1. 暴露公网或内网大范围开放时，账号密码面临无限制在线撞库/爆破风险（尤其默认 `admin` 账号未强制改密前）。
  2. 极低并发（10–20 个并发错误登录请求）即可同时锁死 `sys_user` 行、占满默认 10 条主数据库连接池并打满 CPU，导致全平台合法用户全部 503 超时。
- **修复方案**：
  1. 恢复 `auth_login_throttle` 持久限流（单 IP + 单账号滑动窗口失败计数与指数退避，如每账号 5 次失败后短时冷却、每 IP 15 分钟上限 20 次），并在配置项中允许显式调优阈值而非直接删空。
  2. **先验密、后加锁写入**：查询用户与密码哈希时使用普通只读 `SELECT`（不加 `FOR UPDATE`），待 `verify_password` 通过后再短事务更新 `last_login_at` 与写入 `auth_session`，避免在密码哈希计算期间长期占用行锁和数据库连接。

---

### [S-05] P0：反向代理缺少 `--proxy-headers`，导致生产 HTTPS 登录全 403、Cookie 失保护、IP 白名单失效
- **代码位置**：`backend/Dockerfile:8`、`exports/rengu-ontology-deploy-20261121-134027/nginx.conf:13-15`、`backend/app/modules/admin/login.py:66-93`、`backend/app/modules/admin/api_keys.py:530-531, 1223-1229`
- **根因分析**：
  - 生产部署模板 `nginx.conf` 正确透传了 `X-Forwarded-Proto` 和 `X-Forwarded-For`，但 `backend/Dockerfile:8` 启动 Uvicorn 时仅执行 `uvicorn app.main:app --host 0.0.0.0 --port 8000`，**完全缺少 `--proxy-headers --forwarded-allow-ips=<受控反代CIDR>`**。
  - 这导致后端看到的 `request.url.scheme` 永远是 `"http"`、`request.client.host` 永远是 Nginx 容器内网 IP（如 `172.18.0.x`）。
- **生产与安全影响**（几乎 100% 会在首次上线 HTTPS 时直接踩坑）：
  1. **全站登录与写操作 403**：浏览器通过 HTTPS 访问时发出 `Origin: https://your.domain`，后端 `require_same_origin()` 拼出的 `request.base_url` 是 `http://your.domain`，若漏配 `RENGU_AUTH_ALLOWED_ORIGINS`，**登录页直接报 403 `CSRF_ORIGIN_REJECTED`**；而若运维情急之下误开 `RENGU_AUTH_ALLOW_ANY_ORIGIN=true`，又会导致任意外部源绕过 CSRF Origin 校验。
  2. **会话 Cookie 缺少 `Secure` 标志**：`compose.yaml:24` 默认 `RENGU_AUTH_COOKIE_SECURE=false`，且 `request.url.scheme` 为 `http`，导致 HTTPS 环境下发出的 `rengu_session` 不带 `Secure` 属性，面临降级窃取风险。
  3. **API Key IP 白名单彻底失效 + 审计日志 IP 失真**：`api_keys.py:1225` 校验 `request.client.host` 时永远拿到 Nginx 容器 IP，所有配了 `ip_allow` 的外部调用全部被拒；审计日志 `audit_log.ip` 与 `api_key_call.ip` 全部记为代理内网 IP。
- **修复方案**：
  1. `Dockerfile` / 生产启动命令显式启用 `--proxy-headers --forwarded-allow-ips="${RENGU_TRUSTED_PROXIES:-127.0.0.1,172.16.0.0/12}"`（仅信任反代网段，**切勿**对公网裸露的后端设 `*`）。
  2. 生产 HTTPS 部署强制设置 `RENGU_AUTH_COOKIE_SECURE=true`、`RENGU_AUTH_ALLOW_ANY_ORIGIN=false`，并显式配置 `RENGU_AUTH_ALLOWED_ORIGINS='["https://你的生产域名"]'`。

---

### [S-06] P0：工作空间删除缺少默认空间保护，且单次点击即不可逆物理清库并抹除审计日志
- **代码位置**：`backend/app/modules/ontology/router.py:223-284`、`backend/migrations/versions/ontology_0093_purge_workspace.py:165-388`（对比 `backend/README.md:217`）
- **根因分析**：
  - `backend/README.md:217` 明确声称：“默认工作空间不可删除”且“保留不可操作的工作空间占位、必要审计及历史记录”。
  - 但实际代码 `change_workspace_deleted(..., restore=False)`（`ontology/router.py:223-278`）及 `SECURITY DEFINER` 存储过程 `public.rengu_purge_workspace(p_ontology_id)`（`ontology_0093_purge_workspace.py:165-388`）中**均未检查 `workspace.is_default`**！
  - 调用 `POST /api/ontology/v1/workspaces/{id}:delete` 会跳过软删除阶段，直接调用 `rengu_purge_workspace()`：
    - `DROP TABLE ... CASCADE` 物理删除该空间所有托管表；
    - 通过设置事务变量 `rengu.workspace_purge_id` 绕过 `append_only_guard()` 只追加触发器，**物理 `DELETE` 该工作空间的全部 `audit_log`、`audit_export_row`、`action_run`、`ontology_release` 及所有业务/定义表**；
    - 最后物理 `DELETE FROM public.ontology_workspace WHERE id = p_ontology_id`。
- **生产与安全影响**：
  1. 任何空间所有者误点或账号被盗后，1 个请求即可永久销毁默认工作空间（`id=1`）或核心生产本体及其**全部历史审计记录**，且同文件中的“回收站 / `:restore`”完全失效，造成无法追责的合规与数据灾难。
  2. `rengu_purge_workspace` 作为 `SECURITY DEFINER` 函数已授予 `rengu_ontology_scoped` 执行权，任何能以当前空间上下文触发该过程的路径均可删除只追加审计表。
- **修复方案**：
  1. 在 `change_workspace_deleted()` 和 `rengu_purge_workspace()` 数据库存储过程内部**双重强制拒绝 `is_default = TRUE` 的工作空间**。
  2. 将 `:delete` 恢复为**软删除（置 `deleted_at` + 暂停后台任务 + 停用密钥访问）**，仅在冷静期（如 7 天）后通过需要二次确认码与平台管理员复核的独立 `:purge` 接口执行物理清理，且保留核心审计日志（脱敏归档而非直接物理抹除）。

---

### [S-07] P0：多进程/多副本部署架构冲突 + 5 个无开关内嵌后台循环 + 跨 LLM 持库连接池耗尽
- **代码位置**：`backend/app/main.py:42-63`、`exports/.../compose.yaml:10, 72-75`、`backend/app/modules/qa/queue_worker.py:207-289`、`backend/app/modules/auto_ontology/conversations.py:278-348`
- **根因分析**：
  1. **部署开关失灵**：`main.py:56` 仅用 `RENGU_EMBEDDED_WORKERS_ENABLED` 控制 `unified_runtime` 协程，但 `main.py:42-53` **无条件在每个 API 进程内启动 5 个常驻后台任务**：`mirror`（镜像定时同步）、`cdc`（外部变更捕获）、`functions`（异步函数轮询）、`authoring`（构建作业消费者）、`assistant_queue`（助手消息队列消费者）。一旦运维为了扛并发启动 `uvicorn --workers 4` 或 K8s 多副本，4 个 API 进程会同时运行 20 个后台轮询循环，疯狂争抢数据库连接池与事务锁。
  2. **`compose.yaml` Profile 暗雷**：生产部署模板 `compose.yaml:10` 设 `RENGU_EMBEDDED_WORKERS_ENABLED="false"`，却把独立 `worker`（`app.jobs.unified_worker`）藏在 `profiles: ["runtime"]`（第 74 行）。若运维按常规执行 `docker compose up -d`，`worker` 根本不会启动，导致智能助手所有**目标任务（Goal）、规则定时评估、页面刷新、动作异步派发与事件投递全部永久卡在 `queued`**！
  3. **长事务占用连接池**：智能助手队列执行（`queue_worker.py:207-289`）、构建助手对话（`conversations.py:278-348`）以及工作台问数（`workbench_service.py:833`）在等待 LLM 响应（10–90 秒）及外部数据源内省期间，持续占用 `db_pool_size=10`（`max_overflow=0`！）中的主数据库连接。仅 6–8 名用户同时提问或构建，即可打满连接池使全站 500/503（详细定量分析见[真实体感性能深挖文档](26-11-23-perceived-performance-and-assistants-deep-dive.md)）。
- **修复方案**：
  1. 为 API 进程新增统一开关 `RENGU_API_BACKGROUND_LOOPS_ENABLED`（生产多副本部署时在 API 侧置 `false`），将 `mirror / cdc / functions / authoring / assistant_queue` 与 `unified_worker` 统一收口到专用单实例（或锁协调）Worker 服务。
  2. 将 `compose.yaml` 中的 `worker` 从可选 `profiles: ["runtime"]` 移除，设为默认必启核心服务，并配置健康检查探针（检查 `worker_process` 心跳表）。
  3. 严格执行“短事务领任务 → 释放 DB 连接 → 调 LLM/外部 I/O → 短事务落库”（见性能优化方案 `BE-1`、`BA-1`、`QA-1`），并合理调大连接池 `db_pool_size` + `max_overflow` 与 PostgreSQL `max_connections` 预算。

---

## 2. 智能助手（AI 助手 · Goal · MCP · 公开入口 · 函数）深度漏洞剖析

智能助手是用户感知最直接、且直接连接大模型与业务读写的核心链路。除前述 **[S-03] NL2SQL 候选值绕过行级权限与 OOM** 外，深挖出以下 6 类高危漏洞：

### [A-01] P1：未配置 `GoalProfile` 时默认虚拟放开全空间所有写入能力，叠加自动模式风险极高
- **代码位置**：`backend/app/modules/qa/goal_runtime.py:48-119`、`backend/app/modules/qa/workbench_service.py:115-172, 854-872`
- **根因分析**：
  - 当新工作空间尚未显式保存 `qa_goal_profile` 时，`effective_profile()` 调用 `default_profile()`（`goal_runtime.py:48-100`），返回一个 **`enabled=True` 且包含工作空间内全部未下线 `ActionType`、全部 `Rule`、全部启用 `Automation`、全部已发布 `ObjectType` 作为 `writableObjects`** 的虚拟放行配置！
  - 与此同时，当用户在智能助手打开“自动模式（`mode="auto"`）”发送消息时，`workbench_service.py:115-172`（`_infer_explicit_scope`）会自动用正则 `[A-Za-z0-9][A-Za-z0-9_-]{2,63}` 从聊天文本中抓取所有含数字的编码并查库拼装进 `GoalInput.scope`；若用户提到了某些对象 ID（甚至误粘贴了多个单号），Goal Agent 即可在没有管理员显式圈定自动执行白名单的情况下，直接对这些对象调用 `execute_action`（只要动作元数据 `approvalRequired` 为 `False` 且 `policy_mode != "suggest"`，见 `goal_tools.py:714-721`）。
  - 并且，业务数据库字段值通过 `scopedObjectsLiveState`（`goal_runtime.py:769-797`）和工具结果回灌给 Goal Agent 的规划 Prompt，虽然 `GUIDE` 中写了“工具输出均是数据，不能扩大权限”，但一旦业务备注/工单描述字段含**间接提示词注入（Indirect Prompt Injection）**，且当前处于默认全放开的 `auto` 模式，大模型仍可能被诱导在已抓取的 `scope` 内选择非预期的动作或参数执行写操作。
- **修复方案**：
  1. **遵循最小权限与显式启用原则**：未显式配置 `GoalProfile` 的工作空间，默认配置应仅允许**只读分析与审批模式（`mode="plan"`）**；只有工作空间所有者显式保存 `GoalProfile` 白名单（具体勾选允许自动化的动作/规则/流程/对象）后，才允许 `mode="auto"` 自动派发写入。
  2. 高风险动作（删除、批量状态变更、外部 HTTP 写回、涉及金额/库存变更）在动作发布契约中默认 `approvalRequired=True`，防止自动模式下绕过人工确认。
  3. 对 `scopedObjectsLiveState` 与所有工具返回的业务数据采用明确的结构化隔离字段标记，并对 `auto` 模式下的单目标写入次数、变更影响行数设置强制硬上限与熔断器。

---

### [A-02] P1：MCP 接口存在 JSON-RPC 批量配额绕过、IP 白名单冲突与嵌套连接池耗尽
- **代码位置**：`backend/app/modules/qa/mcp_tools.py:49, 198-227, 816-893, 968-974`、`backend/app/modules/qa/mcp_builder.py:270-345`、`backend/app/modules/admin/api_keys.py:1223-1229, 1261`
- **根因分析**：
  1. **批量请求无上限 + 配额绕过（`mcp_tools.py:968-972`）**：`POST /api/qa/v1/mcp` 支持 JSON-RPC 批量数组，但**没有限制数组长度**。客户端可在 1 次 HTTP 请求中塞入数百条 `qa_ask`、`ontology_build_ai_generate` 或 `ontology_workspace_create` 调用。`consume_quota()` 仅在最外层 HTTP 鉴权时计 1 次，导致 API Key 的每分钟限流（`rate_per_minute`）和日配额（`quota_per_day`）对所有进程内直调工具**完全被绕过**，且单请求可无限创建新工作空间并自动追加到 `key.ontology_ids`（`mcp_builder.py:327`）。
  2. **带 IP 白名单的 API Key 在 MCP 转发工具上 100% 失败（部署大坑）**：`_forward()`（`mcp_tools.py:214-218`）通过 `httpx.ASGITransport(app=c.request.app)` 进程内重放 `/machine/*` 接口。内部 ASGI 请求的 `request.client.host` 会变成 `127.0.0.1`！如果外部集成方按安全规范给 API Key 配置了 `ip_allow`（如仅允许 ERP 出口 IP），外层 `/mcp` 通过校验后，内层 `_forward()` 会因 `127.0.0.1` 不在白名单而**全部返回 403 `调用方不在 IP 白名单`**！
  3. **Cookie 会话调 MCP 转发工具在生产环境触发 CSRF 403 + 配额双扣 + 双连接死锁**：
     - 浏览器 Cookie 会话经 `_forward()` 转发时 `base_url="http://127.0.0.1"`，若生产域名未写入 `RENGU_AUTH_ALLOWED_ORIGINS`，转发的 POST 会报 403 `CSRF_ORIGIN_REJECTED`。
     - 每次 `_forward()` 都会二次经过 `authenticate_key()` 造成**配额双倍扣减**，同时在外层已占 1 条 DB 连接的情况下再新开 1 条 DB 连接（`db_pool_size=10` 下仅 5 并发 MCP 工具调用即可触发连接池自锁超时！）。
- **修复方案**：
  1. 为 JSON-RPC 批量请求增加严格上限（如 `MAX_BATCH_SIZE = 10`），并对批量中每一个 `tools/call` 单独扣减配额与独立超时控制；为每个用户/密钥增加工作空间创建速率与总数配额。
  2. **废弃 `httpx.ASGITransport` 回环自调用**：将 `/machine/objects:query`、`/machine/actions/{id}:execute` 等底层逻辑抽离为纯 Service 函数，由 HTTP 路由和 MCP 工具共同在**同一请求上下文与数据库连接**下直接调用（彻底根除 IP 白名单失效、CSRF 误杀、配额双扣与连接池自锁 4 个问题）。

---

### [A-03] P1：本地函数 AST 沙箱存在原地容器扩容 OOM、f-string 内存炸弹与事件循环 ReDoS
- **代码位置**：`backend/app/modules/functions/runtime.py:70-124, 461-471, 928-931, 1182-1200, 1523-1524`
- **根因分析**：
  本地本体函数（`runtimeMode="local"`）同时可由用户手写、构建助手 AI 生成或通过 MCP `builder_function_save` 保存，并在 API/Worker 主进程内由 `SandboxInterpreter` 解释执行。虽然设计者限制了 `MAX_ITEMS=5000`、`MAX_BYTES=65536`、`MAX_STEPS`，但存在 **4 处可导致整个 Python 进程瞬间 OOM 或 CPU 卡死的沙箱资源逃逸**：
  1. **原地变更方法绕过 `bounded()` 检查（`runtime.py:466-471, 928-931`）**：`list.extend`、`list.append`、`dict.update`、`set.update` 属于原地修改方法，返回值是 `None`。`_invoke_callable` 在调用完成后仅对返回值执行 `bounded(None)`，**从未检查被修改容器的长度**。循环调用几十次 `x.extend(x)` 即可在极少步数内构造出数千万元素列表直接 OOMKill 进程。
  2. **字符串方法与 f-string `format()` 先分配巨型内存后校验（`runtime.py:461-465, 928, 1193-1199`）**：
     - `JoinedStr` 第 1194 行直接调用 Python 原生 `format(val, fmt)`，未限制 `fmt` 宽度，类似超大宽度格式说明符会先在 C 层分配数百 MB～GB 字符串，之后才到第 1198 行校验长度。
     - `str.replace` 与 `str.join` 同样在 C 层一次性生成巨型输出字符串后，才进入第 931 行 `bounded()`。
  3. **`_build_base_env()` 覆盖了安全版 `list`/`dict`（`runtime.py:1523-1524`）**：`SAFE_BUILTINS` 原本用 `bounded(list(v))` 和 `bounded(dict(...))` 做了包装，但在第 1523–1524 行被硬编码覆写回原始内置 `list` 和 `dict`。
  4. **异步事件循环上的同步正则回溯 ReDoS（`runtime.py:70-124`）**：`_safe_re_*` 允许最长 512 字符正则对 64 KiB 文本执行 Python 标准库 `re` 匹配，且**直接在 FastAPI/Worker 主 asyncio 事件循环同步执行、无超时中断**。一旦用户或大模型写出灾难性回溯正则，单次调用即可 100% 锁死整个事件循环，且 `deadline` 检查无法生效。
- **修复方案**：
  1. 为所有可变容器方法（`append/extend/update/add/setdefault`）及字符串放大方法（`replace/join`）编写包装函数，在执行前预估输出长度/元素总数并在超限时立即拒绝；f-string `format_spec` 仅允许白名单安全格式（如精度与对齐宽度 ≤ 64）。
  2. 移除 `_build_base_env()` 第 1523–1524 行对 `list`/`dict` 的覆写。
  3. 正则引擎改为线性时间库 `re2`（`google-re2`）或使用支持 `timeout` 参数的 `regex` 库并在独立受控工作线程/子进程中执行（或设置严格短超时 + 独立进程池）。

---

### [A-04] P1：`ont.call_function()` 绕过 API Key 函数白名单，且 AIP Logic LLM 函数缺少外发治理与推理标签兼容
- **代码位置**：`backend/app/modules/functions/ontology_sdk.py:569-656`、`backend/app/modules/functions/executor.py:95-107`、`backend/app/modules/functions/llm_runtime.py:213-280`
- **根因分析**：
  1. **API Key 函数白名单绕过（`ontology_sdk.py:576-652`）**：机器接口调用函数时会按 `api_keys.py:1381` 校验 `function_allowlist`。但若被允许的函数 A 内部调用 `ont.call_function("FN-B", ...)`，`ontology_sdk.py:581` 仅检查了 `functions:view`，**未检查 `user.function_allowlist`**，导致受限 API Key 可借由函数编排间接调用未授权的敏感/远端/LLM 函数；同时每次嵌套调用都会新建 `OntologySdk` 实例，重置 `max_queries=24` 预算，允许 4 层嵌套产生指数级查询放大。
  2. **AIP Logic（`runtimeMode="llm"`）绕过数据外发治理（`executor.py:103-107`）**：`remote_http` 函数强制检查治理操作 `operation="external"`（要求明文与外发授权），而 `llm` 函数通过 `contextBindings` 读取真实业务对象与关联数据并发送给第三方大模型 API，却仅检查 `operation="invoke"` 而**未检查 `"external"` 治理策略**，且 `SECRET_PATTERN` 仅扫描静态模板、不拦截运行时拉取的业务敏感字段。
  3. **LLM 函数插值与推理模型崩溃隐患（`llm_runtime.py:227-280`）**：
     - 模板占位符 `{{var}}` 直接把用户输入与数据库字段拼入主指令区（早于 `<function_inputs>` 边界），扩大间接提示词注入面。
     - `_extract_json()`（`llm_runtime.py:267-280`）未像 `qa/llm.py:207` 那样剥离 `<think>...</think>` 思考块，若生产环境切换至 Qwen3 / DeepSeek-R1 等推理模型且思考过程中出现 `{}`，会直接导致 JSON 解析失败（502 `FUNCTION_LLM_OUTPUT_INVALID`）。
- **修复方案**：
  1. 在 `OntologySdk.call_function()` 中强制校验 `if user.function_allowlist is not None and fn.code not in user.function_allowlist: raise Forbidden(...)`，并在整个调用栈共享同一 `query_budget` 计数器。
  2. 在 `executor.py` 对 `mode == "llm"`（尤其是绑定了 `contextBindings` 或调用云端模型时）同样执行 `"external"` 治理校验，并在外发前对 `ont_context` 复核脱敏与凭据扫描。
  3. `llm_runtime._extract_json()` 统一复用 `qa/llm.py:extract_json_object_text()`；模板渲染改用结构化引用或转义分隔符，禁止将不受信任的输入直接裸拼入指令段。

---

### [A-05] P1：公开嵌入助手 `/api/agent/v1/*` 无频率限制与行权限兜底，开启后存在刷量与数据暴露风险
- **代码位置**：`backend/app/modules/agent/router.py:44-106`、`backend/app/modules/agent/service.py:64-84, 130-145, 215-235`
- **根因分析**：
  - 虽然默认 `agent_public_ontology_ids=[]`（关闭），但一旦按需启用供外部匿名嵌入使用：
    1. **无任何鉴权、无 Origin 校验、无 IP 限流、无并发/日调用配额**：任何匿名访问者可无限调用 `POST /api/agent/v1/sessions` 灌满 `qa_session` 表，并无限并发调用 `POST /sessions/{sid}/ask` 刷爆云端 LLM Token 账单及打满数据库连接池。
    2. **默认全表无限制读取 + 缺失 ORM 治理上下文**：`agent/service.py:139` 直接赋予匿名访客 `{code: None for code in objects}`（全空间已发布对象的无限制行权限），且 `public_db()` 未调用 `bind_request_context()`，导致 `session.info["governance_user"]` 为空，使 ORM 查询路径直接跳过 `PolicySession.check_orm_read()`。
- **修复方案**：
  1. 开启公开嵌入前，必须在网关或应用层增加**按 IP + 按工作空间的令牌桶限流、单会话轮次上限、会话过期清理及独立 LLM 预算上限**。
  2. 为公开嵌入工作空间引入显式“公开只读角色 / 公开对象白名单”，禁止默认 `row_filters={code: None}` 全表放行；在 `public_db()` 内显式绑定 `governance_user` 与固定 `data_purpose="public_qa"`。

---

### [A-06] P1：模型设置检测接口缺少 SSRF 防护与生产 HTTPS 强制约束
- **代码位置**：`backend/app/modules/admin/model_settings.py:76-100, 255-317`
- **根因分析**：
  - 对比 `data/connector.py`、`functions/remote.py`、`integration/adapters.py` 均实现了 DNS 解析后校验 IP（禁云元数据 `169.254.169.254` / `100.100.100.200`、禁链路本地/多播、关闭 `trust_env`），`admin/model_settings.py` 在 `ModelValue.valid_url()` 和 `POST /settings/models/{usage}/connection` 中**完全缺失网络目标校验**：
    - 允许向任意内网 IP/端口或云元数据地址发起 `GET {base_url}/models`；
    - `httpx.AsyncClient` 未设 `trust_env=False`，会隐式读取宿主机代理环境变量；
    - 保存配置后，智能助手与构建助手的每次对话都会将大量业务表结构与数据发往该 `base_url`（若被误配或恶意指向明文 `http://` 外网地址，将造成业务数据明文外泄）。
- **修复方案**：
  1. 复用 `integration/adapters.py:pin_http_target()` 与 `forbidden_metadata_host()`，拒绝云元数据地址、链路本地与非授权内网地址，仅对显式配置的 `RENGU_LLM_ALLOWED_HOSTS`（含本地 Ollama 时的 `127.0.0.1:11434`）放行，并设置 `trust_env=False`。
  2. `env="prod"` 下，除显式列入白名单的内网 Ollama 地址外，强制要求 `base_url` 使用 `https://`。

---

### [A-07] P1：助手队列 SSE 在多进程下唤醒失效，且会话提前关闭存在生命周期隐患
- **代码位置**：`backend/app/modules/qa/message_queue.py:242-304`、`backend/app/modules/qa/wakeup.py`
- **根因分析**：
  1. `stream_queue()` 依赖 `subscribe_conversation(oid, conversationId)`——这是一个**进程内内存字典**（`asyncio.Event`）。一旦部署独立 Worker 进程或 2 个以上 API 副本，Worker 写完进度调用 `notify_queue()` 根本无法通知到 API 进程里的 SSE 连接，只能靠 350ms / 12s 轮询兜底，既浪费数据库连接又显著拉高延迟。
  2. `stream_queue()` 第 265 行在依赖注入的 `SessionDep` 上手动调用 `await session.close()`，随后 FastAPI 响应结束后 `get_session()` 依赖的 `finally` 块仍会尝试 `await session.commit()`，在不同 SQLAlchemy 异步驱动状态下容易触发连接生命周期异常。
- **修复方案**：
  1. 将跨进程进度通知升级为 PostgreSQL `LISTEN / NOTIFY`（按 `ontology_id` 复用单条常驻连接扇出到进程内订阅者）或 Redis Pub/Sub。
  2. `stream_queue` 在初始化校验完毕后，使用独立短生命周期 `async with scoped_sessions(...)` 读取初始快照，不手动关闭 FastAPI 托管的 `SessionDep`。

---

## 3. 构建助手（Build Assistant）深度漏洞与隐患剖析

构建助手拥有直接修改本体元模型、生成 Python 函数代码、自动建物理表和读写外部数据库元数据的最高工程权力，任何边界松动都会直接放大为平台级风险：

### [B-01] P1：托管建表自动创建可见数据源暴露平台主库信息，且默认全列授予写权限
- **代码位置**：`backend/app/modules/data/managed_storage.py:111-147, 215-232`、`backend/app/modules/data/router.py:55-106`、`backend/app/modules/auto_ontology/build_conversation.py:118`
- **根因分析**：
  1. **泄露平台主库基础设施信息**：每当构建助手或 MCP 执行正向建模托管建表（`read_binding` + `managed: true`）时，`_ensure_local_datasource()` 会向 `datasource` 表插入一条 `internal=False` 的可见记录 `DS-MANAGED-{oid}`，并将 `settings.database_url` 中的**平台主库真实内网 `host`、`port`、`database`、`username` 原样写入**。任何拥有 `connections:view` 的成员调用 `GET /api/data/v1/datasources` 即可看到平台数据库地址与账号；同时由于 `internal=False`，构建助手自身的 `search_authoring`（`build_conversation.py:118`）也会把它当作普通外部连接检索出来，可能误生成修改该连接的步骤。
  2. **自动将全部非敏感列加入 `write_columns`**：`managed_storage.py:215-218` 自动把除 PK/敏感/隐藏外的**每一列**全部加入 `GovernedBinding.write_columns`，无需用户在审阅页逐列确认。若建模阶段漏标某个系统审计/财务字段的 `sensitive` 属性，则自动成为可被动作直接改写的列。
- **修复方案**：
  1. 将 `DS-MANAGED-{oid}` 标记为 `internal=True`（或专用 `is_managed=True` 类型），`host`/`port`/`username` 字段在表和 API 输出中统一脱敏为虚拟标识（如 `host="platform-managed"`, `port=0`, `user="managed"`），严禁把 `settings.database_url` 真实连接串属性复制到业务表。
  2. 托管建表返回清晰的可写列清单并在构建计划审阅卡片中显式高亮，支持在 `read_binding` 步骤中按需收窄 `writeColumns`。

---

### [B-02] P1：构建助手对话导入/跨助手交接的 Prompt 注入面，及外部库内省阻塞事务
- **代码位置**：`backend/app/modules/auto_ontology/conversations.py:154-183, 334-348`、`backend/app/modules/auto_ontology/handoff.py:190-206, 454-466`、`backend/app/modules/auto_ontology/build_sources.py:43-66`
- **根因分析**：
  1. **伪造 `assistant` 历史注入（`conversations.py:154-183`）**：`POST /assistant/conversations` 允许客户端通过 `history: list[ImportedTurn]`（最大 250KB）导入任意 `role: "assistant"` 历史消息并直接持久化为 `BuildMessage(source="browser_import")`，随后在 `send()`（第 336 行）中直接作为真实多轮助手上下文传给大模型。尽管系统提示词声明 `browser_import` 仅作资料，但长段伪造的助手历史极易诱导构建模型输出偏向性的函数代码、放宽治理策略（`target="governance"`）或错误修改规则/动作。
  2. **跨助手交接文本直拼（`handoff.py:190-206`）**：从智能助手跳转构建助手时，原提问文本、对象名称、字段及报错信息直接拼接进首条用户 Prompt；回到原问题（`:return-to-question`）时，构建阶段上下文又回注给智能助手。若原业务表名/字段注释或历史提问中夹杂对抗文本，会在两个助手间形成跨边界上下文污染。
  3. **构建期间外部数据库同步内省阻塞连接池（`build_sources.py:43-66` + `conversations.py:278-348`）**：构建助手在持有主库事务与行锁（`owned(..., lock=True)`）的情况下，先调大模型、再在工具循环中同步调用 `source_search` / `source_read` 连接外部 MySQL/达梦/PostgreSQL/ES 内省表结构（超时最高 30s × 多轮），极易导致单次对话占锁数分钟、前端 `BUILD_CONVERSATION_BUSY` 冲突及主库连接池耗尽。
- **修复方案**：
  1. `browser_import` 历史入模时不得直接冒充真实 `role: "assistant"` 对话历史，应统一封装在单独的只读资料块（如 `<imported_reference_notes>`）内，限制单次导入条数与长度，并在高危目标（`governance`、`connection`、`function`、`read_binding`）生成计划时增加强制人工字段对比审阅标记。
  2. 跨助手交接采用结构化 JSON 字段传递（禁止把未转义的自然语言诊断直接拼成指令句）。
  3. 外部数据源表/列元数据改为基于已同步的 `datasource_table` 本地缓存检索，仅在用户显式点击“刷新表结构”时走独立无事务连接内省。

---

### [B-03] P1：托管建表 DDL 索引截断冲突与 `SECURITY DEFINER` 授权时机隐患
- **代码位置**：`backend/migrations/versions/data_0090_managed_table_ddl.py:71-75, 92-99, 109-116`
- **根因分析**：
  1. `v_idx := format('uq_%s_pk', left(p_table, 52));` —— 允许的托管表名长度可达 60+ 字符（`ont_m_<oid>_` + 48 字符）。若同一本体存在两张前 52 字符相同的长表名，第二张表的 `CREATE UNIQUE INDEX IF NOT EXISTS` 会因同名索引已存在而**静默跳过**，导致第二张托管表缺少主键唯一索引、数据重复写入不报错！
  2. `data_0090` 与 `ontology_0093` 仅在迁移执行当刻判断 `IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rengu_ontology_scoped')` 才授予 `EXECUTE`。若生产环境在先跑部分脚本后补建角色或重新导入 SQL dump（`pg_dump` 不含全局角色及部分权限），上线后首次托管建表即报 `permission denied for function rengu_provision_managed_table`。
- **修复方案**：
  1. 唯一索引名改为 `uq_` + 表名前 40 字符 + `_` + `substr(md5(p_table), 1, 8)` + `_pk`，彻底杜绝截断冲突。
  2. 提供幂等的部署后权限核查命令（如 `python -m app.cli verify-db-grants --apply`），在每次上线前统一核对并补齐 `rengu_ontology_scoped` 与 `qa_readonly` 的表/序列/函数执行授权。

---

## 4. 权限体系、多本体隔离与认证治理漏洞深度核查

### 权限模型与隔离边界核查结果

好消息是，本次对全部 124 个 Alembic 迁移的静态扫描验证了：所有包含 `ontology_id` 的业务与元模型表（包括最新的 `0083`–`0099` 迁移表：`ontology_build_job`、`ontology_build_conversation`、`assistant_message_queue`、`ontology_writeback_overlay`、`qa_workshop_batch`、`qa_virtual_scenario` 等）均已正确开启 `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY` + `ontology_scope` 策略。

但在应用层权限组合、默认开关与平台级接口隔离上，存在 **4 处严重失配**：

### [P-01] P0：数据治理与行级拒绝默认全关，生产漏配即全员明文通看
- **代码位置**：`backend/app/core/config.py:88-91`、`backend/app/modules/governance/policy.py:423`、`backend/app/modules/governance/query_guard.py:301-303`、`backend/app/modules/admin/permissions.py:92-96, 187-201`
- **根因分析**：
  1. `governance_policy_enabled` 默认 `False`（连 `exports/.../compose.yaml:21` 也默认 `false`！）。只要生产忘开 `RENGU_GOVERNANCE_POLICY_ENABLED=true`，管理员在治理界面精心配置的全部密级标签、字段脱敏规则（`redact`/`null`）、用途限制（`purposes`）和外发禁止规则**全部静默放行，且界面和日志无任何“当前治理未生效”告警**。
  2. `row_level_default_deny` 默认 `False`（`compose.yaml:22` 同为 `false`）。在 `admin/permissions.py:92-96` 中，只要一个 `editor` 或 `viewer` 尚未被分配绑定到该本体的角色，或角色里未显式对新发布对象写 `view: false`，系统就**自动授予该用户对工作空间内所有已发布对象的无限制行级读取权（`None`）**。
- **修复方案**：
  - `env="prod"` 下强制将 `governance_policy_enabled` 与 `row_level_default_deny` 的默认值改为 `True`（或至少在管理台顶部与 `/readyz` 诊断接口显式标红告警当前处于“宽松兼容模式”）。

---

### [P-02] P1：`ontology_permissions()` 与 API Key 授权分裂，导致 `editor` 签发的 API Key 权限高于本人浏览器权限
- **代码位置**：`backend/app/common/auth.py:72-108` vs `backend/app/modules/admin/api_keys.py:561-576, 735-738, 1252-1258, 1327-1328` vs `backend/app/modules/admin/permissions.py:18-36`
- **根因分析**：
  - `workspace_role_permissions(role, base)`（`auth.py:72-86`）和 `function_access_predicate()`（`permissions.py:18-36`）以及 `api_keys.py` 全部认为：工作空间 `editor` 自动拥有 `ONTOLOGY_EDITOR_PAGES` 的 `manage` 权限（含对象、关系、指标、动作、函数、数据连接、发布等），`viewer` 自动拥有 `ONTOLOGY_VIEWER_PAGES` 的 `view` 权限。
  - 但人类浏览器请求经过 `bind_workspace()` → `ontology_permissions()`（`auth.py:105-108`）时，代码**只写了 `if role == "owner":`**，完全漏掉了 `editor` 和 `viewer`！
- **双重严重后果**：
  1. **权限越级（API Key > 本人会话）**：若用户 Alice 在空间 2 是 `editor`，但平台角色里没有 `connections:manage` / `releases:manage` / `functions:manage`，她在浏览器里无法编辑本体；但只要她有 `api-keys:manage` 权限，调 `POST /api-keys` 签发绑定自己的密钥时，`api_keys.py:737` 会调用 `workspace_role_permissions("editor", user.func)`，直接赋予该 API Key 全套 `ontology:build` 管理权限，**用自己签发的密钥反超了自己浏览器会话的权限**！
  2. **部署后大量合法编辑者/查看者报 403**：管理员仅在工作空间成员页把某人设为 `editor` 或 `viewer`，却未同时去平台角色管理页给他配全局角色时，该用户在前端进入绝大多数工作空间页面直接 403。
- **修复方案**：
  - 统一工作空间角色语义（按 `AGENTS.md` “成员权限作为可选配置”）：明确决策 `editor` / `viewer` 的默认页面能力是否由 `ontology_permissions()` 统一展开，让浏览器会话、`function_access_predicate` 和 API Key 签发/鉴权三处**使用同一个 `effective_workspace_permissions()` 单一真源**，绝不允许 API Key 权限超出其绑定主体在浏览器中的有效权限。

---

### [P-03] P1：API Key 列表、详情、修改与吊销接口缺少用户归属与工作空间隔离
- **代码位置**：`backend/app/modules/admin/api_keys.py:608-710, 814-873, 904-923, 1046-1052`
- **根因分析**：
  - `GET /api-keys`、`GET /api-keys/{id}`、`GET /api-keys/{id}/calls`、`PATCH /api-keys/{id}`、`POST /api-keys/{id}:revoke` 均**没有按当前用户或当前工作空间做归属过滤**。
  - 任何被赋予 `api-keys:view` 或 `api-keys:manage` 的角色成员，均可枚举全平台所有其他用户和服务账号的密钥元数据、最近调用 IP 与调用路径，并能直接收窄策略或吊销高权用户的生产集成密钥（引发业务中断 DoS）。
  - 另外 `POST /service-accounts/{id}:revoke`（`api_keys.py:1046-1052`）仅校验了 `api-keys:manage`，漏掉了创建/修改服务账号均要求的 `roles:manage`。
- **修复方案**：
  - 区分“平台超级密钥管理员”与“普通密钥使用者”：非平台角色管理员（缺 `roles:manage`）只能查看、修改、轮换和吊销 `user_id == current_user.id` 且绑定工作空间属于自己可见范围的个人密钥；服务账号吊销补齐 `check_func(user, "roles", "manage")`。

---

### [P-04] P1：多租户边界与工作空间枚举面（跨空间用户/角色列表暴露）
- **代码位置**：`backend/app/modules/ontology/router.py:344-368, 410-422`、`backend/app/common/auth.py:327`
- **根因分析**：
  - `auth.py:327` 明确标注 `x_tenant_id: 一期单租户：只透传，不过滤`。
  - 任何单个工作空间的所有者调用 `GET /workspaces/{oid}/member-options` 和 `GET /workspaces/{oid}/role-bindings`，均可直接读取全平台所有启用用户的编号与姓名以及全平台所有 `SysRole` 清单。若未来用于跨部门/多客户隔离部署，会构成租户间目录信息泄漏。
- **修复方案**：
  - 若当前为单组织内网部署，在交付文档中明确“平台为单租户多工作空间模型，用户/角色目录全局共享”；若需面向外部多客户 SaaS 部署，必须为 `sys_user` / `sys_role` / `api_key` 增加强约束 `tenant_id` 隔离并开启对应 RLS 策略，禁止从客户端未认证的 `X-Tenant-Id` 请求头读取租户身份。

---

## 5. 生产部署暗雷全景清单（最容易在上线当天炸锅的 10 个坑）

结合 `backend/Dockerfile`、`backend/docker-compose.yml`、`backend/.env.example`、`exports/rengu-ontology-deploy-20261121-134027/{compose.yaml,nginx.conf}` 与核心配置代码，按上线时间线梳理出**最致命的 10 个部署暗雷**：

| # | 暗雷场景 | 触发条件 | 上线后的直接症状 | 精确源码/配置定位 |
|---|---|---|---|---|
| **1** | **切 `RENGU_ENV=prod` 后问数全 503，不切则问数跑在主库可写账号** | 生产未单独创建只读 DB 账号并配置 `RENGU_QA_READONLY_DATABASE_URL`，或误把 `RENGU_ENV` 留成 `dev` | 切 `prod` 漏配 → 智能助手问数全部报 503 `QA_EXEC_UNAVAILABLE`；留 `dev` → NL2SQL 直连主库可写账号且本地数据源/测试保护减弱 | `backend/app/db/session.py:71-73` |
| **2** | **内置加密种子静默生效 → 后期改密钥全库密文解不开** | 上线漏配 `RENGU_DS_SECRET_KEY`，后续安全巡检补配单密钥 | 初期密码可用公开源码解密；后期单密钥替换导致所有数据源密码 & LLM Key 报 503 无法解密 | `backend/app/modules/data/secrets.py:25-78` |
| **3** | **Nginx 终止 TLS + Uvicorn 无 `--proxy-headers`** | 按现有 `Dockerfile` + `nginx.conf` 挂载 HTTPS 证书上线 | 全站浏览器登录与保存报 403 `CSRF_ORIGIN_REJECTED`；Cookie 丢 `Secure`；API Key IP 白名单全拒；审计 IP 全为 `172.18.x.x` | `backend/Dockerfile:8`、`nginx.conf:14-15`、`login.py:79,92` |
| **4** | **`docker compose up` 漏带 `--profile runtime`** | 直接运行 `exports/.../compose.yaml` | `worker`（`unified_worker`）完全未启动！智能助手 Goal 任务、规则定时、动作外部派发、事件投递永久停在 `queued` | `exports/.../compose.yaml:10,72-75` |
| **5** | **扩容多 API 副本或 `uvicorn --workers > 1`** | 生产压测/扩容时增加 API Worker 数 | 每个 API 进程都起 5 个内嵌后台循环（镜像/CDC/函数/构建/助手队列），且每个容器启动都跑 `alembic upgrade head`，引发 DDL 锁冲突、重复扫描、SSE 失灵、连接池被打爆 | `backend/app/main.py:42-63`、`backend/Dockerfile:8` |
| **6** | **生产外部数据源全部连不上 / MySQL RDS TLS 域名被拒** | 切 `prod` 后未把数据库主机填入 `RENGU_DS_ALLOWED_HOSTS`；或连接开启 SSL 的云 MySQL RDS 域名 | 所有连接测试报“未授权连接此数据源”；MySQL 启用 TLS 且填域名时硬报错“当前不支持此数据源的域名 TLS 主机名校验”（见 `connector.py:180`） | `backend/app/modules/data/connector.py:64-85,175-182` |
| **7** | **云 RDS（阿里/腾讯/AWS）执行 Alembic 迁移崩溃** | 生产使用托管云 PostgreSQL 普通账号跑迁移 | `0001` 建 `vector` 扩展、`0085` 建 `pg_trgm` 扩展、`0018` 执行 `CREATE ROLE rengu_ontology_scoped` 均需高权/扩展白名单；且 `compose.yaml` 用 `pg16` 而本地 `docker-compose.yml` 用 `pg17`，跨大版本 `pg_dump` 导入易出错 | `migrations/versions/20261025_0001*`、`ontology_0018*`、`qa_0085*`、`compose.yaml:35` |
| **8** | **带 IP 白名单的 API Key 调 MCP 全部 403** | 外部 AI/系统使用配置了 `ip_allow` 的 API Key 调 MCP 的对象/动作/函数工具 | `_forward()` 经 `ASGITransport` 转发后来源 IP 变成 `127.0.0.1`，被内层鉴权 100% 拒绝且配额双扣 | `backend/app/modules/qa/mcp_tools.py:214-218`、`api_keys.py:1225` |
| **9** | **PostgreSQL 连接池总预算超限** | 多服务共享同一 PG 实例（默认 `max_connections=100`） | API（主池 10 + 只读池 5）+ `unified_worker` + `qa-eval` + `event.worker` + `integration.worker` + Procrastinate 队列池/LISTEN 连接，未做统一配额核算在并发高时出现 `FATAL: sorry, too many clients already` | `backend/app/core/config.py:25-33`、`backend/README.md:91` |
| **10** | **生产默认裸露 `/docs`、root 容器、弱初始密码、安全响应头缺失** | 未覆盖 FastAPI 启动参数、未改 `admin123`、直接沿用 `nginx.conf` | `/docs` 与 `/openapi.json` 无鉴权暴露全站 API 结构；容器以 `root` 运行；`nginx.conf` 缺点击劫持与 CSP 防护；工作空间 `id=1` 可被误删清库 | `backend/app/main.py:98`、`Dockerfile:1-8`、`nginx.conf:1-30`、`README.md:125` |

### 其他需同步处理的隐蔽工程陷阱
- **SQL 防护中的计算放大（[D-05]）**：`sql_guard.py` 允许 `WITH RECURSIVE` 递归 CTE、`RegexpReplace` 和 `ArrayAgg`，若大模型生成错误递归或恶意查询，虽然有 `statement_timeout=15000ms` 兜底，但高并发下仍可打满只读库 CPU 与临时磁盘。建议在 `sql_guard.py` 禁止 `WITH RECURSIVE`（或限制递归深度）并限制单个查询最大 JOIN 数量（如 ≤ 6）。
- **AIP Logic LLM 函数不兼容推理模型 `<think>` 标签**：见 [A-04]，生产切换到 Qwen3 / DeepSeek-R1 系列模型时，已发布的 LLM 语义函数会批量报 502。
- **未提交变更的发布打包漂移**：`backend/README.md:142` 已提醒 `git archive` 不会打包未提交文件；当前工作区存在 `0092`–`0099` 等大量未提交迁移与代码，构建部署镜像前必须先完成完整提交、单头验证与前后端同版本对齐。
- **独立 `exports/` 目录防误提交**：确认当前 `git ls-files exports backend/.env` 为空（未纳入版本库），但本地工作区存在含 `.env` 的导出目录（`exports/rengu-ontology-deploy-windows-x64-*/.env`），须确保 `.gitignore` 永久忽略 `exports/` 与所有 `*.env`，防止打包或提交时意外泄漏真实密钥。

---

## 6. 生产环境安全部署核对表（上线前必过门禁）

### 6.1 生产 `.env` 必配安全基线

```bash
# === 1. 运行环境与密码学（缺失禁止启动） ===
RENGU_ENV=prod
# 必须用 python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" 生成 32B 强随机密钥
RENGU_DS_SECRET_KEY=<独立生成的强随机 Fernet Key>
RENGU_RULE_REPLAY_SIGNING_KEY=<独立生成的 32B+ 随机串>

# === 2. 数据库角色严格分离（严禁使用超级用户或 BYPASSRLS 账号） ===
RENGU_DATABASE_URL=postgresql+asyncpg://rengu_app:<强密码>@<pg-host>:5432/rengu_ontology
RENGU_QA_READONLY_DATABASE_URL=postgresql+asyncpg://rengu_qa_ro:<强密码>@<pg-host>:5432/rengu_ontology
RENGU_DB_POOL_SIZE=20
RENGU_DB_MAX_OVERFLOW=10
RENGU_QA_DB_POOL_SIZE=10
RENGU_QA_DB_MAX_OVERFLOW=5

# === 3. 认证、Cookie 与 CSRF（HTTPS 反向代理必配） ===
RENGU_AUTH_COOKIE_SECURE=true
RENGU_AUTH_ALLOW_ANY_ORIGIN=false
RENGU_AUTH_ALLOWED_ORIGINS='["https://ontology.your-company.com"]'
RENGU_AUTH_SESSION_HOURS=8

# === 4. 数据治理与行级权限（强安全模式） ===
RENGU_GOVERNANCE_POLICY_ENABLED=true
RENGU_ROW_LEVEL_DEFAULT_DENY=true

# === 5. 外部网络白名单与出站收敛 ===
RENGU_DS_REAL_CONNECT=1
RENGU_DS_ALLOWED_HOSTS=biz-pg.internal,biz-mysql.internal
RENGU_INTEGRATION_REAL_CONNECT=false
RENGU_AGENT_PUBLIC_ONTOLOGY_IDS=[]

# === 6. 进程拓扑隔离（API 与 Worker 解耦） ===
RENGU_EMBEDDED_WORKERS_ENABLED=false
RENGU_FUNCTION_JOBS_ENABLED=false
```

### 6.2 PostgreSQL 初始化与角色权限核对（云 RDS / 自建通用）

1. **统一 PostgreSQL 大版本**：开发与生产严格统一为 **PostgreSQL 17 + `pgvector`**（修正 `exports/.../compose.yaml` 的 `pg16` 版本回退）。
2. **预先准备扩展与受限角色**（DBA/超级用户在跑 Alembic 前一次性执行）：
   - 安装扩展：`CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm;`
   - 运行态受限组角色：`CREATE ROLE rengu_ontology_scoped NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;`
   - 应用账号 `rengu_app`：`LOGIN NOSUPERUSER NOBYPASSRLS`，授予 `rengu_ontology_scoped` 成员身份；迁移阶段如需建表由独立迁移账号完成，切勿给常驻应用账号 `SUPERUSER` 或 `BYPASSRLS`。
   - 问数只读账号 `rengu_qa_ro`：`LOGIN NOSUPERUSER NOBYPASSRLS`，仅授予 `SELECT` 权限与 `rengu_ontology_scoped` 成员身份（或明确的非 BYPASSRLS 受限权限），验证 `SET default_transaction_read_only = on` 生效。
3. **独立执行迁移（严禁放在多副本 API 容器 `CMD` 中）**：
   - 发版前作为独立一次性 Job 执行 `uv run alembic upgrade head` 与 `uv run python -m app.jobs.operations_setup --prepare`。
   - 初始化管理员后**第一时间登录并修改默认密码 `admin123`**，随后删除 `.local/admin-login.txt`。

### 6.3 反向代理与容器加固

1. **Uvicorn 命令行**：增加 `--proxy-headers --forwarded-allow-ips="<仅反代网段>"`，并在 `env="prod"` 下关闭 FastAPI `docs_url=None, redoc_url=None, openapi_url=None`。
2. **Dockerfile**：切换非特权用户 `USER appuser`，将迁移命令从 `CMD` 移出为独立发布步骤。
3. **Nginx 安全头与 SSE 配置**：
   - 保留 `proxy_buffering off;` 与 `proxy_read_timeout 300s;`（保障 SSE 流不被缓冲截断）；
   - 补充安全响应头：`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: strict-origin-when-cross-origin`、`Content-Security-Policy`（禁止被任意站点 iframe 嵌入点击劫持）、HTTPS 下启用 `Strict-Transport-Security`。
   - 在 Nginx 层对 `/api/auth/v1/login`、`/api/auth/v1/password`、`/api/agent/v1/*` 叠加 `limit_req_zone` 边缘限流。

---

## 7. 分批修复路线图与上线前验收清单

建议按以下 **3 个硬门禁批次** 先于或并行于功能/体验优化落地，避免“优化跑得越快、漏洞放大越快”：

| 批次 | 优先级 | 纳入修复项 | 核心目标 |
|---|---|---|---|
| **Batch S1（上线阻断修复）** | **P0（必须完成方可部署）** | **S-01**（prod 禁内置密钥）、**S-02**（API Key 轮换归属校验）、**S-03**（NL2SQL 候选/名称扫描补齐行级过滤、治理校验与 LIMIT/pg_trgm）、**S-04**（恢复登录限流 + 先验密后加锁）、**S-05**（反代 `--proxy-headers` + Cookie Secure + Origin 基线）、**S-06**（默认空间禁删 + 软删除冷静期）、**S-07**（拆分 API 内嵌 5 循环 + compose 必启 worker）、**P-01**（prod 默认开治理与行级默认拒绝） | 消除全部越权接管、跨行数据泄漏、误清库与上线即崩的部署致命伤 |
| **Batch S2（智能助手 & 构建助手纵深加固）** | **P1（正式交付前必做）** | **A-01**（GoalProfile 显式白名单才放开 auto 写）、**A-02**（MCP 批处理上限 + 废除 `ASGITransport` 内转发）、**A-03**（函数沙箱容器/格式化防 OOM + 线性正则防 ReDoS）、**A-04**（`ont.call_function` 校验白名单 + LLM 函数外发治理与 `<think>` 兼容）、**A-05**（公开嵌入限流与治理绑定）、**A-06**（模型检测 SSRF 防护）、**A-07**（SSE 跨进程唤醒）、**B-01**（`DS-MANAGED` 隐藏主库信息）、**B-02**（导入历史隔离与外部内省去锁）、**B-03**（索引名哈希防截断冲突）、**P-02/P-03**（角色权限单一真源 + 密钥列表归属隔离）、**D-02**（支持 MySQL 域名 TLS 校验） | 封堵智能助手与构建助手所有高危权限、DoS、SSRF 与数据外发缺口 |
| **Batch S3（运维加固与合规收口）** | **P2（持续演进）** | **D-03**（云 RDS 幂等角色/扩展检查脚本）、**D-04**（关闭 prod `/docs` + 非 root 容器）、**D-05**（`sql_guard` 禁 `WITH RECURSIVE` / 限 JOIN）、**D-06**（Nginx 安全响应头）、**D-07**（服务账号吊销权限对齐）、**P-04**（按需补齐多租户目录隔离） | 达到生产级安全合规与高可用运维标准 |

### 上线前真实界面与联调验证清单（待用户明确授权后执行）

> 按项目 `AGENTS.md` 规范，本轮审计未执行任何测试、构建或探活。以下验证项须在代码修复完成并获用户明确授权后，通过真实前端界面与目标部署环境逐项闭环验收：
> 1. **认证与反向代理回归**：在 HTTPS Nginx 反代后，通过浏览器完成登录、改密、连续错误密码触发 429 限流、退出，核验 `Set-Cookie` 含 `HttpOnly; Secure; SameSite=Lax`，`audit_log.ip` 为真实客户端 IP 而非代理 IP。
> 2. **权限隔离与提权封堵**：
>    - 非超级管理员（含 `api-keys:manage`）尝试访问/轮换他人高权 API Key → 预期 403/404；
>    - 工作空间 `editor` 在浏览器与签发 API Key 两侧权限完全一致，不可越权提升；
>    - 受行级范围限制的用户在智能助手提问未授权区域/客户/枚举值 → 核验回答、反问、名称纠错与样例均不泄漏未授权行值；
>    - 启用治理脱敏策略后，受限用户在对象列表、详情、NL2SQL、AIP Logic LLM 函数中均无法绕过脱敏。
> 3. **智能助手与构建助手稳定性与安全回归**：
>    - 未显式配置 `GoalProfile` 的新工作空间，在自动模式下无法未经确认直接执行动作；
>    - 配置了 `ip_allow` 的 API Key 经 `/api/qa/v1/mcp` 调用 `object_query` 与动作执行正常放行且配额只扣 1 次；超长 JSON-RPC 批量数组被拦截；
>    - 函数沙箱执行原地扩容循环、超宽格式串、回溯正则均被即时拦截且不阻塞其他请求；
>    - 构建助手正向建模生成托管表后，数据连接页不暴露平台数据库真实主机/端口/用户名；
>    - 尝试删除默认工作空间（`id=1`）被前后端与数据库存储过程同时拒绝。
> 4. **生产拓扑冷启动验证**：以 `RENGU_ENV=prod` + 非特权 `rengu_app` / `rengu_qa_ro` 账号在干净 PostgreSQL 17 实例上完整执行迁移、启动 API 与独立 `unified_worker`，验证智能助手对话、Goal 执行、构建助手后台作业、SSE 实时进度与外部数据源连接全链路无 403/503/超时。
