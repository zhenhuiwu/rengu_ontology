# 精简聚焦多协议连接器（HTTP/REST · MCP · MQ · 知识图谱）与“获取信息 1 → 辅助下一步”链式编排方案

> **文档定位**：按用户明确收敛后的生产级范围，聚焦企业本体最核心、最高价值的 **4 类外部与知识协议**——**`http_rest`、`mcp_client`、`message_queue`、`knowledge_graph`（知识图谱）**，彻底打破当前平台“外部接口只做 HTTP 写回动作、缺乏只读信息获取与跨步骤上下文辅助”的局限，构建轻量化、零重型 ESB 的**多协议连接器与信息链式辅助引擎**。  
> **状态说明**：本轮仅完善定稿技术方案，**未修改任何业务源码，未运行任何测试或构建**。  
> **配套总纲**：[26-11-24-mature-ontology-master-blueprint.md](./26-11-24-mature-ontology-master-blueprint.md)

---

## 1. 现状源码诊断：当前外部调用的两大结构性短板

经核查 `backend/app/modules/integration/`、`backend/app/modules/functions/remote.py` 与 `backend/app/modules/automation/plan.py`：

1. **外部接口被写死为“探活 + 写回动作”二元模型，缺“只读信息获取（`fetch`）”**：
   - `integration/http_endpoints.py:15-16, 40-45` 硬编码 `purpose: Literal["probe", "action"]`：`probe` 仅允许无参数无映射的 `GET`；`action` 强制 `POST/PUT/PATCH` 并必须映射到写回三态回执（`status / receiptId / reason / code`）。
   - 外部系统大量的实时只读查询（库存、报价、物流轨迹、审批状态、MCP 只读工具、外部知识图谱子图查询）**无法作为一等“信息获取能力”登记复用**，也无法直接供 AI 助手、动作表单和流程调用。
2. **协议单一且缺少“获取信息 1 → 辅助下一步”的统一传递机制**：
   - 外部调用几乎仅支持 HTTP JSON 写回；既不能作为 **MCP 客户端**直接纳管外部 MCP 生态，也不支持通过 **Message Queue** 解耦收发，更无法直连企业已有的 **外部知识图谱（Neo4j / NebulaGraph / RDF / GraphRAG）** 获取根因、穿透关联或工艺规则知识来辅助本体决策；
   - 目前仅 `automation/plan.py` 支持有限的 `step.<id>` 传递（且步骤 `kind` 缺少免补偿的一等 `fetch` 节点），动作执行前决策辅助与参数预填、Logic Flow 链式取数、AI 助手外查取证与 Python SDK `ont.fetch()` 均为空白。

---

## 2. 聚焦四协议架构全景：统一底座 + 读/写/发分离 + 五大链式辅助闭环

遵循**精简务实、绝不过度设计**原则，只做最常用、最能打通企业系统与 AI 知识的 **4 大协议**：

```mermaid
flowchart TB
    subgraph P["1. 聚焦四协议传输适配层（Protocol Transport Layer）"]
        P1["http_rest<br/>全方法 GET/POST/PUT/PATCH/DELETE<br/>Path/Query/Header/JSON 模板 · OAuth2/HMAC/Bearer"]
        P2["mcp_client<br/>出站 MCP 客户端 (Streamable HTTP / SSE)<br/>一键发现外部 Tools/Resources 并分类纳管"]
        P3["message_queue<br/>消息队列 (Kafka / RabbitMQ / RocketMQ / Redis Streams)<br/>异步事件/指令发布 · 消费入站 · Request-Reply 取数"]
        P4["knowledge_graph<br/>外部知识图谱 (Neo4j/Cypher · Nebula/nGQL · SPARQL · GraphRAG)<br/>参数化子图/路径/根因检索 · 与本体对象实体对齐"]
        GW["统一出站安全与治理网关<br/>DNS Pinning · CIDR 白名单 · Fernet 密文 · 敏感字段出境脱敏<br/>并发限流 · 熔断降级 · 只读 TTL 短缓存 · 读写分离审计"]
        P1 --> GW
        P2 --> GW
        P3 --> GW
        P4 --> GW
    end

    subgraph C["2. 外部能力四分契约（ExtOperation）"]
        E0["probe 探活<br/>连通性与健康检测"]
        E1["fetch 只读获取信息（核心新增！）<br/>强类型入出参 Schema · 点选 JSONPath/子图提取<br/>短缓存 + 超时降级 · 无写回副作用"]
        E2["action 业务写回动作<br/>严格 Idempotency-Key · 审批策略 · 对账回执"]
        E3["emit 异步消息投递<br/>向 MQ 主题/队列可靠发布事件或指令"]
        GW --> E0
        GW --> E1
        GW --> E2
        GW --> E3
    end

    subgraph CHAIN["3. “获取信息 1 → 辅助下一步”五大业务闭环"]
        U1["① 动作决策辅助与参数预填<br/>打开/审批动作前自动拉取信息1（实时状态/图谱风险）<br/>展示辅助卡 + 自动预填参数/下拉 + 前置校验"]
        U2["② Logic Flow 链式接力<br/>信息1(HTTP/MCP/KG) -> 信息2 -> ML模型/LLM -> 动作提案"]
        U3["③ Saga 自动化一等 fetch 步<br/>免补偿取数节点 -> step.info1 注入分支/审批/动作/MQ投递"]
        U4["④ AI 智能助手外查与图谱融合作答<br/>自动调用 HTTP/MCP/知识图谱获取信息1，融合本体图谱推演"]
        U5["⑤ Python SDK & 对象实时属性<br/>ont.fetch(...) / ont.query_kg(...) 编程编排与按需展示"]
        E1 --> U1
        E1 --> U2
        E1 --> U3
        E1 --> U4
        E1 --> U5
        U1 --> E2
        U2 --> E2
        U3 --> E2
        U3 --> E3
    end
```

---

## 3. 四大协议精细化工程设计（轻量化 · 生产级可用）

### 3.1 `http_rest`：从“单一写回”升级为“全能 HTTP 读写连接器”
- **支持用途**：`probe` + **`fetch`**（`GET` / 只读 `POST` 查询）+ **`action`**（`POST` / `PUT` / `PATCH` / `DELETE`）。
- **核心补齐能力**：
  - **灵活入参映射**：支持路径参数（`/orders/{{input.orderNo}}/status`）、Query 参数、自定义 Header、JSON Body 与 Form-Urlencoded 模板；
  - **现代鉴权体系**：除现有 Bearer/HMAC 外，新增 **API Key（Header/Query）**、**Basic Auth** 与 **OAuth2 Client Credentials**（自动按 `expires_in` 缓存并静默刷新 Access Token，凭据全走 Fernet 密文）；
  - **声明式响应提取（Response Extract）**：支持通过受控 JSONPath（如 `$.data.items[*].{sku,qty}`、`$.result.availableQty`）把外部接口冗长报文裁剪映射为强类型 `outputSchema`；支持分页透传与响应体积上限配置（默认 `1 MiB`，上限 `5 MiB`）；
  - **兼容老系统**：现有 `ext_system` 与 `http_endpoints` 100% 向下兼容，自动视为 `protocol="http_rest"`。

### 3.2 `mcp_client`：出站 MCP 客户端（直连外部 AI/SaaS 工具生态）
- **定位**：平台目前已有**入站 MCP 服务端**（`POST /api/qa/v1/mcp`，供外部 AI 调本体）；新增**出站 MCP 客户端**，让本体平台反过来安全调用外部任何标准 MCP Server（如企业知识库 MCP、钉钉/飞书/企微 MCP、高德/气象/物流 MCP、外部专业算法 Agent MCP）。
- **传输方式**：支持 **Streamable HTTP** 与 **SSE**（生产环境默认禁用不安全的任意本地 `stdio` 命令执行，仅允许受白名单管控的网络 MCP 端点）。
- **三步纳管闭环**：
  1. **注册与工具发现**：填入 MCP Server URL 与认证信息（Bearer / Custom Header / OAuth2），一键执行 `initialize` + `tools/list` + `resources/list`，自动拉取外部工具名称、描述与完整 `inputSchema`；
  2. **读写分类与安全授权**：管理员在勾选要导入的工具时，显式将其归类为 **`fetch`（只读查询工具，可直接被 AI 助手/Logic Flow/动作辅助调用）** 或 **`action`（有副作用写工具，必须挂接本体动作策略与人工审批，严禁绕过审批直写）**；
  3. **统一治理**：每次出站 MCP 调用均经过 DNS Pinning、敏感字段出境拦截、超时/并发控制与审计记录，并将工具原样纳入本体能力目录 `/meta/capabilities`。

### 3.3 `message_queue`：消息队列连接器（异步解耦与事件驱动总线）
- **支持引擎**：统一抽象接口，插件化适配 **Kafka**（`aiokafka`）、**RabbitMQ**（`aio-pika`）、**Redis Streams**（`redis.asyncio`）及 **RocketMQ**（HTTP/gRPC Proxy 或 SDK）。
- **三种业务模式**：
  1. **`emit`（异步可靠发布 — 核心高频）**：动作执行成功、规则命中或 Saga 流程节点触发后，按声明式 Payload 模板向指定 Topic/Exchange/RoutingKey 投递 JSON 消息（携带 `messageKey` 保证分区有序、`idempotencyKey` 幂等键、关联 `traceId` 与 `ontologyId`），采用 **Transactional Outbox** 保证业务落库与发消息不丢不重；
  2. **`ingest`（消费入站驱动本体事件）**：按消费组订阅外部 MQ Topic，经字段映射器自动转化为本体标准入站 `Event`（按 `eventId` 幂等），直接触发本体规则、条件重算与 Saga 自动化流程；
  3. **`fetch`（受控取数辅助）**：支持两种只读读取——① **读取指定 Key/Topic 最新状态快照**（如 Kafka Compacted Topic / Redis Stream 最新状态）；② **短超时 Request-Reply 模式**（携带 `correlationId` 与 `replyTo` 临时队列，超时默认 ≤ 5s，用于内部纯 MQ 架构的实时查询系统，作为下一步决策辅助）。

### 3.4 `knowledge_graph`：外部知识图谱连接器（领域知识推理 + 本体实例融合）
- **为什么需要独立于本体的“知识图谱”协议**：
  - 仁谷本体自身的**实例图谱**强在**结构化实时业务台账、强事务写回、RLS 权限与动作闭环**；
  - 企业往往还在外部图库或 GraphRAG 系统中沉淀了大量**行业经验知识图谱**（如设备故障根因树、标准维修工艺图谱、多层级企业股权/担保穿透图谱、医药/金融合规规则图谱、非结构化文档抽出的实体关系网）。
  - 通过 `knowledge_graph` 连接器，**不必把海量外部知识图谱全量搬进本体表**，而是按需检索推理，将外部图谱知识作为**“信息 1”**实时注入本体业务与 AI 决策的下一步！
- **支持的 4 种图谱方言 / 接入方式（`kgDialect`）**：
  | `kgDialect` | 目标系统 | 典型查询方式 | 轻量化 Python 驱动 |
  |---|---|---|---|
  | `cypher` | **Neo4j / TuGraph / Memgraph** | 参数化只读 Cypher 模板（支持 1–4 跳子图、最短路径、根因链路） | `neo4j` async driver（强制 `READ` 会话） |
  | `ngql` | **NebulaGraph**（国内大规模图库主流） | 参数化 `GO / MATCH / FIND SHORTEST PATH` 只读 nGQL 模板 | `nebula3-python` 线程池封装 |
  | `sparql` | **RDF / Fuseki / Stardog / Virtuoso / 语义网图谱** | 参数化 SPARQL `SELECT / CONSTRUCT` 只读查询 | 复用 `httpx` HTTP SPARQL Endpoint |
  | `graphrag_http` | **GraphRAG / 行业知识图谱检索 API**（如 LightRAG / Microsoft GraphRAG / 自研图谱服务） | 实体邻域检索 / 社区摘要检索 / 路径问答 REST 接口 | 复用 `httpx` + JSONPath 映射 |
- **知识图谱核心能力设计**：
  1. **严防图查询注入（Parameterized Templates Only）**：所有 Cypher / nGQL / SPARQL 操作均通过**预注册命名查询模板 + 绑定参数**执行（例如 `MATCH p=(e:FaultCode {code: $fault_code})-[:CAUSED_BY*1..3]->(r:RootCause)-[:FIXED_BY]->(s:Solution) RETURN ... LIMIT $limit`），严禁将用户自然语言或输入字段直接字符串拼进查询语句！
  2. **强边界与标准化输出图谱结构**：统一限制最大跳数（`maxHops <= 4`）、最大节点/边数（默认 `<= 100`）与查询超时（`<= 5s`）；所有方言查询结果自动规整为统一的轻量结构化输出：
     ```json
     {
       "nodes": [{"id": "...", "label": "RootCause", "name": "轴承润滑不足", "props": {...}}],
       "edges": [{"source": "...", "target": "...", "type": "CAUSED_BY", "weight": 0.85}],
       "paths": [["故障E-402", "CAUSED_BY", "轴承润滑不足", "FIXED_BY", "更换密封圈并补脂"]],
       "records": [{"rootCause": "轴承润滑不足", "solution": "更换密封圈并补脂", "confidence": 0.85}],
       "summary": "命中 3 条历史故障根因路径，最高置信度指向「轴承润滑不足」"
     }
     ```
  3. **与本体对象的“实体对齐（Entity Alignment）”**：连接器操作可声明 `boundObjectTypes` 与对齐键映射（如本体对象 `Equipment.modelCode` ↔ 知识图谱节点 `:EquipmentModel.code`），使本体对象详情页、实例图谱与 AI 助手可以一键按当前业务对象发起外部知识图谱关联探索，实现 **“业务本体实证图 + 领域知识推理图”双图合璧**！

---

## 4. 核心落地：“获取信息 1 → 作为下一步支持与辅助”五大闭环

把 `http_rest`、`mcp_client`、`message_queue`、`knowledge_graph` 的只读能力统一注册为 **`purpose = "fetch"`** 后，在全平台形成 5 条开箱即用的“信息接力辅助”链路：

### 闭环 1：动作执行前“决策辅助卡片 + 参数预填 + 前置校验”（`preFetchEnrichments`）
- **配置**：在动作定义中挂接 1~4 个 `fetch` 操作（可混用 HTTP、MCP 与知识图谱），将目标对象属性（如 `object.supplier_code`、`object.fault_code`）自动映射到外部查询入参；
- **运行效果**：
  - 打开动作弹窗或人工审批抽屉时，**实时拉取信息 1 展示在顶部参考卡**（例如：HTTP 拉取 ERP 实时可用库存 + 知识图谱拉取该供应商的关联股权/风险穿透预警 + MCP 拉取外部信用评级），明确标出 `外部实时参考 · 时间戳`；
  - 将信息 1 字段直接映射为**动作参数默认值**或**确定性下拉候选项**（减少手填错误）；
  - 动作前置校验条件可直接引用 `preFetch.<alias>.*`（如 `preFetch.kgRisk.riskLevel != "CRITICAL"`）；
  - 外部拉取超时时走降级提示，**不粗暴阻塞合法审批**（遵循 `AGENTS.md` 显式状态分层）。

### 闭环 2：Logic Flow（多步智能逻辑流）跨协议信息接力
与函数升级方案的 `WP-FM3`（AIP Logic）完全融通，在低代码步骤编排中串联不同协议：
```mermaid
sequenceDiagram
    participant Caller as 调用方 (AI助手/规则/页面)
    participant Flow as Logic Flow 引擎
    participant HTTP as 外部 HTTP (MES/ERP)
    participant KG as 知识图谱 (Neo4j/GraphRAG)
    participant MCP as 外部 MCP (手册/气象/IM)
    participant ML as 模型中心 (ML/LLM)

    Caller->>Flow: 传入异常对象 (工单/设备 ID)
    Flow->>HTTP: [Step 1 · fetch/http_rest] 拉取设备实时工况与最新报警码
    HTTP-->>Flow: 信息 1: {alarmCode: "E-402", temp: 91.2}
    Flow->>KG: [Step 2 · fetch/knowledge_graph] 用信息 1 的 alarmCode 查故障根因与处置路径
    KG-->>Flow: 信息 2: {rootCauses: [...], requiredParts: ["PART-88"], sop: "..."}
    Flow->>MCP: [Step 3 · fetch/mcp_client] 查外部备件供应商实时交期与标准作业文档
    MCP-->>Flow: 信息 3: {etaHours: 6, docSnippet: "..."}
    Flow->>ML: [Step 4 · call_model] 融合本体记录 + 信息 1/2/3 生成最优维修排程与 ont.edit 提案
    ML-->>Flow: 返回带全链路证据的诊断与待审批动作方案
```
- 后续任意步骤均可通过 `{{steps.<stepId>.data.*}}`（知识图谱还支持 `{{steps.<stepId>.paths}}` / `{{steps.<stepId>.records}}`）引用前序信息，无需手写胶水代码。

### 闭环 3：自动化 Saga 流程一等 `fetch` 与 `emit` 步骤（升级 `automation/plan.py`）
- `automation/plan.py` 的步骤 `kind` 增量扩展 **`fetch`**（只读获取信息，免配逆序补偿，支持 HTTP / MCP / 知识图谱 / MQ-RequestReply）和 **`emit`**（向 MQ 投递消息）；
- 既有 `Binding(source="step", path="step1.records.0.solution")` 零改造直接引用前序获取到的信息 1：
  - 典型流：**事件触发 → `fetch`（HTTP 拿实时数据）→ `fetch`（知识图谱查风险/规则）→ `branch`（条件分流）→ `approval`（带辅助信息卡的人工审批）→ `action`（写回业务系统）→ `emit`（发 Kafka/RabbitMQ 通知下游）**。

### 闭环 4：AI 智能助手自主“外查 + 查图谱 + 融合作答”
- 所有已授权的 `fetch` 操作（HTTP 只读接口、外部 MCP 只读工具、知识图谱命名模板）自动注册到能力目录 `/meta/capabilities` 的 `connectors` 分节，并随当前问题子图动态展开为强类型工具提供给智能助手；
- 在动态 ReAct 循环中，AI 助手可以自主先查本体对象 → 再调 `knowledge_graph` 查领域根因/关联穿透 → 再调 `http_rest`/`mcp_client` 拿实时外部数据 → 融合得出完整有依据的结论并生成待审批动作提案；
- 所有外部查询过程在 `AgentTracePanel` 中清晰展示（标注来源：`本体实证` vs `外部 HTTP 实时` vs `外部知识图谱` vs `外部 MCP`），支持用户对某一步直接点击「纠正这一步」。

### 闭环 5：Python 本体 SDK (`ont.fetch` / `ont.query_kg`) 与对象按需实时属性
- 在 `OntologySdk`（`functions/ontology_sdk.py`）新增简洁原语，与现有 `ont.get_object` / `ont.call_model` / `ont.edit` 无缝混编：
  ```python
  # 1. HTTP/MCP/MQ 统一只读获取信息
  live = ont.fetch("EXT-ERP.get_live_stock", {"sku": obj["sku"]})
  # 2. 知识图谱命名模板参数化检索（支持 Cypher / nGQL / SPARQL / GraphRAG）
  kg = ont.query_kg("KG-FAULT.find_root_cause", {"faultCode": live["alarmCode"], "maxHops": 3})
  # 3. 结合本体 + 外部信息 1 + 图谱知识 2 调模型或输出动作编辑
  ```
- 对象详情页亦可在 `Property.derivation_json` 中直接绑定 `fetch` 操作（如绑定外部 HTTP 实时状态或知识图谱风险摘要，带短 TTL 缓存），无需同步入库即可按需展示。

---

## 5. 数据表、安全治理与前端交互增量设计

### 5.1 数据库增量（合并入总蓝图迁移 `M-4`，全表强 RLS）
1. **扩展 `ext_system`**（100% 向下兼容现有外部系统）：增量增加可空列 `protocol`（枚举 `http_rest` / `mcp_client` / `message_queue` / `knowledge_graph`，默认 `'http_rest'`）、`protocol_config_json`（OAuth2 / MCP 传输 / MQ Broker & VHost / KG 方言与数据库名）、`auth_cipher`（Fernet 密文）、`network_allowlist_json`、`data_boundary`（`internal_only` / `external_cloud`）。
2. **新增 `ext_operation`**：统一纳管该连接器下的 `probe` / `fetch` / `action` / `emit` 操作（保存入出参 Schema、HTTP/MCP/MQ/图查询模板、响应提取规则、`cache_ttl_s`、`timeout_ms`、`fallback_policy`、`bound_object_types`、`ai_usage_hint`），与既有 `http_endpoints` JSON 平滑同步兼容。
3. **新增 `ext_fetch_audit`**：只读外部获取（HTTP/MCP/KG/MQ）独立审计表（记调用方、操作、耗时、是否命中缓存、脱敏状态与 `trace_id`，支持 TTL 分批清理），绝不混入写回对账表 `writeback_call`。

### 5.2 五条核心安全边界
1. **读写硬隔离**：`fetch` 绝不走动作写回/对账状态机；知识图谱强制只读事务/会话 + 命名参数化模板（零拼接防图注入）+ 跳数/节点硬上限；外部 MCP 写工具必须挂接本体动作审批。
2. **统一出站防 SSRF**：四类协议建连前统一执行 DNS Pinning、禁止云元数据/链路本地地址、CIDR 白名单与 `trust_env=False`。
3. **敏感字段出境防护**：对象含 `is_sensitive=True` 属性传入标记为 `external_cloud` 的 HTTP / MCP / 知识图谱时，网关自动脱敏或按治理策略拦截。
4. **防压垮外部系统**：按连接器配置并发上限、熔断器与只读短 TTL 缓存（批量调用自动按入参去重合并）。
5. **证据来源分层与优雅降级**：所有外部获取的信息 1 携带 `evidenceTier`（`external_http` / `external_mcp` / `external_kg` / `external_mq`）与观测时间戳；超时/降级时显式标注未取得，保留已完成本体分析结果。

### 5.3 前端交互升级（沿用 `#1f5fd1` / `#2563EB` 色板与极简交互）
1. **外部系统页（`ExternalSystems.vue`）升级为「连接器与外部系统」**：
   - 新建向导仅展示清晰 **4 张协议卡片**：`HTTP / REST`、`MCP 服务`、`消息队列 (MQ)`、`知识图谱 (KG)`，零多余选项干扰；
   - 详情页接口目录分为 **「信息获取 (`fetch`)」**、**「业务动作 (`action`)」**、**「消息投递 (`emit`)」**、**「健康探测 (`probe`)」**；
   - **MCP 专属体验**：一键「拉取工具列表」勾选导入并标记只读/写入；
   - **HTTP & 知识图谱专属体验**：右侧内嵌「即时试调」——HTTP 点选返回 JSON 节点自动生成提取字段；知识图谱直接以轻量关系路径/节点预览验证查询模板与对齐键。
2. **动作编辑与审批页**：新增「前置信息辅助（Pre-Fetch）」绑定区，审批卡片顶部渲染紧凑的外部实时/图谱参考条。
3. **Saga 画布与 Logic Flow 编排器**：左侧步骤栏新增「获取外部信息 (`fetch`)」与「发送队列消息 (`emit`)」节点，下游节点参数下拉框直接呈现上游步骤已解析出的强类型输出字段。
