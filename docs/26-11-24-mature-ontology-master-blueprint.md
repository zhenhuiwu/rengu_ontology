# 仁谷本体平台：迈向“成熟、真正可用生产级本体”全域升级总蓝图

> **创建日期**：2026-11-24  
> **当前状态**：**全套方案已获用户全量授权（含迁移、改造与真机/前端验收授权）；按用户指示，因当前有其他 AI 正在修改仓库代码，本轮仅完整汇总并定稿全套实施方案，不修改任何前后端源码，不执行测试或迁移。**  
> **适用技术栈**：FastAPI + PostgreSQL 17（`pgvector` / `pg_trgm` / `FORCE RLS` / `LISTEN-NOTIFY`）+ DuckDB + Vue 3 + Ant Design Vue（严格坚持**零新增重型中间件**原则）。

---

## 0. 文档导航矩阵（1 份总蓝图 + 6 份深度专案）

本蓝图将前期逐项深挖的全部 **6 大核心专案** 打通对齐、消除重叠与冲突、拍板全部历史待决项，作为后续分波次施工的唯一总纲：

| 序号 | 专案方向 | 详设文档 | 核心解决什么问题 |
|---:|---|---|---|
| **总纲** | **成熟可用本体全景总蓝图（本文）** | [26-11-24-mature-ontology-master-blueprint.md](./26-11-24-mature-ontology-master-blueprint.md) | 统一决策拍板、6 大支柱全量清单、合并迁移规划、并行协作防冲突与 6 波次总排期 |
| **专案 1** | **严重漏洞、权限边界与生产部署加固** | [26-11-23-security-permission-and-deployment-audit.md](./26-11-23-security-permission-and-deployment-audit.md) | 封堵 28 项 P0/P1/P2 越权/数据泄漏/OOM/沙箱逃逸与 10 大上线即炸的部署暗雷 |
| **专案 2** | **后台底盘与双助手真实体感提速** | [26-11-23-perceived-performance-and-assistants-deep-dive.md](./26-11-23-perceived-performance-and-assistants-deep-dive.md) | 消灭构建保存 15s 空等与 0 流式、AI 蹦字与分流慢、多人并发打爆连接池 |
| **专案 3** | **双助手透明思考过程与精准纠偏循环** | [26-11-23-agent-reasoning-trace-and-steerable-loop-design.md](./26-11-23-agent-reasoning-trace-and-steerable-loop-design.md) | 让 AI 助手与构建助手像专业 Agent 一样实时展示思考、历史永久可回看、支持单步「纠正这一步」 |
| **专案 4** | **Palantir 级函数引擎与多模型集成中心** | [26-11-23-functions-and-model-integration-palantir-upgrade-plan.md](./26-11-23-functions-and-model-integration-palantir-upgrade-plan.md) | 打破 2 模型槽位与 `.env` 黑盒：Model Hub + 异构模型适配 + 模型即函数 + 多步 AIP Logic + 派生属性 + Evals |
| **专案 5** | **精简四协议连接器与信息获取链式辅助** | [26-11-24-multi-protocol-connectors-and-chained-context-plan.md](./26-11-24-multi-protocol-connectors-and-chained-context-plan.md) | 突破仅 HTTP 与仅写回动作局限：聚焦 `http_rest` / `mcp_client` / `message_queue` / `knowledge_graph`（知识图谱）+ `fetch` 只读获取 + 5 大“信息 1 辅助下一步”闭环 |
| **专案 6** | **Apache IoTDB 时序库与字段值动态索引指针关系** | [26-11-24-iotdb-timeseries-and-dynamic-index-pointer-plan.md](./26-11-24-iotdb-timeseries-and-dynamic-index-pointer-plan.md) | 原生接入 IoTDB（树/表双模型、不搬库镜像），支持 MySQL/达梦字段值动态指向 ES 索引名或 IoTDB 设备/测点路径的跨源关系与时序属性 |
| **专案 7** | **指标体系可视化：指标树 · 指标网络 · 指标容器关联** | [26-11-24-metric-tree-network-and-container-viz-plan.md](./26-11-24-metric-tree-network-and-container-viz-plan.md) | 突破仅表格/统计图展示局限：建立指标关系与指标容器模型，支持树状拆解、网络因果/制约、容器↔容器级联关联图与 AI 指标体系推荐落地 |
| **专案 8** | **AI 准度/速度总纲与全站 UI/UX 深度重构** | [26-11-23-platform-optimization-plan.md](./26-11-23-platform-optimization-plan.md) | 双主题设计系统净化、`Ctrl+K` 命令面板、双助手精雕、图谱/Saga 画布重塑、全站减噪与零断层交互 |

---

## 1. 全量授权后的架构拍板清单（消除此前全部“待确认项”）

基于用户“**全部授权，要一个成熟、真正可以用的本体**”的明确目标，将此前 6 份文档中的待确认问题全部拍板定案：

| 编号 | 原待决事项 | 正式拍板方案 |
|---|---|---|
| **DEC-01** | **施工总优先级** | **安全稳底盘 → 性能与思考透明 → 模型/多协议/函数能力质变 → 全站 UI 精雕 → 真机端到端验收**，严禁“带洞上线”或“越跑越快把漏洞放大”。 |
| **DEC-02** | **工作空间角色与 API Key 权限一致性（P-02）** | 建立唯一真源 `effective_workspace_permissions()`：浏览器会话、功能鉴权与 API Key 签发/运行严格对齐，**任何用户绑定的 API Key 权限绝不允许高于其本人浏览器权限**；所有成员权限遵循“按交集收敛”。 |
| **DEC-03** | **生产安全基线默认行为（S-01 / P-01 / S-06）** | `RENGU_ENV=prod` 时强制要求独立 `RENGU_DS_SECRET_KEY`（禁内置种子）、默认启用数据治理与行级默认拒绝、关闭 `/docs`；默认工作空间（`is_default=True`）在接口与 DB 存储过程双重禁删，`:delete` 恢复软删除冷静期、不抹除审计日志。 |
| **DEC-04** | **数据库增量迁移授权** | 按仓库既有单头线性 Alembic + `FORCE ROW LEVEL SECURITY` 规范，分阶段提交增量迁移（待并行 AI 代码合流后基于最新 `alembic head` 生成，严禁产生多头分支）。 |
| **DEC-05** | **AI 助手交互与透明思考平衡** | 严格守住 `AGENTS.md` “回答优先 + 审批/自动模式 + 证据独立查看”红线：运行中实时流式展开思考与工具步；完成后自动收起为回答上方 1 行极简胶囊（可原地展开或滑出独立详情抽屉），每步均带「纠正这一步」。 |
| **DEC-06** | **模型中心与多协议的架构融合** | **Model Hub（模型中心）**专注 AI/ML/向量/重排/求解器推理资产，**Connector Hub（连接器中心）**精简聚焦企业最核心的 **4 类协议**——**`http_rest`、`mcp_client`、`message_queue`、`knowledge_graph`（知识图谱）**（不做冗余协议堆砌）；两者共享同一套底层安全出站网关（DNS Pinning / CIDR 白名单 / Fernet 密文 / 敏感字段出境防护 / 熔断降级），并在 **Logic Flow、Python SDK (`ont.call_model` / `ont.fetch` / `ont.query_kg`)、Saga、动作辅助与 AI 助手** 中统一编排。 |
| **DEC-07** | **前端 `?variant=` 结构对比原型（WP-U6）** | 按 `C:/Users/15827/.codex/skills/prototype/UI.md`（Sub-shape A），对信息密度最高的 3 个页面（`OntologyOverview` 本体图谱、`QaUnifiedWorkbench` 智能助手、`Actions / Workshop` 动作与操作台）提供开发态 `?variant=` 对比收敛，生产包 0 字节残留；全站严守浅色 `#1f5fd1` 与海军蓝 `#2563EB`/`#212D4B`/`#19233C` 色板。 |
| **DEC-08** | **测试与验收范围** | 已获全量测试与真机验收授权；每个波次落地后均须执行 **后端 pytest 回归 + 前端 TypeScript/Build 检查 + 真实浏览器前端界面全链路验收**，绝不绕过前端仅跑后端测试代替验收。 |

---

## 2. “成熟可用本体平台”六大能力支柱全景

```mermaid
flowchart TB
    subgraph P1["支柱 1 · 安全、权限与生产部署零暗雷（28项）"]
        A1["密码学与认证: 禁prod内置种子 · 恢复登录限流 · 先验密后加锁"]
        A2["越权封堵: 密钥归属与角色单一真源 · NL2SQL行过滤+脱敏 · 默认空间禁删"]
        A3["AI与沙箱安全: Goal安全默认 · MCP批限流/去内转403 · 沙箱防OOM/ReDoS · SSRF"]
        A4["生产部署: proxy-headers · API/Worker真解耦 · compose必启worker · PG17统一"]
    end

    subgraph P2["支柱 2 · 后台与双助手真实体感提速（20项）"]
        B1["连接池零阻塞: LLM期0占DB连接 · 去NullPool · 61处to_regclass缓存 · 异步记账"]
        B2["双助手秒级响应: 构建0ms唤醒+连续步进+真流式 · 80ms增量SSE · 分流fast模型"]
        B3["缓存与联邦: /meta/capabilities L1/L2缓存 · DuckDB去GIL · 全局聚合搜索"]
    end

    subgraph P3["支柱 3 · 透明思考过程与精准纠偏闭环"]
        C1["AgentTrace v1: 捕获reasoning_content/<think>与工具前推理 · 中文业务入参翻译"]
        C2["动态ReAct循环: 打破机械2轮/10轮黑盒 · 反思自愈透明展示 · 历史永久可回看"]
        C3["精准纠偏: 单步「纠正这一步」锚点回传 · 纠偏后一键沉淀同义词/认证问答"]
    end

    subgraph P4["支柱 4 · Palantir级模型中心与函数引擎"]
        D1["Model Hub: 5类模型注册(多LLM/VLM/Embedding/Rerank/ML/异步算力) + 协议适配器"]
        D2["模型即函数: 一键绑定特征映射 · ont.call_model/batch · PG17 pgvector语义检索"]
        D3["Logic Flow & 算力: 多步工具编排 · sandbox_py科学计算隔离 · 派生属性 · AIP Evals"]
    end

    subgraph P5["支柱 5 · 四协议连接器、IoTDB时序与动态索引指针"]
        E1["聚焦4协议: http_rest · mcp_client(出站) · message_queue · knowledge_graph(知识图谱)"]
        E2["读写发分离: 一等 fetch 只读取数 + emit 异步发消息 + 动作决策辅助/Saga/Logic Flow 链式接力"]
        E3["时序与动态指针: Apache IoTDB(树/表双模型)原生查询 · MySQL/达梦列值动态指向ES索引/IoTDB路径关系"]
    end

    subgraph P6["支柱 6 · 设计系统净化、多态指标可视化与全站UI精雕"]
        F1["视觉统一: 双主题语义令牌 · ECharts双主题引擎 · 全站去331 Alert与冗余说明"]
        F2["多态可视化(新增): 指标树 · 指标因果/制约网络 · 指标容器↔容器级联图 · AI指标体系推荐落地"]
        F3["高效壳层与零断层: Ctrl+K命令面板 · SideNav折叠 · 表单commitPending · Vite分包 · usePolling"]
    end

    P1 --> P2 --> P3
    P3 --> P4 --> P5 --> P6
```

---

## 3. 全量工作包总台账（覆盖全部 6 大支柱，逐项可追踪）

### 3.1 支柱一：安全、权限与生产部署加固（28 项，详见专案 1）
- **P0 阻断级（8 项）**：
  - `S-01`：`prod` 启动强制校验 `RENGU_DS_SECRET_KEY`（禁 `_DEV_SEED`）+ 离线密钥轮换 CLI；
  - `S-02`：`POST /api-keys/{id}:rotate` 校验用户密钥归属本人；
  - `S-03`：`qa/chain.py` 全部候选值/样例/名称扫描注入 `user.row_filters` + 脱敏过滤 + 硬 `LIMIT` + `pg_trgm`；
  - `S-04`：恢复登录/改密持久限流 + 移除 `FOR UPDATE` 持锁跑 60 万轮 PBKDF2；
  - `S-05`：`Dockerfile` 增 `--proxy-headers --forwarded-allow-ips` + HTTPS Cookie Secure / Origin 基线；
  - `S-06`：默认工作空间（`is_default=True`）应用层与存储过程双重禁删，`:delete` 改为软删除保审计；
  - `S-07`：新增 `RENGU_API_BACKGROUND_LOOPS_ENABLED` 拆分 API 内嵌 5 循环，`compose.yaml` 默认必启 `worker`；
  - `P-01`：`prod` 环境默认启用数据治理策略与行级默认拒绝（并暴露自检告警）。
- **P1 高危级（14 项）**：
  - 智能助手：`A-01`（未配 `GoalProfile` 仅开放只读与审批模式）、`A-02`（MCP 批处理上限 10 + 逐项扣配额 + 废除 `ASGITransport` 内转发修复 IP 白名单 403）、`A-03`（函数 AST 沙箱原地扩容/f-string/replace 防 OOM + 防回溯 ReDoS）、`A-04`（`ont.call_function` 校验白名单与共享查询预算 + `llm` 函数外发治理与 `<think>` 兼容）、`A-05`（公开嵌入 `/api/agent/v1/*` 限流 + `governance_user` 绑定）、`A-06`（模型检测 SSRF 防护与 `trust_env=False`）、`A-07`（SSE 跨进程唤醒与移除手动关 `SessionDep`）；
  - 构建助手：`B-01`（`DS-MANAGED-{oid}` 标 `internal=True` 并脱敏主库连接信息）、`B-02`（`browser_import` 历史隔离为 `<imported_reference_notes>` + 结构化交接）、`B-03`（托管表唯一索引名加 MD5 哈希防 52 字符截断冲突 + 权限核查 CLI）；
  - 权限与连接：`P-02`（浏览器与 API Key 角色权限单一真源）、`P-03`（API Key 列表/详情/改/吊销按归属隔离）、`P-04`（多租户边界声明/按需隔离）、`D-01/D-02`（生产只读库检测、外部主机白名单与 MySQL 域名 TLS 校验支持）。
- **P2 合规运维级（6 项）**：`D-03`（云 RDS 扩展/角色幂等初始化与 PG17 统一）、`D-04`（`prod` 关 `/docs` + 非 root 容器 + 迁移独立执行）、`D-05`（`sql_guard` 禁 `WITH RECURSIVE` 与限 JOIN 数）、`D-06`（Nginx 安全响应头与边缘限流）、`D-07`（服务账号吊销补 `roles:manage`）。

### 3.2 支柱二：后台真实体感与双助手极致提速（20 项，详见专案 2）
- **构建助手（`BA-1` ~ `BA-7`）**：0ms 唤醒 + 同 Job 连续推进多步 + 合并发版 + 去前端 3s 盲轮询（保存 12 步从 18–35s → **1.5–3s**）；`auto_ontology/llm.py` + `channel="build"` 接通真流式 + 修 `useAssistantQueue` 重复全量重拉；对话三段式短事务释放长行锁；只读构建工具并发 + 压缩 `search_authoring` 38 条 SQL + 外部刷新 3s 超时隔离；消除编辑二次整包重吐与确定性格式自愈；Prompt 按需瘦身与 `fast_model` 分级；`verify_saved` 并发化 + QA 交接即自动入队起跑。
- **AI 助手（`QA-1` ~ `QA-7`）**：表级租约替代长事务锁实现 **LLM 期 0 占 DB 连接** + `qa_readonly` 懒获取；内存/NOTIFY 80ms 增量 SSE（淘汰 400ms 写库 + 350ms 查库，DB 读降 95%）；`classify()` 切 `fast_model` 关思考链 + 扩 0ms 快路由 + 并行主键探针；4 次串行 Embedding 合并为 1 次 + PG17 `pgvector` 持久化检索 + 纯数字单号/ES 实体锚定；动态工具裁剪（18→4~7）+ 只读工具并发 + Prefix Cache 对齐 + Evidence Ledger 压缩；Goal 只读连续推进 + 流式总结；高置信认证问答/唯一单号直查快路径 + 思考预算开关。
- **后台底盘（`BE-1` ~ `BE-6`）**：`/meta/capabilities` 与全图 L1/L2 缓存；`get_aux_engine()` 消灭热路径 `NullPool` + `schema_probe.py` 缓存 61 处 `to_regclass` + `ApiKeyCalls` 异步批写 + `model_settings` 30s 缓存；全局聚合搜索 `GET /api/qa/v1/search/global`；DuckDB 去事件循环/GIL 阻塞 + 外部镜像批扩容；API/Worker 彻底解耦 + PG `LISTEN/NOTIFY`；全链路 `trace_id` + 耗时观测 + 日志表 TTL 保洁。

### 3.3 支柱三：双助手透明思考过程、动态循环与精准纠偏（详见专案 3）
- **四轨分离实时协议**：`trace_step`（结构化步骤卡）/ `reasoning_delta`（真实思考流）/ `answer_delta`（纯净正文流）/ `snapshot`（状态跃迁快照）；
- **双助手真实思考捕获**：同步解析 `delta.reasoning_content` 与跨 chunk `<think>...</think>`，并**保留非推理模型调用工具前的中文推理说明**（删除原擦除逻辑）；
- **中文业务入参翻译 + 脱敏管线**：`trace_formatter.py` 将内部编码/英文列名自动翻译为中文业务条件，同时强制过滤密钥与遵循 RLS 脱敏；
- **打破机械轮次**：AI 助手解除“第 1 轮批查第 2 轮必答”硬限制，升级为证据驱动动态 ReAct 循环（`chain.py` SQL 修正升至 2 次并透明记录 `reflection`）；构建助手转为 5 阶段透明建模 Agent；
- **历史永久可回看 + 单步「纠正这一步」**：AI 助手落入 `QaTurn.snapshot["answer"]["agentTrace"]`，构建助手落入 `ontology_build_message.trace`；共享组件 `AgentTracePanel.vue` 完成态自动收起为 1 行极简胶囊，展开或进抽屉可对任意一步点击「纠正这一步」，回传 `correctionContext` 锚点精准重查/重规划，并可一键沉淀为同义词或认证问答。

### 3.4 支柱四：Palantir 级模型中心与函数引擎（`WP-FM1` ~ `WP-FM6`，详见专案 4）
- **`WP-FM1` 统一模型注册中心（Model Hub）+ 协议适配器**：可视化纳管 5 类模型（`llm`/`embedding`/`rerank`/`ml_sync`/`compute_async`），平台共享+本体私有双层隔离；内置 `openai_chat`、`anthropic_messages`、`ollama_chat`、`kserve_v2`、`rest_mapped`（通用声明式 JSON 映射，彻底打破 `{revision, output}` 和 `64 KiB` 锁死）、`rengu_envelope_v1`、`rengu_job_v1`；带 Fernet 密文、DNS Pinning、数据出境脱敏（`internal_only` vs `external_cloud`）、自动降级链与默认路由别名（向下兼容 `model:qa`/`model:ontology`）；
- **`WP-FM2` 模型即函数 & `OntologySdk` 增强**：模型一键生成带对象特征自动映射的强类型函数；Python SDK 新增 `ont.call_model()`、`ont.call_model_batch()` 与基于 PG17 `pgvector` 的 `ont.semantic_search()`；新增 `ObjectRef` / `ObjectSetRef` 一等入参；
- **`WP-FM3` AIP Logic 多步编排**：`llm` 函数支持自由选模型/多模态/降级，并升级可视化+JSON 双态 `logic_flow`（串联 Query / Semantic Search / Fetch / Call Model / Use LLM with Tools / Branch & Loop / Propose Action，接入 `AgentTrace v1`）；
- **`WP-FM4` 轻量隔离算力层（`sandbox_py`）**：保留毫秒级 AST 沙箱 + 可选独立 Worker/Sidecar 隔离开放 `numpy / pandas / scipy / ortools / scikit-learn / onnxruntime`，所有 `ont.*` 经受控回连 RPC 强制走 RLS 与脱敏；
- **`WP-FM5` 全链路消费与 AI 强类型发现**：对象支持 `Function-Backed Derived Properties`（按需批量缓存 + 物化表）；动作页可视化绑定 `ont.edit` 函数并支持 Before/After Dry-Run 差异预览；函数补齐显式 `boundObjectTypes`/`capabilityKind`/`executionProfile`/`aiUsageHint`，智能助手动态展开 Top-K 强类型专用工具并打通问答模式异步长算力进度；
- **`WP-FM6` 轻量 AIP Evals & 前端工作台**：Golden 测试集 + 自动断言/LLM 裁判 + 多模型同题横向对比（准确率/Schema 合规率/P95 延迟/Token 成本）；新建「模型中心」页与一体化函数调试评测台。

### 3.5 支柱五：聚焦四协议外部连接器与“获取信息 1 → 辅助下一步”链式编排（`WP-MC1` ~ `WP-MC4`，详见专案 5）
- **`WP-MC1` 聚焦四协议传输底座**：专注落地 4 类最实用核心协议——**`http_rest`**（全方法 + Path/Query/Header/JSON 模板 + OAuth2/HMAC/Bearer + 点选 JSONPath 提取）、**`mcp_client`**（出站 Streamable HTTP/SSE 客户端，一键拉取外部 MCP Server 工具并按只读/写入分类纳管）、**`message_queue`**（Kafka / RabbitMQ / RocketMQ / Redis Streams 的 `emit` 发布、消费入站与受控 Request-Reply）、**`knowledge_graph`**（参数化只读 Cypher / nGQL / SPARQL / GraphRAG 检索、标准化节点/边/路径输出与本体对象实体对齐），四类协议共享统一出站安全治理网关；
- **`WP-MC2` 外部接口四分法（`probe` / `fetch` / `action` / `emit`）**：将只读信息获取 `fetch` 提升为与 `action` 并列的一等资产，支持声明式入参模板、点选响应提取、只读短缓存、独立只读审计（不污染写回对账队列）与失败降级策略；
- **`WP-MC3` 五大“获取信息 1 → 辅助下一步”全链路闭环**：
  1. **动作执行前决策辅助与参数预填（`preFetchEnrichments`）**：审批/填写动作前自动拉取外部实时状态或知识图谱风险穿透作为决策辅助卡片，预填参数默认值/动态下拉选项，并参与前置条件拦截；
  2. **Logic Flow 链式接力**：`fetch 信息 1 (HTTP/MCP/KG) → fetch 信息 2 → ML 预测 / LLM 研判 → ont.edit 动作提案`；
  3. **Saga 自动化一等 `fetch` 与 `emit` 步骤**：`automation/plan.py` 新增免补偿 `fetch` 节点与 `emit` 发消息节点，后续分支、审批卡片和写回动作直接引用 `step.<fetchId>.*`；
  4. **AI 智能助手外查与知识图谱融合作答**：已授权的 HTTP `fetch`、外部 MCP 只读工具与知识图谱模板自动进入能力目录，AI 自主“先查实时外部信息与知识图谱根因 → 再融合本体图谱推理与提案”，结果显式分层标注来源；
  5. **Python SDK `ont.fetch()` / `ont.query_kg()` & 对象按需外部属性**：支持编程混合编排及对象详情按需展示实时/图谱信息；
- **`WP-MC4` 前端四协议连接器工作台**：升级 `ExternalSystems.vue` 为 4 协议清晰卡片向导 + `fetch/action/emit/probe` 分组目录 + 出站 MCP 工具勾选导入 + HTTP 点选提取 / 知识图谱路径即时试调。
- **`WP-TS1` Apache IoTDB 原生接入与时序属性（详见专案 6）**：新增 `DsType.iotdb`（兼容树模型与 2.0 表模型，REST v2 + 可选 Native RPC，绝不搬库镜像），支持 `latest` / `aggregate` / `downsample` / `raw_points` 原生下推、对象一等时序属性（TSP）与 `ont.query_timeseries()` / AI `query_timeseries` 工具；
- **`WP-TS2` MySQL/达梦“列值存索引/路径”动态指针绑定与关系（详见专案 6）**：受控绑定新增 `binding_mode="dynamic_template"`（1 个模板对象覆盖同类多索引/多设备路径）；`LinkType` 新增 `link_mode="dynamic_pointer"`（支持源对象列值动态路由至 ES 索引名/索引模板或 IoTDB 设备/测点路径，可叠加行内过滤键与 1 对多映射表）；运行时执行两阶段安全路由（主对象 RLS 提取指针 → 白名单正则双检 + 扇出熔断 → 并发下推 ES `_msearch` / IoTDB），支持正反向遍历与 AI 助手自动发现。

### 3.6 支柱六：全站视觉设计与前端交互零断层重构（`WP-U1` ~ `WP-U6`，详见专案 6）
- **`WP-U1` 设计系统净化**：统一浅色 `#1f5fd1` 与海军蓝 `#2563EB`/`#212D4B`/`#19233C` 语义令牌，消灭硬编码色值脱节、`<12px` 微缩字，统一聊天全路径 `13px` 正文与 `EChart.vue` 双主题引擎；
- **`WP-U2` 高效导航与视口预算**：顶栏精简为 4 组锚点 + 全局 `Ctrl+K` 语义命令面板（对接 `GET /api/qa/v1/search/global`）+ `SideNav` 一键折叠为 `56px` 图标条 + `BuildAssistant` 真停靠挤压与拖拽调宽；
- **`WP-U3` 双助手体验精雕**：7 个堆叠 Alert 收敛为 1 条 `36px` 聚合状态条；审批/自动模式高辨识胶囊；`QaComposer` 补 `@` 提及对象/指标/函数与停止生成按钮；`QaReplyText` 代码块/表格一键复制；清理演示硬编码；
- **`WP-U4` 图谱与画布重塑**：`GraphCanvas` 缩放指示/快捷键/小地图、`OntologyOverview` 单行工具栏与主次检视器、`AutomationCanvas` 补齐 `succeeded`/`running` 视觉语义与主/补偿泳道、`InstanceGraphWorkspace` 右键菜单与 PNG 导出；
- **`WP-U5` 全站减噪与容器收敛**：落地“四级反馈降噪准则”清减 331 处冗余 Alert 与 126 处废话说明；表单收敛至 `FormModal`，新增 `DetailDrawer` 标准详情抽屉；精修 `Actions`、`WorkshopWorkspace`（上下文勾选操作条）、`Workspaces`；
- **`WP-U6` 零断层表单、性能与原型收敛**：推广 `commitPending()` 主按钮自动归并草稿输入，补齐动作弹窗枚举/日期/对象选择器；Vite `manualChunks` 拆包、`usePolling.ts` 切后台暂停、骨架屏、`BuildAssistant` 去 `deep:true` 卡顿；3 个复杂工作区 `?variant=` 结构对比与 `src/mock/` 懒加载剥离。
- **`WP-MV1 ~ MV3` 指标树 · 指标网络 · 指标容器级联可视化（详见专案 7）**：新增 `MetricContainer` / `MetricRelation` / `MetricContainerLink` 元模型与批量并发求值（无权指标保留结构标 `denied`）；基于既有 `@antv/x6` 实现统一双主题组件 `MetricGraphCanvas.vue`（支持指标拆解树、因果/制约网络上下游高亮、宏观容器关联图 + 点击连线看跨容器指标桥 + 双击原地展开，且任意指标直通 `MetricDrillDrawer` 下钻对象与执行动作）；接入「构建 → 指标体系画布」、Workshop 全宽画布卡及 AI 助手交互式「指标体系推荐 → 一键交构建助手创建」。

---

## 4. 数据库增量迁移统一规划（单头线性 · 零多头冲突）

> **并行协作约定**：由于当前有其他 AI 正在修改代码，下列迁移均在**施工启动时基于届时最新 `alembic heads` 顺延编号**，并全部执行 `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY` + `ontology_scope` 策略（平台共享表除外）。

| 规划迁移批次 | 对应支柱 | 新增/变更内容 | 兼容性与回滚保障 |
|---|---|---|---|
| **M-1（安全与底盘）** | 支柱 1 | 更新 `rengu_purge_workspace()` 增加 `is_default` 强制禁删；更新 `rengu_provision_managed_table()` 唯一索引名加 MD5 哈希防截断冲突 | 纯函数体 `CREATE OR REPLACE`，零锁表、100% 向下兼容 |
| **M-2（向量与轨迹）** | 支柱 2、3 | 新建 `qa_semantic_embedding`（PG17 `pgvector` HNSW 索引 + RLS）；为 `ontology_build_message` 增可空 JSONB 列 `trace`，为 `assistant_message_progress` 增可空 JSONB 列 `detail` | 纯新增表与可空列，不影响旧消息与旧队列 |
| **M-3（模型中心与函数）** | 支柱 4 | 新建 `ml_model_endpoint`（平台/本体双层可见）、`ml_model_route`（兼容 `qa`/`ontology` 槽位）、`object_embedding`（`pgvector`）、`object_derived_value`、`fn_eval_case`、`fn_eval_run`；为 `property` 增可空 `derivation_json` | 老模型配置 `platform_setting` 与历史 `FnVersion` 快照自动兼容 |
| **M-4（四协议连接器）** | 支柱 5 | 为 `ext_system` 增可空列 `protocol`（`http_rest`/`mcp_client`/`message_queue`/`knowledge_graph`，默认 `'http_rest'`）、`protocol_config_json`、`auth_cipher`、`network_allowlist_json`、`data_boundary`；新建 `ext_operation`（支持 `probe`/`fetch`/`action`/`emit`）与 `ext_fetch_audit` | 现有 `http_endpoints` JSON 自动映射到新结构，零破坏老动作 |
| **M-5（IoTDB 与动态指针）** | 支柱 5 | `datasource` 新增 `iotdb` 枚举与可空 `tsdb_config_json`；`external_read_binding` 增 `binding_mode` 与 `template_spec_json`；`link_type` 增 `link_mode` 与 `pointer_spec_json`；`property` 增 `timeseries_spec_json` | 老数据源、静态绑定与值连接关系默认保持原行为，100% 向下兼容 |
| **M-6（指标关系与容器）** | 支柱 6 | 新建 `metric_container`、`metric_container_item`、`metric_relation`、`metric_container_link`（全表 FORCE RLS） | 既有 `metric` 表零破坏，自动兼容老口径与 `METRIC(...)` 公式依赖提取 |

---

## 5. 与并行开发的防冲突策略 & 六波次施工总路线图

等当前另一个 AI 完成代码修改、工作树稳定并经你发出施工指令后，按以下 **6 个边界清晰、每波均可独立编译验收的波次** 推进：

| 波次 | 目标定位 | 纳入核心项 | 涉及主要目录 | 预计周期 |
|---|---|---|---|---|
| **Wave 0** | **基线对齐 + 安全/权限/部署清零** | 先 `git pull`/合流对齐并行 AI 改动与 `alembic heads`；落地全部 P0/P1 安全与部署修复（`S-01`~`S-07`、`P-01`~`P-03`、`A-01`~`A-07`、`B-01`~`B-03`、`D-01`~`D-07`）+ 迁移 `M-1` | `backend/app/{core,common,main.py}`、`modules/{admin,data,qa,functions,ontology,agent}`、`Dockerfile`、`exports/` | 1–1.5 周 |
| **Wave 1** | **后台稳底盘 + 双助手体感起飞** | `BE-1/2/3/4/5`（两级缓存/去 `NullPool`/`to_regclass`/异步记账/全局搜索/DuckDB/NOTIFY）+ `BA-1~7`（构建 0ms 唤醒/连续步进/真流式/并发工具/交接即起跑）+ `QA-1~7`（LLM 0 占连接/80ms 增量 SSE/分流提速/工具并发/`pgvector` 持久化）+ 迁移 `M-2` | `backend/app/modules/{static,qa,auto_ontology,ontology_algebra,data}`、`frontend/src/{api,composables,components/BuildAssistant.vue}` | 1.5–2 周 |
| **Wave 2** | **AI 思考透明化 + 动态循环 + 精准纠偏** | `trace_formatter.py`、`AgentTrace v1`、四轨 SSE、解除机械 2 轮模板、双助手持久化轨迹、共享组件 `AgentTracePanel.vue` 与单步「纠正这一步」闭环 | `backend/app/modules/{qa,auto_ontology}`、`frontend/src/components/AgentTracePanel.vue`、`pages/qa/components/*` | 1–1.5 周 |
| **Wave 3** | **Palantir 级模型中心 + 函数引擎质变** | 迁移 `M-3`；`WP-FM1~6`（Model Hub + 适配器 + 模型即函数 + `ont.call_model`/`semantic_search` + 多步 Logic Flow + `sandbox_py` 隔离算力 + 对象派生属性 + 函数动作 Dry-Run + AI 强类型工具展开 + 轻量 AIP Evals）+ 前端「模型中心」与函数调试评测台 | `backend/app/modules/{models,functions,static,qa,auto_ontology}`、`frontend/src/pages/{admin/ModelHub.vue,functions/*}` | 2–2.5 周 |
| **Wave 4** | **四协议连接器 + IoTDB 时序与动态索引指针** | 迁移 `M-4` + `M-5`；`WP-MC1~4`（`http_rest`/`mcp_client`/`message_queue`/`knowledge_graph` + 一等 `fetch`/`emit` + 动作辅助预填 + Saga/Logic Flow/AI 链式闭环）+ `WP-TS1~2`（IoTDB 树/表双模型原生查询、时序属性 TSP、MySQL/达梦列值动态指向 ES 索引/IoTDB 路径关系） | `backend/app/modules/{integration,automation,action,data,static,functions,qa}`、`frontend/src/pages/{data/*,ontology/*,objects/*,ops/Actions.vue}` | 2–2.5 周 |
| **Wave 5** | **全站 UI/UX 精雕 + 多态指标体系可视化 + 全链路验收** | 迁移 `M-6`；`WP-MV1~3`（指标树/网络/容器关联图、跨容器桥接透视、Workshop 全宽卡与 AI 指标体系推荐一键采纳）+ `WP-U1~6`（双主题令牌净化、`Ctrl+K` 命令面板、`SideNav` 折叠、Alert 减噪、零断层表单、Vite 分包/`usePolling`/骨架屏、3 个核心页 `?variant=` 收敛）+ 8 大门禁真机验收 | `backend/app/modules/{static,qa}`、`frontend/src/{theme.ts,layouts/*,components/*,pages/*}`、`frontend/vite.config.ts` | 2–2.5 周 |

---

## 6. “成熟、真正可用本体”的 8 大上线验收门禁（全部须经真实前端闭环核验）

1. **安全与部署门禁**：`RENGU_ENV=prod` + 非特权 DB 账号 + HTTPS Nginx 反代冷启动零 403/503；内置密钥拒绝启动、登录限流生效、API Key 无法跨账号轮换/提权、受限角色在 NL2SQL/LLM 函数/外部连接器中零越权泄漏、默认空间无法删除、沙箱 OOM/ReDoS 被秒级拦截。
2. **并发与体感性能门禁**：构建助手 12 步方案保存 `<= 3s` 且 1.5–2.5s 见流式首字；AI 助手普通问数首字 `<= 2s` 且 80ms 丝滑打字机流；5–15 并发对话期间前台表格/总览页响应 `< 50ms`、数据库连接池无耗尽。
3. **透明思考与精准纠偏门禁**：AI 助手与构建助手运行中均实时展示模型真实推理与中文入参工具卡片；完成后自动收起为 1 行胶囊不打扰正文；刷新页面历史轨迹仍在；复杂问题能自主完成“初查 0 行 → 抽样反思 → 重查修正”；点击任意步骤「纠正这一步」能精准改动口径/表源并成功重算。
4. **多模型集成与函数引擎门禁**：在「模型中心」3 分钟可视化接入多 LLM + Embedding + 标准 REST/KServe ML 推理服务，敏感字段向云模型自动脱敏；一键生成对象特征映射函数；Logic Flow 多步编排 + `ont.call_model()` + `ont.semantic_search()` + 对象派生属性 + Evals 多模型 A/B 对比全链路跑通。
5. **四协议连接器、IoTDB 时序与动态指针门禁**：分别配通 `http_rest` 只读 `fetch`、出站 `mcp_client` 工具导入、`message_queue` 消息投递/读取、`knowledge_graph`（参数化图查询 + 实体对齐）以及 **Apache IoTDB（树/表模型）**；验证在 MySQL/达梦主对象字段值分别存 ES 索引名和 IoTDB 设备路径时，能通过动态指针关系与时序属性实时路由查出对应日志与降采样曲线，受限角色按主对象 RLS 天然隔离；在动作审批、Saga、Logic Flow 与 AI 助手中跑通全链路融合决策与分层证据展示。
6. **双助手构建-问数零断点门禁**：AI 助手发现工程缺口 → 一键交接构建助手自动起跑流式补齐（含托管表/函数/模型/连接器）→ 极速保存 → 自动返回原问题得出实证结论。
7. **视觉、多态指标可视化与零断层交互门禁**：浅色（`#1f5fd1`）与海军蓝（`#2563EB`/`#212D4B`/`#19233C`）双主题下 0 硬编码色值错位、ECharts/X6/Saga 清晰可读；实测**指标树拆解、指标网络上下游高亮、指标容器↔容器级联图（含跨容器指标桥透视、原地展开与下钻处置）**及 AI 指标体系推荐一键采纳在聊天流/Workshop/构建画布畅通运行；`1280×800` 与 `1440×900` 顶栏不折行、`Ctrl+K` 全域秒搜、聊天首屏无堆叠 Alert、所有主按钮自动归并草稿且枚举/对象均为确定性控件。
8. **工程交付洁净门禁**：后端 `pytest` 全绿、Alembic 单头干净可重复升降级、前端 `vue-tsc` + `vite build` 零错误且生产包不含离线 Mock 体积、浏览器全流程走查零 Console Error / 未捕获异常。
