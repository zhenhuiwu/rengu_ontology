# 仁谷本体平台深度优化实施方案（AI 准确率 · AI 速度 · 后台优化 · UI 设计与界面优化）

> 创建日期：2026-11-23 · 状态：**方案待审阅（尚未开始实施）**
>
> 范围说明：本方案聚焦**非权限维度**的全面深度优化，覆盖 **AI 准确率、AI 速度、后台性能与稳定性、UI 视觉设计与前端交互体验**四大主线（权限与安全漏洞优化另立专项）。所有问题点均基于当前工作树源码静态核查得出（含全仓 400 个前端文件与 560 个后端文件的专项审计）。
>
> 专项深挖伴随文档：
> - **后台真实体感与双助手性能白皮书**：[26-11-23-perceived-performance-and-assistants-deep-dive.md](26-11-23-perceived-performance-and-assistants-deep-dive.md)（连接池雪崩根源、构建助手保存 15s 空等与 0 流式、AI 助手 400ms 写库蹦字、分流慢模型与 `/meta/capabilities` 0 缓存）
> - **双助手可观测思考过程、动态 Agent 循环与精准纠偏方案**：[26-11-23-agent-reasoning-trace-and-steerable-loop-design.md](26-11-23-agent-reasoning-trace-and-steerable-loop-design.md)（捕获 `reasoning_content`/`<think>` 与工具前推理、替换写死模板文案、打破机械 2 轮模板、历史永久回看及单步“纠正这一步”闭环）
> - **严重漏洞、权限边界、双助手风险与生产部署暗雷审计报告**：[26-11-23-security-permission-and-deployment-audit.md](26-11-23-security-permission-and-deployment-audit.md)（28 项源码实证 P0/P1/P2 隐患：内置加密种子 prod 生效、API Key 轮换跨账号提权、NL2SQL 候选值绕过行级权限与 OOM、登录限流空函数、反代缺 `--proxy-headers`、默认空间物理误删、Goal/MCP/函数沙箱/托管建表风险与 10 大生产部署暗雷）
> - **函数引擎与多模型集成升级实施方案（对标 Palantir Foundry / AIP）**：[26-11-23-functions-and-model-integration-palantir-upgrade-plan.md](26-11-23-functions-and-model-integration-palantir-upgrade-plan.md)（统一模型注册中心 Model Hub + 异构协议适配器、`ont.call_model`/`ont.semantic_search` 模型即函数、单轮 Prompt 升维多步 AIP Logic、隔离科学计算沙箱、派生属性/函数动作/AI 强类型工具发现与轻量 AIP Evals）
> - **聚焦四协议外部连接器与“获取信息 1 → 辅助下一步”链式编排方案**：[26-11-24-multi-protocol-connectors-and-chained-context-plan.md](26-11-24-multi-protocol-connectors-and-chained-context-plan.md)（聚焦 `http_rest` / `mcp_client` / `message_queue` / `knowledge_graph` 知识图谱四类核心协议、外部接口四分法新增一等 `fetch` 只读取数、动作决策辅助与参数预填、Saga/Logic Flow 链式接力与 AI 助手外查及图谱融合作答）
> - **Apache IoTDB 时序数据库接入与“字段值动态指向索引/路径”跨源关系方案**：[26-11-24-iotdb-timeseries-and-dynamic-index-pointer-plan.md](26-11-24-iotdb-timeseries-and-dynamic-index-pointer-plan.md)（IoTDB 树/表双模型原生受控查询、时序属性 TSP、模板型动态目标对象，以及 MySQL/达梦列值动态指向 ES 索引名或 IoTDB 路径的两阶段安全路由关系）
> - **指标体系可视化与结构化建模方案（指标树 · 指标网络 · 指标容器关联）**：[26-11-24-metric-tree-network-and-container-viz-plan.md](26-11-24-metric-tree-network-and-container-viz-plan.md)（指标关系与指标容器元模型、基于现有 `@antv/x6` 实现拆解树/因果制约网/宏观容器关联与跨容器桥透视、AI 指标体系推荐一键采纳落地与对象下钻处置）
> - **全域统一总蓝图（六大支柱合订总纲）**：[26-11-24-mature-ontology-master-blueprint.md](26-11-24-mature-ontology-master-blueprint.md)（全部历史待决项拍板、统一迁移链、并行防冲突策略、6 波次施工总路线图与 8 大真机上线验收门禁）

---

## 1. 基线盘点与工程约束

### 1.1 代码规模与近期已落地基础
- **仓库规模**：后端 560 个 `.py` 文件（16.5 万行）、前端 400 个 `.vue/.ts` 文件（7.8 万行）、Alembic 线性迁移 124 步。
- **工作树现状**：`main` 领先 `origin/main` 13 个提交，工作区另含一批未提交的近期特性（迁移 `0092`–`0099`：双时态覆盖层、工作空间清理、Workshop、Scenario 虚拟沙盘、实例图谱、在途写回、Saga 人工审批与开发者文档）。
- **已落地、本方案直接复用而非推倒重来的能力**：
  - `data/mirror_overlay.py` 已接入全量镜像、达梦 CDC 与 MySQL CDC 的覆盖合并；
  - `auto_ontology/handoff.py` 已实现构建完成后的原问题续查恢复（`qa_handoff_resume`）；
  - `qa/llm.py` 已具备事件循环级 `AsyncOpenAI` 客户端连接池与 `_safe_stream_text`；
  - `qa/discovery_answer.py` + `qa/queue_worker.py` 已为探索问答链路接通 `assistant_text_delta` 实时预览与 `entity_grounding` 单次 `UNION ALL` 探针。

### 1.2 必守工程红线（遵循 `AGENTS.md`）
1. **通用本体边界**：所有 AI 召回、快路径、后台优化与界面交互严格基于已发布本体定义与通用契约，禁止针对特定本体 ID 或示例业务硬编码。
2. **零新增重型中间件**：优先充分榨干现有 PostgreSQL 17（含已安装的 `pgvector`、`pg_trgm`、`LISTEN/NOTIFY`）、DuckDB、FastAPI 与 Vue 3 栈的能力。
3. **视觉与交互红线**：严格沿用浅色品牌蓝 `#1f5fd1` 与海军蓝（主色 `#2563EB` / 面板 `#212D4B` / 画布 `#19233C`）色板；助手坚持“回答优先”；清除冗余辅助说明文案；表单主操作按钮自动归并草稿输入、杜绝静默丢弃；大页面结构改版按 `C:/Users/15827/.codex/skills/prototype/UI.md`（Sub-shape A `?variant=`）先对比后收敛。
4. **测试授权红线**：所有自动化测试、构建与真实前端页面验收均在获得用户明确授权后执行，功能验证须通过真实前端界面闭环完成。

---

## 2. 四大主线全景与工作包总览

```mermaid
flowchart TB
  WP0["WP-0 工作树基线整理"]

  subgraph AI_ACC["主线一 · AI 准确率"]
    A1["WP-A1 pgvector 持久化混合检索与实体锚定增强"]
    A2["WP-A2 动态工具裁剪、结构化证据账本与参数自愈"]
    A3["WP-A3 Goal 端到端评测套件与反馈闭环沉淀"]
  end

  subgraph AI_SPD["主线二 · AI 速度"]
    S1["WP-S1 消除串行 Embedding + 只读工具并发执行"]
    S2["WP-S2 快慢模型分层路由 + KV Prefix Cache 对齐"]
    S3["WP-S3 确定性快路径扩展 + 全路径真流式推送"]
  end

  subgraph BE["主线三 · 后台优化"]
    B1["WP-B1 消灭热路径 NullPool / to_regclass / 扫表发号"]
    B2["WP-B2 DuckDB 向量化去 UDF + 图谱两级缓存 + 同步提速"]
    B3["WP-B3 API/Worker 彻底解耦 + PG LISTEN/NOTIFY + 可观测与 TTL"]
    B4["WP-B4 Delivery 全资产覆盖 + 后端巨型文件渐进拆分"]
  end

  subgraph UI["主线四 · UI 设计与界面优化"]
    U1["WP-U1 设计系统净化：消灭硬编码色值、字阶统一、Z-Index 与 A11y"]
    U2["WP-U2 顶栏减负、Ctrl+K 语义命令面板与多栏视口预算"]
    U3["WP-U3 智能助手与构建助手对话体验精雕（回答优先）"]
    U4["WP-U4 全域图谱 / 实例图谱 / Saga 画布与 ECharts 双主题引擎"]
    U5["WP-U5 331 处 Alert 与 126 处文案减噪 + 弹窗/抽屉/表格规范"]
    U6["WP-U6 零断层表单 + 分包/轮询/骨架屏 + ?variant= 原型与 Mock 剥离"]
  end

  WP0 --> A1 & S1 & B1 & U1
  A1 --> S1 & A2
  S1 --> S2 --> S3
  A2 --> A3
  B1 --> B2 --> B3 --> B4
  U1 --> U2 & U4 & U5
  U2 --> U3
  U4 & U5 --> U6
```

| 主线 | 编号 | 工作包 | 优先级 | DB 迁移 | 预期量化目标（待实测验证） |
|---|---|---|---|---|---|
| 前置 | **WP-0** | 未提交工作树整理与基线锁定 | P0 | 无 | 清晰提交边界与安全回滚点 |
| AI 速度 | **WP-S1** | 批量/缓存 Embedding + 多工具并行执行 | **P0** | 无 | 子图准备降 60%–85%；多工具轮次提速 2.5–4x |
| AI 速度 | **WP-S2** | `fast_model` 全链路路由 + Prompt 前缀缓存对齐 | **P0** | 无 | 轻推理与结果解读耗时降 40%–65%，KV Cache 命中率大幅提升 |
| AI 准确率 | **WP-A1** | 启用 `pgvector` 持久化检索 + ABox 实体锚定补齐 | **P0** | 是（向量表/HNSW） | 消除 600ms 熔断退化，同义转述与数字单号/ES 实体首轮命中率显著提升 |
| AI 准确率 | **WP-A2** | 动态工具裁剪（18→4~7）+ 证据账本防失忆 + 参数自愈 | **P1** | 无 | 降低工具错选与参数幻觉，长对话不再因 100k 截断丢数字 |
| AI 速度 | **WP-S3** | 确定性预查快路径扩展 + `chain/build` 全路径真流式 | **P1** | 无 | 高置信认证问答/单号直查 0~1 次轻模型；全助手 TTFT 降至 1–2s |
| AI 准确率 | **WP-A3** | Goal 端到端业务评测套件 + 负反馈自动沉淀 | **P1** | 可选 | 量化模型换版后的办理达成率、误报率、重复写入率（目标 0） |
| 后台优化 | **WP-B1** | 消除热路径 `NullPool`、`to_regclass` 与发号全扫 | **P0** | 无 | 热接口 DB 往返减少，动作高频提交无连接池抖动 |
| 后台优化 | **WP-B2** | DuckDB 向量化去 Python UDF + 图谱定义/权限两级缓存 + 同步批扩容 | **P1** | 无 | 异构跨源 10 万行排序聚合消除 GIL 瓶颈；子图冷构建降至 `<10ms` |
| 后台优化 | **WP-B3** | API/Worker 完全拆分开关 + PG `LISTEN/NOTIFY` + `/metrics` + `trace_id` + TTL | **P1** | 可选 | 多副本 API 可安全扩容；跨进程唤醒 `<150ms`；大表可控增长 |
| 后台优化 | **WP-B4** | Delivery 全资产导出（条件/Saga/Workshop/质量/评测）+ 巨型文件拆分 | **P2** | 无 | 业务方案可一键跨现场复制；核心单文件降至 `<600` 行 |
| UI 设计 | **WP-U1** | 设计系统净化（清 45 处硬编码色值 / 28 处 `<12px` 字阶 / Z-Index / A11y） | **P0** | 无 | 浅色/海军蓝 100% 走语义令牌；聊天正文与全局字阶完全对齐 |
| UI 设计 | **WP-U2** | 顶栏减负 + `Ctrl+K` 语义命令面板 + 多栏视口预算协同 | **P1** | 无 | 1280px 屏主区不再被挤压/遮挡；`Ctrl+K` 全站键盘秒达 |
| UI 设计 | **WP-U3** | 智能助手与构建助手对话精雕（`@` 引用/停止生成/证据分层/单条状态栏） | **P0** | 无 | 真正回归“回答优先”；消除多 Alert 挤屏与 JSON 裸抛 |
| UI 设计 | **WP-U4** | 全域图谱 / 实例图谱 / Saga 画布视觉层次与 ECharts 双主题引擎 | **P1** | 无 | Saga 运行态一眼可辨；图谱支持缩放百分比与暗色一致；图表 Tooltip 全适配 |
| UI 设计 | **WP-U5** | 331 处 Alert 与 126 处文案减噪 + 56 文件弹窗/44 抽屉收敛 + 表格精修 | **P1** | 无 | 页面视觉信噪比大幅提升；表单/抽屉规格与高密度列表全站一致 |
| UI 工程 | **WP-U6** | 零断层表单 + Vite 分包/`usePolling`/骨架屏 + `?variant=` 原型与 Mock 剥离 | **P1** | 无 | 零静默丢输入；切后台 0 轮询；首屏无抖动；生产包移除 ~6,490 行 Mock |

---

## 3. 主线一：AI 准确率深度优化方案

### WP-A1：启用 `pgvector` 持久化混合检索 + ABox 实体锚定补齐

#### 代码级痛点定位
1. **已装 `pgvector` 却未启用持久化向量检索**：
   - `migrations/0001` 已安装 `pgvector` 扩展，但全仓 0 个 `vector` 列与索引（`backend/app/modules/qa/models.py:20` 注释仍为“第一批不建”）。
   - `backend/app/modules/qa/semantic_retrieval.py:22-25` 仅用进程内 `OrderedDict(maxlen=2048)` 缓存 Embedding，超时仅 `0.6s`，一旦冷启动或批量较大即触发 `60s` 全局 `_EMBED_COOLDOWN`，整分钟退化为纯字符 1/2/3-gram 匹配，业务同义转述（如“呆滞货”→“库龄超标商品”）召回严重下滑。
2. **ABox 实体锚定存在明显盲区（`backend/app/modules/qa/entity_grounding.py`）**：
   - 第 72 行 `if cleaned.isdigit(): return` 直接丢弃所有纯数字单号/工号/门店号；
   - 第 113–119 行只探查排名前 12 个 `governed`/`mirror` 对象，**完全跳过 Elasticsearch 原生源**，且未优先探查主键/编码索引列；
   - 第 42–45 行仅用正则切分中文问题，缺乏基于本体词典/维度枚举的词组保护，专有名词易被切碎。

#### 具体实施方案
1. **增量迁移新增语义向量表（`qa_semantic_embedding`）**：
   - 字段：`(ontology_id, resource_kind, resource_code, text_hash, model_name, dim, embedding vector, updated_at)`，启用本体 `FORCE RLS` 与按 `(ontology_id, model_name)` 隔离；支持 `HNSW` 余弦索引（或按模型维度分组）。
   - **写入时机**：在发布快照、保存对象/指标/术语/同义词/认证问答或后台维护周期异步增量计算（按 `text_hash` 去重，未变更不重算），在线请求阶段只计算 **1 次** `question` 向量并与已持久化候选向量做 `pgvector` 检索 + `pg_trgm` / 词法 BM25 **RRF（Reciprocal Rank Fusion）融合排序**。
   - 无 Embedding 模型配置时自动退化为强化版词法/同义词 + `pg_trgm` 检索，零报错。
2. **强化 ABox 实例值锚定（`entity_grounding.py`）**：
   - **纯数字编码受控匹配**：当问题包含 4–20 位纯数字且紧邻业务名词（如“订单 202611001”“工单 88421”）时，仅针对各对象的**主键列与唯一编码列**做精确 `=` 探针（不扫普通数值列，零误匹配）。
   - **纳入 ES 原生源探针**：对绑定 ES 源的对象在单次 `_msearch` 或受控 `terms` 查询中匹配 `_id` / `keyword` 标识字段（复用既有 PIT 安全机制与 300ms 超时预算）。
   - **维度字典前缀保护**：提取实体 token 前，先用当前本体的对象名、属性名、同义词与枚举值构建 Aho-Corasick / 最长匹配词表保护复合业务词，避免正则误拆。
3. **语义消歧增强**：
   - 当 `entity_anchors` 或 `scored_metrics` 出现 Top-2 分数接近（如 `score_1 - score_2 < 0.08`）且指向不同对象/指标时，在子图里显式标注 `ambiguities`，引导模型优先做精准单选澄清（`ask_clarification`），而不是盲猜一个口径算错数。

#### 涉及文件
- 新增：增量迁移 `qa_0100_semantic_embeddings.py`、`backend/app/modules/qa/embedding_store.py`
- 修改：`backend/app/modules/qa/semantic_retrieval.py`、`backend/app/modules/qa/ontology_subgraph.py`、`backend/app/modules/qa/entity_grounding.py`、`backend/app/jobs/unified_worker.py`

---

### WP-A2：动态工具裁剪、结构化证据账本与参数自愈

#### 代码级痛点定位
1. **单轮暴露 18 个工具 + 超大子图 JSON，导致工具错选与参数幻觉**：
   - `backend/app/modules/qa/discovery_answer.py:49-68` 向模型暴露全部 18 个工具，且 `ontology_subgraph.py:1400-1515` 默认注入最多 12 个对象、16 个指标、16 个条件、12 个函数、16 个动作、10 个接口及 `irSummary`——单轮 Prompt 轻易膨胀至 12k–25k tokens。
   - 模型在 `query_objects` / `query_object_set` / `query_relation` / `query_plan` 4 个相似查询工具间易混淆，尤其在国产中型模型或本地 Ollama 模型上更明显。
2. **100k 字符一刀切截断导致模型“失忆”**：
   - `discovery_answer.py:1581-1592` 一旦累计消息字符超 `100,000`，直接清空所有历史工具结果正文，仅保留 `arguments` 摘要，多步分析或长会话极易丢失前面已查出的数字与主键。
3. **NL2SQL 路径单次修复机会偏少**：
   - `qa/chain.py` 的 `FIX_RETRIES = 1`，遇到字段类型不匹配、日期字符串格式化、维度值编码与显示名不一致时，缺少结构化的样本枚举回注修复。

#### 具体实施方案
1. **基于子图能力与意图信号的动态工具裁剪（`discovery_ai.py`）**：
   - **能力门控**：当前子图没有 `interfaces` → 不下发 `query_interface`；没有 `conditions` → 不下发 `evaluate_condition` / `read_condition_facts`；没有 `functions` → 不下发 `invoke_function`；没有 `actions` → 不下发 `inspect_action` / `simulate_action_what_if`。
   - **意图门控**：未出现时间旅行/变更历史/反事实假设关键词（如“之前/修改前/历史/如果/假设/推演”）时，默认隐藏 `query_object_timeline`、`simulate_action_what_if` 与低层 `navigation_catalog`/`query_plan`（若后续模型需要可通过轻提示按需展开）。
   - 将常规问答单轮工具集从 **18 个收敛至 4–7 个**，并合并重复描述，Prompt Token 预计下降 35%–55%。
2. **结构化证据账本（Evidence Ledger）替代暴烈截断**：
   - 为每条工具返回生成确定性的紧凑结构化摘要（`rowCount`、`columns`、`aggregates`、`topRows[:10]`、`distinctKeys[:20]`、`warnings`）；
   - 当上下文逼近阈值（如 48k 字符）时，将早期轮次的原始大 JSON 替换为对应的 Evidence Ledger 摘要卡片，而非只剩 `arguments`，确保模型始终“看得见关键数字”且总上下文保持紧凑。
3. **参数自动纠偏与值域自愈增强**：
   - 在 `normalize_tool_arguments` 中增强确定性纠偏：自动将模型误写的对象中文名/属性中文名/大小写偏差归一化为精确 `api_name`（仅在唯一匹配时生效，歧义则报错提示候选）；
   - 将 `_maybe_zero_row_hints`（返回 0 行时抽样真实枚举值反馈模型）同时接入 `qa/chain.py` 的 SQL 纠错路径与 `goal_runtime.py` 的查询步进。
4. **中文业务术语后验校验器**：
   - 在 `finalize_reply` 输出前增加轻量正则校验（不增 LLM 调用）：检测模型正文是否意外泄漏了内部 `api_name` 或英文状态枚举（对照当前子图 `api -> displayName` 字典），自动替换为中文显示名或在调试日志中记录触发率以持续优化 Prompt。

#### 涉及文件
- 修改：`backend/app/modules/qa/discovery_ai.py`、`backend/app/modules/qa/discovery_answer.py`、`backend/app/modules/qa/goal_runtime.py`、`backend/app/modules/qa/chain.py`

---

### WP-A3：Goal 端到端业务评测套件与负反馈闭环沉淀

#### 代码级痛点定位
- `backend/app/modules/qa/eval/README.md:54-55` 明确当前评测 v2 仅覆盖问数指标口径和动作建议卡片，不覆盖真实目标规划、动作提交、外部受理、独立验收与异常停机；
- 用户点踩反馈与纠错（`qa/router.py:1153`）目前仅保存文本，尚未形成“线上错题 → 评测用例/认证问答/同义词”的半自动闭环。

#### 具体实施方案
1. **新增 Goal 级端到端回归评测（`backend/app/modules/qa/eval/goal_eval.py`）**：
   - 定义标准 Goal 用例 Schema：`goalText`、`mode`（`plan|auto`）、`scope`、`acceptance`、`receiverScenario`（正常受理 / 延迟超时进入 `结果未知` / 业务拒绝触发重规划 / 缺字段工程缺口）、`expectedTerminalStates`、`expectedObjectAssertions`、`maxDuplicateWrites=0`。
   - 复用隔离测试空间 + `scripts/local_office_receiver.py` 行为桩执行完整 `goal_runtime` + `goal_acceptance`，输出 5 项硬指标：
     1. **业务目标真达成率**
     2. **误报完成数**（必须为 0）
     3. **重复写入数**（必须为 0）
     4. **`结果未知` 正确停机率**（必须为 100%）
     5. **平均模型调用数 & 端到端耗时**
   - 支持两次评测运行（如升级模型或修改 Prompt 前后）的逐例 Diff 对比与退步高亮。
2. **线上负反馈一键转评测题 / 认证问答**：
   - 在 `QaTuning.vue` 的“反馈与纠错”页签提供“转为评测题”和“沉淀为同义词/认证问答”快捷动作，自动带入原问题、上下文口径与错误归因，形成持续提准飞轮。

#### 涉及文件
- 后端新增：`backend/app/modules/qa/eval/goal_contracts.py`、`backend/app/modules/qa/eval/goal_runner.py`
- 后端修改：`backend/app/modules/qa/eval/router.py`
- 前端修改：`frontend/src/api/qaEvaluation.ts`、`frontend/src/pages/ontology/QaTuning.vue`

---

## 4. 主线二：AI 速度深度优化方案

### WP-S1：消除串行 Embedding 阻塞 + 只读工具并发执行

#### 代码级痛点定位
1. **子图提取阶段 4 次远程 Embedding 完全串行（最高空等 2.4 秒）**：
   - `backend/app/modules/qa/ontology_subgraph.py:1183`（同义词）、`1211`（术语）、`1249`（认证问答）、`1299`（对象列表）依次 `await hybrid_semantic_scores(...)`，每轮都要串行等待远端 Embedding 接口。
2. **工具批量调用完全串行（0 处并发）**：
   - `discovery_answer.py:1509` 的 `for tc in turn.tool_calls:` 与 JSON 模式 `ToolBatch`、以及 `goal_runtime.py` 中 `asyncio.gather` 次数均为 **0**。即便模型按提示词一次发起 4–6 个只读查询（查对象 + 查指标 + 查关联 + 算函数），后端依然逐条串行执行。

#### 具体实施方案
1. **子图准备阶段并发化与单次 Query Embedding**：
   - 短期（不依赖 `pgvector` 迁移即可生效）：将 4 类候选文档合并为 **1 次批量 `_embed_texts` 调用**（利用去重哈希 + 缓存），并与 `entity_grounding` 探针并发执行；
   - 结合 WP-A1 落地后，候选文档向量全在 PG 预计算完毕，在线仅做 **1 次 `question` 向量化**（`< 40ms`）并与 DB 检索并行。
2. **只读工具并发调度器（`discovery_answer.py` & `goal_runtime.py`）**：
   - 将批量工具调用划分为两类：
     - **纯只读且无互依赖工具**（`query_objects`、`query_object_set`、`query_relation`、`query_metric`、`query_interface`、`query_object_timeline`、`evaluate_condition`、`read_condition_facts`、`inspect_readiness`、`search_resources`、`read_definition`）；
     - **有状态/需串行工具**（`simulate_action_what_if` 依赖 SAVEPOINT、写动作或依赖前序结果的步骤）。
   - 对只读批次（`len >= 2`）使用受控并发（`asyncio.Semaphore(4)`）：每个并发子任务通过独立只读/作用域会话执行（复用主连接池预算，绝不共享同一 `AsyncSession`），严格按原 `tool_calls` 顺序回填 `records` 与 `evidenceIndex`，保持证据编号确定性不变。
   - 对单次只读批量请求，耗时从 $\sum T_i$ 降至 $\max(T_i)$。

#### 涉及文件
- 修改：`backend/app/modules/qa/ontology_subgraph.py`、`backend/app/modules/qa/semantic_retrieval.py`、`backend/app/modules/qa/discovery_answer.py`、`backend/app/modules/qa/goal_runtime.py`

---

### WP-S2：快慢模型分层路由（`fast_model`）+ Prompt Prefix Cache 对齐

#### 代码级痛点定位
1. **`fast_model` 能力已配好但几乎闲置**：
   - 全仓搜索 `fast_variant()` 仅命中 3 处（`auto_ontology/generate.py:36`、`discovery_answer.py:1460,1623` 仅在 `finalizing/preloaded_complete` 时启用）。
   - `qa/chain.py`、`goal_runtime.py`、`auto_ontology/assistant.py` 的轻推理阶段（意图识别、简单结论润色、状态摘要、构建解释答疑、SQL 小修）全部调用最慢的主模型。
2. **动态内容污染 `system` 消息，击穿模型端 Prefix Cache**：
   - `discovery_answer.py:1195` 将随问题动态变化的子图摘要拼入 `messages[0]`（`system`），且第 1409 行在运行中途原地修改 `messages[0]["content"] += ...`，导致 DashScope / OpenAI 兼容服务无法命中 System + Tools 前缀缓存（每轮工具回调都要全量重算 10k+ Prompt Token 的 Prefill）。

#### 具体实施方案
1. **建立统一的模型分级路由策略（`qa/llm.py` & `auto_ontology/llm.py`）**：
   - **路由至 `fast_model`（未配置时无缝回退 `primary`）**：
     - 问数/探索中已拿到确定性数据结果（单表/指标/条件结果完整无歧义）后的最终中文解读与格式化；
     - 简单单对象单条件筛选或意图澄清分类；
     - 构建助手的纯解释/只读答疑轮次（不生成复杂多步建模 Draft 时）；
     - 历史对话摘要压缩、Evidence Ledger 归并、会话标题自动生成；
     - Goal 运行时只读观察结果的简短阶段总结。
   - **保留 `primary` 主模型**：
     - 多跳 `query_object_set` 复杂代数规划、多工具联合决策、跨源 NL2SQL 生成；
     - Goal 复杂多步动作规划与异常重规划；
     - 构建助手复杂建模方案生成与 Python 函数代码生成。
2. **重排消息结构对齐 KV Prefix Cache**：
   - `messages[0]`（`system`）严格固化为**静态不变的核心规则文本**，禁止混入当前日期、单轮子图或中途原地追加内容；
   - `native_tools` 定义按稳定工具名排序，减少动态抖动；
   - 将动态的 `timeAnchor`、`ontologySubgraph`、`continuationContext` 统一放入 `messages[1]`（`user` 消息）；中途按需补充的 `NAVIGATION_GUIDE` 作为新的 `user`/`tool` 辅助指令追加在消息尾部，保证前缀字节级稳定。
3. **精细化 `max_tokens` 与推理思考预算控制**：
   - 对结构化路由/分类/SQL 生成调用设置合理 `max_tokens` 上限与推理模型 `enable_thinking=false`（仅对轻量确定性步骤关闭长思维链，复杂多步规划保留思考能力），直接削减无意义的 2,000+ 隐藏思考 Token 延迟。

#### 涉及文件
- 修改：`backend/app/modules/qa/llm.py`、`backend/app/modules/qa/discovery_ai.py`、`backend/app/modules/qa/discovery_answer.py`、`backend/app/modules/qa/chain.py`、`backend/app/modules/qa/goal_runtime.py`、`backend/app/modules/auto_ontology/assistant.py`、`backend/app/modules/auto_ontology/llm.py`

---

### WP-S3：确定性快路径扩展 + 全路径真流式推送

#### 代码级痛点定位
1. **确定性快路径覆盖面过窄**：
   - `discovery_answer.py:1128,1161` 已有 `exact_aggregate` 和 `exact_metric_snapshot` 预查快路径（省去第 1 轮 LLM 决策），但只覆盖最简单的单对象聚合与无参指标快照，未覆盖“高置信认证问答直达”和“明确单号主键详情直查”。
2. **流式推送覆盖不全**：
   - 目前仅 `discovery_answer.py` 通过 `queue_worker.py` 推送了 `assistant_text_delta`；`qa/chain.py`（经典 NL2SQL / 指标解释）、`qa/stream.py` 和 `auto_ontology/assistant.py`（构建助手 `channel == "build"`）尚未接入增量流式文本推送，首字等待体感仍长。

#### 具体实施方案
1. **扩展两类高命中确定性预查快路径**：
   - **认证问答高置信直达**：当 `matched_certs[0].similarity >= 0.96`（精确匹配或极高置信变体）且绑定的 `metricCode` / `semPlan` 已验证有效时，跳过第 1 轮规划 LLM，直接执行对应指标/查询并用 `fast_model` 解读（或直接返回结构化结果卡片）。
   - **唯一单号/实例详情直查**：当 `entity_anchors` 唯一命中某对象主键/唯一编码且问题属于“查看/详情/状态查询”意图时，预查该实例记录与关联未关闭告警，1 次 `fast_model` 流式总结输出。
2. **全路径打通真流式 delta 推送**：
   - 在 `qa/queue_worker.py:276` 为 `channel == "build"` 同样注册 `assistant_text_delta`；
   - 在 `qa/chain.py` 面向用户的总结文案生成、以及 `auto_ontology/assistant.py` 的解释与方案摘要生成中接入流式回调（复用 `_safe_stream_text`，屏蔽 `<think>` 与密钥前缀）；
   - 流式结束后仍走既有完整快照落库（`QaTurnEvent` / `BuildMessage`），保证刷新与断线续传一致；
   - 前端 `BuildAssistant.vue` 与 `Workbench.vue` 统一接入增量文本平滑渲染。

#### 涉及文件
- 后端：`backend/app/modules/qa/discovery_answer.py`、`backend/app/modules/qa/aggregate_request.py`、`backend/app/modules/qa/queue_worker.py`、`backend/app/modules/qa/chain.py`、`backend/app/modules/qa/stream.py`、`backend/app/modules/auto_ontology/assistant.py`
- 前端：`frontend/src/api/assistantQueue.ts`、`frontend/src/components/BuildAssistant.vue`、`frontend/src/pages/qa/Workbench.vue`

---

## 5. 主线三：后台性能与架构深度优化方案

### WP-B1：消灭热路径 `NullPool` 临时引擎、运行时 `to_regclass` 探测与发号全表扫描

#### 代码级痛点定位
- `backend/app/modules/dynamic/repo.py:132-157`：`ActionRunRepo.next_code()` 每次先拉当日全部 `ActionRun.code` 算最大值，再临时新建并销毁 `NullPool` 引擎发号；
- `backend/app/modules/admin/service.py:146-162`：`pending_approvals()` 请求内临时建 `NullPool` 引擎并逐工作空间串行查询；
- `backend/app/jobs/scope.py:37-56`：`workspace_dispatch()` 每次派发建 `NullPool` 引擎，并在外部网络 I/O 期间长持事务和共享锁；
- 全仓 61 处运行时 `to_regclass` / `pg_attribute` 探测（`external_cdc.py:52`、`qa/message_queue.py:46`、`governance/policy.py:154`、`auto_ontology/build_jobs.py:26` 等）产生大量冗余 SQL；
- 12 处 `lock_code_seq` + Python 侧全列求最大序号（`roles.py:385-395`、`api_keys.py:942-946`）。

#### 具体实施方案
1. **新增受控轻量辅助连接池 `get_aux_engine()`（`backend/app/db/session.py`）**：
   - 独立小型连接池（`pool_size=2, max_overflow=2`，随 `dispose_engine()` 释放），替代热路径反复 `create_async_engine(..., poolclass=NullPool)`。
2. **`ActionRunRepo.next_code()` 改为单条原子 `UPSERT RETURNING`**：
   - 直接在 `get_aux_engine()` 上执行 `INSERT INTO action_run_daily_counter ... ON CONFLICT DO UPDATE SET last_value = last_value + 1 RETURNING last_value`（仅当日首次缺行时回查一次 SQL `MAX` 初始化）。
3. **新增统一 Schema 能力缓存（`backend/app/core/schema_probe.py`）**：
   - `True` 永久缓存（提供测试清理钩子），`False` 短 TTL（30s）回查；替换全部热路径重复 `to_regclass` / `to_regprocedure`。
4. **优化 `pending_approvals` 与 `lock_code_seq`**：
   - `pending_approvals` 复用只读/辅助连接池并增加有界并发（`Semaphore(4)`）；`lock_code_seq` 后的最大号计算下推为 SQL `SELECT COALESCE(MAX(...), 0)`。

#### 涉及文件
- 新增：`backend/app/core/schema_probe.py`
- 修改：`backend/app/db/session.py`、`backend/app/modules/dynamic/repo.py`、`backend/app/modules/admin/service.py`、`backend/app/modules/admin/roles.py`、`backend/app/modules/admin/api_keys.py`、`backend/app/modules/data/external_cdc.py`、`backend/app/modules/qa/message_queue.py`、`backend/app/modules/auto_ontology/build_jobs.py`、`backend/app/modules/auto_ontology/conversations.py`、`backend/app/modules/governance/policy.py`、`backend/app/modules/data/governed_router.py`

---

### WP-B2：DuckDB 联邦查询去 Python UDF + 本体图谱两级缓存 + 外部镜像/CDC 批处理提速

#### 代码级痛点定位
1. **DuckDB 联邦引擎存在事件循环阻塞与十万次 GIL 切换**：
   - `backend/app/modules/ontology_algebra/duck_runtime.py:81`：`db = _open(path)` 在协程内**同步执行**初始化并阻塞事件循环；
   - 第 61–62 行注册了 Python 标量 UDF（`fed_numeric`、`fed_average`），在十万行排序与聚合中逐行回调 Python 拿 GIL，性能损失 1–2 个数量级；
   - 第 102–110 行的非流式回退读源使用 `OFFSET/LIMIT`，大偏移量下呈 $O(N^2)$ 性能衰减。
2. **本体授权图谱缓存失效率高、重复查询重**：
   - `ontology_subgraph.py:26-28` 的 `_GRAPH_CACHE` 仅保留 `30s` 且按完整用户权限签名分桶，缓存 miss 时串行执行 10+ 条 DB 查询（含重复 `to_regclass`）。
3. **外部镜像同步批次偏小**：
   - `external_mirror.py` 默认 `batch_size=200`，十万行同步需 500 次事务提交与 500 次 `apply_mirror_overlays` 查库，吞吐受限。

#### 具体实施方案
1. **DuckDB 联邦执行向量化与异步化（`duck_runtime.py` & `federated.py`）**：
   - 将 `_open(path)` 移入 `asyncio.to_thread`（配 `try/finally` 确保取消时不泄漏临时目录与句柄）；
   - 常规数值字段（精度 $\le 38$ 位）直接使用 DuckDB 原生 `DECIMAL(38, s)` / `DOUBLE` 向量化排序、分组与 `SUM/AVG`，彻底避开每行 Python UDF + GIL 回调；仅在检测到超大精度/动态标度溢出时降级至 Python UDF；
   - `source_batches` 优先采用服务端游标或主键 Keyset 分页（`WHERE pk > :last_pk ORDER BY pk LIMIT 2048`），彻底消灭 `OFFSET` 深分页退化；将 `FETCH_SIZE` 调优至 `2048`（可配置）。
2. **本体图谱拆分为“工作空间定义层 + 用户视图层”两级缓存**：
   - **L1 工作空间定义图**：按 `(ontology_id, catalog_revision)` 缓存全量已发布对象/关系/指标/条件/函数/动作/术语/同义词/认证问答（TTL 放宽至 10 分钟，发布/调优写入时精确 `invalidate`），同一工作空间多用户共享，0 重复建图 SQL；
   - **L2 用户裁剪视图**：基于 L1 内存做微秒级权限与绑定状态过滤。
3. **镜像同步批次与连接复用调优**：
   - 根据单行估算字节数将 `external_mirror` 批次自适应提升至 `500–2000` 行，批量合并 `apply_mirror_overlays` 查询，显著缩短万级–十万级全量镜像同步耗时。

#### 涉及文件
- 修改：`backend/app/modules/ontology_algebra/duck_runtime.py`、`backend/app/modules/ontology_algebra/federated.py`、`backend/app/modules/qa/ontology_subgraph.py`、`backend/app/modules/data/external_mirror.py`

---

### WP-B3：API/Worker 彻底解耦、PG `LISTEN/NOTIFY` 跨进程唤醒与运维可观测性

#### 代码级痛点定位
1. **API 进程关闭 `embedded_workers_enabled` 后仍有 5 条后台循环残留**：
   - `backend/app/main.py:42-63` 仅用 `embedded_workers_enabled` 控制了 `unified_runtime`，而 `mirror`、`cdc`、`functions`、`authoring`、`assistant_queue` 5 条循环仍无条件运行在 API 进程内，既抢占前台 10 连接池，又阻碍多副本部署。
2. **进程内唤醒与内存态心跳无法跨进程**：
   - `qa/wakeup.py` 为单进程 `asyncio.Event`，拆分为独立 Worker 后退化为 2 秒盲轮询；
   - `mirror_scheduler.py:24` 与 `external_cdc.py:35` 用模块全局变量存心跳，独立部署时前端状态页失真。
3. **`workspace_dispatch` 跨网络 I/O 持锁**：
   - `jobs/scope.py:37-56` 在整个外部 HTTP 请求期间占着数据库连接与咨询锁。
4. **缺少指标导出、异步 `trace_id` 与大表 TTL 清理**：
   - 异步 Worker 日志 `request_id` 恒为 `-`；`api_key_call`、`qa_turn_event`、`ops_process_sample` 持续增长无自动归档/清理。

#### 具体实施方案
1. **补齐 API/Worker 彻底拆分开关与统一 Worker 入口**：
   - 在 `config.py` 使 `RENGU_EMBEDDED_WORKERS_ENABLED=false` 真正关闭 API 内所有后台消费循环（同时保留分项微调开关，开发单机默认 `true` 不变）；
   - 将 `mirror`、`cdc`、`functions`、`authoring`、`assistant_queue` 统一纳入 `unified_worker`（或可按 `--roles` 组合启动的独立进程），API 进程专心服务低延迟 HTTP/SSE。
2. **PostgreSQL `LISTEN/NOTIFY` 跨进程唤醒总线（`qa/wakeup.py`）**：
   - 事务提交前发轻量 `pg_notify('rengu_wakeup', '{"ch":"queue|task|conv","oid":...,"cid":"..."}')`（仅含 ID，无业务数据）；
   - 各 API 与 Worker 进程维持 1 条轻量 `asyncpg` 监听连接触发本地 `asyncio.Event`，断线自动退避重连并回退到原有超时轮询。
3. **心跳持久化 + 短事务两段式派发**：
   - `mirror_scheduler` 与 `external_cdc` 心跳写入既有 `ops_process` 表；
   - `workspace_dispatch` 改为“短事务领取 → 释放连接执行网络 I/O → 短事务落库回执”。
4. **指标导出、全链路 `trace_id` 与高频表 TTL 维护**：
   - `telemetry.py` 新增 `llm`、`federation`、`pool` 指标桶并在 `/api/admin/v1/operations/metrics` 暴露 JSON / Prometheus 文本格式；
   - HTTP `X-Request-ID` 作为 `trace_id` 透传至 `AssistantMessage` / `QaTask` / `ActionRun` / `Outbox`，Worker 消费时自动绑定日志上下文；
   - 周期维护任务增加可配置 TTL 分批清理（每批 $\le 5000$ 行，保护 `audit_log` 只追加不删除）。

#### 涉及文件
- 修改：`backend/app/main.py`、`backend/app/core/config.py`、`backend/app/core/telemetry.py`、`backend/app/core/request_id.py`、`backend/app/jobs/unified_worker.py`、`backend/app/jobs/scope.py`、`backend/app/modules/qa/wakeup.py`、`backend/app/modules/data/mirror_scheduler.py`、`backend/app/modules/data/external_cdc.py`、`backend/app/modules/admin/operations.py`

---

### WP-B4：Delivery 全资产覆盖 + 后端巨型文件渐进拆分

#### 具体实施方案
1. **Delivery 交付包扩展（`delivery/contracts.py` & `delivery/service.py`）**：
   - 在现有 9 类资源基础上补齐 `condition`（业务条件）、`automation`（可视化 Saga 流程，审批人转为目标环境显式待绑定输入）、`workshop`（操作页/报表模板）、`quality_check`（数据质量规则）、`eval_question`（评测题集）的依赖提取、编码重映射、预检缺项提示与幂等续装。
2. **后端巨型文件零破坏 Facade 拆分**：
   - `qa/chain.py`（3,344 行）→ `chain_context.py` / `chain_metric.py` / `chain_sql.py` / `chain.py`（保留全部原导出符号）；
   - `qa/goal_runtime.py`（2,560 行）→ `goal_planner.py` / `goal_executor.py` / `goal_runtime.py`；
   - `dynamic/service.py`（2,192 行）→ `alert_service.py` / `action_run_service.py` / `service.py`。

---

## 6. 主线四：UI 视觉设计与前端交互深度优化方案

> **设计依据与视觉红线（遵循 `AGENTS.md` 与 `C:/Users/15827/.codex/skills/prototype/UI.md`）**
> 1. **锁定双色板**：浅色品牌蓝主色 `#1f5fd1`（卡片 `#ffffff` / 画布 `#f5f5f5`）；海军蓝模式主色 `#2563EB`、面板 `#212D4B`、画布 `#19233C`。所有视觉重构与数据可视化严格沿用现有色板，靠信息层次、留白节奏、字阶与交互质感提级，禁止另起一套主题色。
> 2. **零噪音克制美学**：能靠布局、图标、占位符与交互状态直接表达的语义，绝不堆砌说明文字、常驻 `<a-alert type="info">` 或副标题。
> 3. **助手回答优先**：对话主视图只保留高信噪比回答、必要澄清问题与待审批操作；执行日志、预算配额、原始 JSON 证据统一收纳至独立详情视图。
> 4. **大改版先原型后合入**：凡涉及页面结构与信息架构重排的改造，按 `prototype/UI.md` 的 **Sub-shape A**（挂载于真实路由 `?variant=A|B|C` + 开发态底部切换条）产出结构迥异的 3 套真数据方案，由你浏览器对比后择优融合再落地正式代码。

### 6.0 全站前端 UI 设计静态诊断总账（覆盖 400 个 `.vue/.ts/.css` 文件）

| 诊断维度 | 现状实测指标 | 典型代码位置 | 影响 |
|---|---|---|---|
| **硬编码色值绕过令牌** | **45 处**（分布于 6 个业务/组件文件） | `agent/AgentAnswer.vue:35-41`、`agent/AgentApp.vue:15-17`、`components/graphLayout.ts:40-42`、`OntologyOverview.vue:525-533`、`EChart.vue:30`、`ApiKeys.vue:1018` | 嵌入态与主站漂移、海军蓝下图表 Tooltip / 图谱配色失调 |
| **字阶失控与微缩字** | **28 处 `<12px`**（9/10/11px）+ **10 处非标字号** + **71 处裸 px** | `OverviewInspector.vue:545,739`、`OntologyOverview.vue:1342`、`QaUnifiedHistory.vue:95`、`QaUnifiedWorkbench.vue:302,308` vs `QaGoalReply.vue:160` | 同一对话内普通回答 `14px`、目标回答 `13px`、构建助手 `13px`，视觉节律断裂 |
| **Alert 横幅泛滥** | **331 处 `<a-alert>`**（123 个文件；含 **28 处静态 `info`**） | `QaReadTaskPanel.vue`(13)、`OfficeMaintenance.vue`(12)、`Connections.vue`(10)、`AutomationDrawer.vue`(9)、`QaUnifiedWorkbench.vue`(9) | 首屏被多条提醒横幅挤压，真正高危告警被淹没 |
| **冗余说明文案** | **126 处** `hint/desc/note/help/tip/subtitle` + **29 处 `<InfoTip>`** | `BuildAssistant.vue`(9)、`ActionPolicyEditor.vue:58`、`CdcEventMappingModal.vue:52` | 界面显得啰嗦沉重，违背“零冗余解释”原则 |
| **弹窗与抽屉容器碎片化** | **80 处裸 `<a-modal>`（56 文件）** vs 仅 **29 处 `FormModal`（26 文件）**；**44 处裸 `<a-drawer>`** | `Roles.vue`(4)、`Workspaces.vue`(3)、`ObjectTypesBody.vue`(3)、`Actions.vue`(2)、`QaUnifiedWorkbench.vue`(2) | 宽度、圆角、脏态提醒、滚动边界、页脚按钮排布五花八门 |
| **多栏视口挤压与遮挡** | **18+ 处固定像素宽列（300–560px）** + `BuildAssistant` 680px 浮窗遮挡 | `Home.vue:350`(560px)、`Scenarios.vue:680,704`(340+360px + 6 列 KPI)、`ObjBehaviorLifecycle.vue:635`(400px)、`BuildAssistant.vue:857-859` | 1280px 笔记本屏主画布窒息或直接被构建助手盖死 |
| **加载态与大列表** | **74 处 `<a-spin>`** vs 仅 **3 处 `<a-skeleton>`**；仅 **1 处虚拟滚动** | `AppLayout.vue:93`、`WorkshopWorkspace.vue:246`、`QaConversation.vue` | 切换空间/加载详情闪屏跳动（CLS），长会话 DOM 过重 |
| **Z-Index / A11y / 动效卫生** | 仅 **38/400 文件**含 `:focus-visible`；仅 **5 文件**含 `prefers-reduced-motion`；**77 处 `!important`**；**99 处内联 `style`** | `BuildAssistant.vue:857,859`(z-index `1010/1020`)、`TopBar.vue:453`(`1000`) | 浮层偶发互遮，键盘焦点不可见，样式覆盖难维护 |

---

### WP-U1：设计系统净化与双主题一致性治理（Tokens · Typography · Z-Index · A11y）

#### 代码级痛点定位
1. **双主题语义令牌泄露**：
   - `frontend/src/agent/AgentApp.vue:15-17` 与 `AgentAnswer.vue:35-41` 独立硬编码了 25 个颜色，未复用 `frontend/src/theme.ts`；
   - `frontend/src/pages/ontology/OntologyOverview.vue:525,531-533`、`components/graphLayout.ts:40-42`、`components/EChart.vue:30` 硬编码图表与图谱色值；
   - `frontend/src/pages/admin/ApiKeys.vue:1018` 使用不存在的 `var(--danger, #dc2626)`（规范令牌为 `var(--error)`）；
   - `docs/guide/05-frontend-ui-conventions.md` 记录的状态色（`#389e0d` / `#d46b08`）已落后于 `tokens.css` 实际 WCAG 修正色（`#237804` / `#b45309`）。
2. **字号阶梯与聊天正文字号不一致**：
   - 全站出现 `9px/10px/11px` 等 28 处低于最小辅助字号 `12px` 的文本；
   - 聊天区 `QaUnifiedWorkbench.vue:302,308,311` 与 `QaReplyText.vue:50` 采用 `14px`，而 `QaGoalReply.vue:160`、`BuildAssistant.vue:858,875` 与 `05-frontend-ui-conventions.md` 为 `13px`，同一对话流出现字号跳变。
3. **Z-Index 契约破坏与全局 A11y 缺口**：
   - `BuildAssistant.vue:857,859` 使用 `1010 / 1020`（游离于 `--z-l1: 1000` / `--z-l2: 1050` / `--z-l3: 1100` 之外），`TopBar.vue:453` 硬编码 `1000`；
   - 全局缺少统一的 `:focus-visible` 焦点环基线与 `prefers-reduced-motion` 全局降级规则。

#### 具体设计方案
1. **建立单一真相源主题引擎（`tokens.css` + `theme.ts`）**：
   - 在 `tokens.css` 补齐语义可视化与状态令牌：`--chart-1` ~ `--chart-6`（首位严格锁定 `#1f5fd1` / `#2563EB`，其余为色盲友好的低饱和阶梯色）、`--graph-fn-bg` / `--graph-fn-border` / `--graph-domain-1..5`（Light & Navy 双套）、`--surface-overlay` / `--tooltip-bg` / `--tooltip-border`；
   - 令 `agent/AgentApp.vue` 与 `agent/AgentAnswer.vue` 直接导入 `theme.ts` 的共享 AntD 主题构造器与 ECharts 基线构造器，**彻底清零业务文件 45 处硬编码 hex**；修复 `ApiKeys.vue:1018` 为 `var(--error)`；同步更新 `05-frontend-ui-conventions.md`。
2. **收紧 6 级字阶与聊天统一字号**：
   - 全站禁止 `<12px` 字体，将 28 处 `9/10/11px` 微缩徽章统一收敛至 `var(--font-caption)`（`12px`）配合紧凑 `padding: 0 6px; line-height: 18px` 保持高密度而不失清晰度；
   - 新增语义变量 `--font-chat: 13px; --line-chat: 1.72;`，统一 `QaUnifiedWorkbench.vue`、`QaReplyText.vue`、`QaGoalReply.vue`、`BuildAssistant.vue` 的对话正文与输入框字阶，确保中文高密度阅读体验高度一致；
   - 所有数字、编号、金额、时间、统计计数统一绑定 `font-variant-numeric: tabular-nums`。
3. **强制 Z-Index 阶梯与全局 A11y / Motion 基线**：
   - 在 `tokens.css` 固化全局焦点环与减动效规则：`:is(button, a, [tabindex]):focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }` 与 `@media (prefers-reduced-motion: reduce)`；
   - `TopBar.vue` 改用 `var(--z-l1)`，`BuildAssistant.vue` 停靠/浮窗改用 `var(--z-l2)`、全屏放大改用 `var(--z-l3)`，消灭 77 处不必要的 `!important` 中的高频冲突项。

#### 涉及文件
- 修改：`frontend/src/styles/tokens.css`、`frontend/src/theme.ts`、`frontend/src/agent/AgentApp.vue`、`frontend/src/agent/AgentAnswer.vue`、`frontend/src/components/EChart.vue`、`frontend/src/components/graphLayout.ts`、`frontend/src/pages/ontology/OntologyOverview.vue`、`frontend/src/pages/admin/ApiKeys.vue`、`frontend/src/layouts/TopBar.vue`、`frontend/src/components/BuildAssistant.vue`、`docs/guide/05-frontend-ui-conventions.md`

---

### WP-U2：顶栏信息架构减负、`Ctrl+K` 语义命令面板与多栏视口预算重构

#### 代码级痛点定位
1. **顶栏过载与 1100px 突跳（`frontend/src/layouts/TopBar.vue`）**：
   - 单行堆叠 12 个功能块，在 `1100px–1366px` 下视觉拥挤；`<=1100px` 直接跳变双行 `104px`，吃掉宝贵的纵向工作区高度；
   - `TopBar.vue:55` 切换数据用途触发整页 `window.location.reload()`；`TopBar.vue:172` 帮助菜单两分支文案重复；`TopBar.vue:252-260` 存在 `_unusedSearch` 死代码。
2. **`Ctrl+K` 搜索能力单一且请求重（`TopBar.vue:214-216`）**：
   - 仅并行请求前 6 个对象类型的 `exploreSearch`（每键入一次最多发 6 个 HTTP），无法搜索指标、动作、函数、页面路由或快捷指令，且缺少键盘上下导航与结果分类标题。
3. **多栏布局缺少全局视口预算协调**：
   - `BuildAssistant.vue:857-858` 以 `680px` 固定浮窗覆盖主页面，在 `1280px` 屏直接遮蔽右侧编辑区/检视区；
   - `Home.vue:350`（`.side { width: 560px }`）、`Scenarios.vue:680,704,719`（`340px + 360px + 6列 KPI`）、`ObjBehaviorLifecycle.vue:635`（`400px`）等在 `1280px–1440px` 屏下横向空间吃紧，缺少容器查询（`@container`）与优雅折叠。

#### 具体设计方案
1. **顶栏三分式极简排布（严格保持单行 `52px`）**：
   - **左区（上下文锚点）**：品牌标识 + 紧凑整合的「工作空间 / 版本」级联胶囊（将两个独立下拉收紧为带 `/` 分隔的连体上下文控件，减少边框碎片）；
   - **中区（主航道）**：4 个一级入口（使用 / 构建 / 运维 / 系统），激活态用清晰底部 2px 品牌蓝指示线或柔和底色高亮；
   - **右区（高频工具）**：精简触发式搜索按钮（`搜索或跳转…  Ctrl K`）+ 构建助手图标按钮 + 通知铃铛 + 整合进**用户头像菜单**内的次级设置（海军蓝切换、数据用途切换、帮助与快捷键一览），将右侧控件从 7 个精简至 4 个，1280px 彻底告别拥挤与换行；
   - **清理缺陷**：`selectPurpose` 改为增量更新 `app` 状态并触发受控重新拉取（取消 `window.location.reload()`），删除 `_unusedSearch`，补齐帮助弹窗（版本信息 + 快捷键速查表）。
2. **升级 `Ctrl+K` 为全局语义命令面板（`CommandPalette.vue`）**：
   - 居中浮层（`width: min(600px, 92vw)`，最高层级 `var(--z-l3)`），打开即聚焦，全程支持 `↑ / ↓ / Enter / Esc / Tab 切分组`；
   - **4 组即时结果**：
     1. **本体能力定义（0ms 本地缓存检索）**：对象类型、指标、动作、函数、事件、规则、Workshop 页面；
     2. **业务实例记录（单次聚合搜索或防抖懒查）**：点击直达对象详情或实例图谱；
     3. **快捷页面跳转**：工作空间列表、动作中心、沙盘、数据连接、发布中心等；
     4. **快捷命令**：新建对话、打开/收起构建助手、切换浅色/海军蓝主题、展开/收起左侧边栏。
3. **建立全站多栏视口预算与 `SideNav` 可折叠机制**：
   - `SideNav.vue` 支持一键折叠为 `56px` 图标导航条（带 Tooltip，记忆偏好；屏幕 `<1280px` 且展开右侧停靠助手时自动折叠，保证主内容区始终享有 `>= 640px` 有效操作宽度）；
   - 重构 `BuildAssistant.vue` 为**真实右侧停靠面板**（`clamp(360px, 28vw, 440px)`，与主内容区并排挤压而非覆盖遮挡，带左边缘拖拽调宽手柄）+ 一键切换“居中放大工作台（`min(920px, 92vw)`）”；
   - 将 `Home.vue`、`Scenarios.vue`、`ObjBehaviorLifecycle.vue`、`ObjectDetail.vue` 中的硬固定像素宽列改造为 `clamp()` + `@container` 自适应断点（如 `Scenarios.vue` 的 KPI 网格改为 `repeat(auto-fit, minmax(136px, 1fr))`，左侧列表与配置栏可折叠切页）。

#### 涉及文件
- 新增：`frontend/src/components/CommandPalette.vue`
- 修改：`frontend/src/layouts/TopBar.vue`、`frontend/src/layouts/SideNav.vue`、`frontend/src/layouts/AppLayout.vue`、`frontend/src/components/BuildAssistant.vue`、`frontend/src/pages/Home.vue`、`frontend/src/pages/ops/Scenarios.vue`、`frontend/src/pages/ontology/parts/object/ObjBehaviorLifecycle.vue`、`frontend/src/pages/objects/ObjectDetail.vue`

---

### WP-U3：智能助手与构建助手对话体验深度设计（回答优先 · 模式辨识 · 证据分层）

#### 代码级痛点定位
1. **告警横幅堆叠挤爆聊天首屏**：`QaUnifiedWorkbench.vue:236-242` 并列放置 7 个 `<a-alert>`，多异常并存时垂直占用超过 240px，直接把对话区挤出视野。
2. **阅读质感与操作便利性不足**：
   - `QaReplyText.vue` 代码块无语言标签与一键复制，Markdown 表格无横向滚动阴影和一键复制 TSV；
   - `QaComposer.vue` 缺 `@` 快捷提及当前本体对象/指标、缺运行中原地切换“停止生成”、缺会话草稿暂存；
   - `QaUnifiedWorkbench.vue:254` 审批模式与自动模式胶囊底色一致，缺乏视觉风险辨识度（自动模式可能自动执行写操作，应有一眼可辨的状态标识）；
   - `QaEmptyGuide.vue` 在图谱请求返回前有短暂空跳，推荐问题缺乏意图视觉区分；
   - `QaInlineTask.vue:88,99` 直接 `<pre>` 裸抛大段原始 JSON，阅读门槛极高；
   - `QaAnswer.vue` 与 `Workbench.vue` 仍残余零售硬编码演示常量（`ACTION = '发放复购召回优惠券'`）。

#### 具体设计方案
1. **顶部单条聚合状态栏（取代 7 个堆叠 Alert）**：
   - `QaUnifiedWorkbench.vue` 顶部仅渲染**最多 1 条紧凑状态条（`height: 36px`）**，按严重级排序（错误 > 任务中断 > 只读预览 > 告警），多于 1 条时右侧展示「另有 N 条提示」可展开弹层，保证聊天正文始终占据 85%+ 首屏高度。
2. **回答优先 + 三层证据渐进展开**：
   - **主聊天流**：聚焦自然语言结论、清晰数据表/图表卡、必要单选澄清卡与待审批动作卡（统一 `13px / line-height 1.72`，单列最佳阅读宽度 `min(740px, 100%)`）；
   - **行内单行过程胶囊**：模型检索/调用工具期间，只展示一条克制的脉冲状态行（如 `正在查询「门店」与「库存」 · 已查 2 项`），回答输出后自动折叠为底部柔和的 `查看执行详情（3 步 · 1.4s）` 入口，不喧宾夺主；
   - **独立“执行详情”抽屉重设计（`QaInlineTask.vue` / `GoalDetail.vue`）**：
     - 顶部：**结果摘要带**（状态徽章 + 核心核验指标 2–4 个等宽数字卡）；
     - 中部：**可视化步骤时间轴**（每步显示自然语言动作、来源标识、耗时、成功/预警圆点，点击单步展开结构化发现表格）；
     - 底部：**原始技术依据折叠区**（保留完整 JSON 供工程排障，配一键复制按钮，默认折叠）。
3. **输入框与富文本能力补齐（`QaComposer.vue` & `QaReplyText.vue`）**：
   - **`@` 语义提及菜单**：在输入框键入 `@` 弹出紧凑浮层（分组显示对象类型、派生指标、可执行动作、计算函数），选中即插入明确业务名称（同时为后端提准，减少手打错字）；
   - **显式模式视觉标识**：审批模式采用品牌蓝柔和胶囊（`<AuditOutlined /> 审批模式`）；自动模式采用琥珀描边胶囊（`<ThunderboltOutlined /> 自动模式 · 授权内执行`），切模式清晰无误触；
   - **停止生成按钮**：流式输出或排队运行中，发送按钮原地切换为高辨识度“停止”按钮（支持 `Esc` 快捷中止）；
   - **草稿自动记忆**：按 `(ontologyId, sessionId)` 自动缓存草稿到 `sessionStorage`；
   - **代码块与表格增强**：`QaReplyText.vue` 为代码块增加顶栏（语言名 + 复制按钮 + 已复制反馈），为表格增加自适应滚动渐变阴影与右上角“复制表格（可粘贴 Excel）”按钮。
4. **构建助手体验同步对齐（`BuildAssistant.vue`）**：
   - 精简 `BuildAssistant.vue` 中 9 处冗长灰字提示（如底部常驻 `Enter 发送 · Shift + Enter 换行` 改为发送按钮 Tooltip）；
   - 构建方案摘要卡升级为**可视化步骤进度条 + 资源分类计数胶囊**（`对象 +2 · 关系 +1 · 指标 +3`），保存成功且存在来源问题时，“返回原问题并查看结果”作为醒目主操作固定吸底展示；
   - 清理 `QaAnswer.vue` 与 `Workbench.vue` 中的零售演示常量。

#### 涉及文件
- 修改：`frontend/src/pages/qa/components/QaUnifiedWorkbench.vue`、`QaComposer.vue`、`QaReplyText.vue`、`QaConversation.vue`、`QaGoalReply.vue`、`QaInlineTask.vue`、`QaEmptyGuide.vue`、`QaAnswer.vue`、`frontend/src/pages/qa/Workbench.vue`、`frontend/src/components/BuildAssistant.vue`

---

### WP-U4：全域本体图谱、实例图谱、Saga 流程画布与 ECharts 双主题重塑

#### 代码级痛点定位
1. **本体总览图谱（`OntologyOverview.vue` + `OverviewInspector.vue` + `GraphCanvas.vue`）**：
   - 顶部工具栏 6 个图层按钮 + 搜索框 + 居中按钮在中屏易折行挤压画布；
   - `GraphCanvas.vue` 缺少当前缩放比例指示（单击还原 100%）、键盘缩放/适配快捷键与中大型图谱小地图；
   - `OverviewInspector.vue:193-215` 选中对象时堆叠 5 个同层级小按钮，视觉主次模糊；且存在 `11px` 徽章字号；
   - 节点色板散落在 `OntologyOverview.vue:525-533` 与 `graphLayout.ts:40-42` 的硬编码 hex 中。
2. **Saga 流程画布运行态辨识度弱（`AutomationCanvas.vue:130-162`）**：
   - `stateColor` 仅处理了失败（红）与阻塞/等待（琥珀），**成功状态（`succeeded`）和运行中状态（`running`）竟然都落成普通灰色边 `GRAY.g6`**，运行回放时无法直观追踪执行进展；
   - 正向主干与右侧补偿/SLA 超时分支缺少泳道区隔，节点内容超过 12 字强硬截断且悬停信息较单薄。
3. **实例图谱微交互可提质（`InstanceGraphWorkspace.vue`）**：
   - 右键菜单（`.instance-menu`）缺少图标、危险操作（“从画布移除”）分隔线与危险态红字提示；缺少一键“导出当前图谱 PNG”与图例说明。
4. **ECharts 双主题默认样式缺失（`EChart.vue` & `AgentAnswer.vue`）**：
   - `EChart.vue:29-34` 未注入暗色/浅色默认 `tooltip`（背景色、边框色、文字色）、`axisLine`、`splitLine`、`legend.textStyle`，且 `AgentAnswer.vue` 重复造轮子硬编码了另一套配色。

#### 具体设计方案
1. **统一 `GraphCanvas.vue` 交互与视觉控制条**：
   - 右下角悬浮控制胶囊统一采用毛玻璃微阴影风格：`[-]` / `[100%（点击重置）]` / `[+]` / `[适配全图]` / `[小地图开关（节点 >12 自动提示）]`；
   - 支持画布聚焦态快捷键：`+ / -` 缩放、`0` 全览居中、`Esc` 清空选中；网格点在 Light/Navy 模式下保持柔和低对比（不抢节点风头）。
2. **全域本体图谱视觉分层（`OntologyOverview.vue` + `OverviewInspector.vue`）**：
   - 对象卡片增加左侧 `3px` 语义竖条（就绪为品牌蓝，待绑定数据源为柔和琥珀）+ 清晰属性/能力计数副行，选中态与关联路径采用高对比高亮 + 非关联节点 `opacity: 0.28` 柔和退隐；
   - 顶部图层开关采用紧凑分组胶囊，中屏以下自动折叠为“图层筛选（6/6）”下拉多选面板，确保工具栏恒定单行 `46px`；
   - `OverviewInspector.vue` 操作区重排为 **1 主按钮（查看对象定义） + 1 常用次按钮（去智能助手提问） + 「推演与账本 ▾」下拉菜单**（内含对象集下推推演、双时态账本、沙盘推演），信息层级瞬间清晰。
3. **Saga 流程画布泳道化与清晰状态语义（`AutomationCanvas.vue`）**：
   - 补齐完整运行态视觉编码：`succeeded`（左侧绿色状态条 + 柔和绿边）、`running`（品牌蓝双px描边 + 轻呼吸动画，尊重 `prefers-reduced-motion`）、`waiting_approval / blocked_*`（琥珀色）、`failed / expired`（红色）、`skipped`（虚线低透明）；
   - 增加轻量泳道标题/虚线分界（左：主流程执行；右：审批转派与逆序补偿），连线选中或已走过路径以品牌蓝实线突出显示。
4. **实例图谱右键菜单与快捷工具打磨（`InstanceGraphWorkspace.vue`）**：
   - 为右键菜单补齐 AntD 线性图标、危险项前加分割线并以 `var(--error)` 标识；顶部工具栏补齐“清空画布 / 导出 PNG”按钮，提升分析汇报效率。
5. **统一 ECharts 双主题视觉引擎（`theme.ts` + `EChart.vue` + `AgentAnswer.vue`）**：
   - 抽离 `buildChartTheme(isDark)`：统一 6 色序列板、浅色/海军蓝自适应 `tooltip`（毛玻璃面板底 + 1px 语义边框 + 等宽数字）、坐标轴与网格线默认色；`EChart.vue` 和 `AgentAnswer.vue` 共用该引擎，所有业务页图表零配置即完美适配双主题。

#### 涉及文件
- 修改：`frontend/src/theme.ts`、`frontend/src/components/EChart.vue`、`frontend/src/components/GraphCanvas.vue`、`frontend/src/components/graphLayout.ts`、`frontend/src/agent/AgentAnswer.vue`、`frontend/src/pages/ontology/OntologyOverview.vue`、`frontend/src/pages/ontology/parts/OverviewInspector.vue`、`frontend/src/pages/ontology/parts/AutomationCanvas.vue`、`frontend/src/pages/ontology/parts/InstanceGraphWorkspace.vue`

---

### WP-U5：全站页面减噪（331 Alert + 126 文案）、弹窗/抽屉三层收敛与高密度表格精修

#### 代码级痛点定位
1. **视觉噪音过载（直接违背 `AGENTS.md` 极简原则）**：
   - 全站 **331 处 `<a-alert>`**（123 个文件），其中 10 个高频页面各含 8–13 个 Alert（`QaReadTaskPanel.vue` 13、`OfficeMaintenance.vue` 12、`Connections.vue` 10、`AutomationDrawer.vue` 9、`QaUnifiedWorkbench.vue` 9 等），另加 **126 处辅助说明段落**与 **29 处 `<InfoTip>`**。大量页面在标题下、表单上方、按钮旁反复解释显而易见的概念。
2. **弹窗与抽屉缺乏统一规范**：
   - **56 个文件存在 80 处裸 `<a-modal>`**（与已有 `FormModal.vue` 并存），宽度、滚动最大高度、脏态徽标、Footer 对齐各不相同；
   - **44 处 `<a-drawer>`** 宽度五花八门（`320 / 640 / 760 / 88vw / 94vw / 100%`），缺乏标准化只读详情抽屉容器。
3. **高频业务列表/表格页的布局与操作体验可显著提级**：
   - `Actions.vue:598-611` 顶栏单行塞入 3 Tab + 2 按钮 + 3 下拉 + 1 搜索框，窄屏杂乱折行；
   - `Workspaces.vue:201-240` 作为平台首页/空间列表缺少即时搜索筛选与空间就绪摘要，表格体验过于朴素；
   - `WorkshopWorkspace.vue:239-243` 的 `action_bar` 即使未勾选任何行也常驻占满整条并铺满置灰按钮，视觉死板。

#### 具体设计方案
1. **制定并落地“四级反馈降噪准则”**：
   - **L1 阻塞/上下文状态**（如只读模式、加载失败）：单页面顶部**最多 1 条**紧凑状态条（附重试/退出操作）；
   - **L2 高危操作确认**（不可逆删除、外部写入、CDC 锁表）：收敛到操作触发时的 `ConfirmActionModal`，不常驻挂在表单页上；
   - **L3 控件级语义**：用清晰的 Label、Placeholder、按钮置灰 Tooltip 与单位后缀直接表达，**优先清减 10 个 Alert 重灾区页面中的静态 `type="info"` 横幅与 126 处冗余灰字说明**；
   - **L4 瞬时反馈**：统一走 `message`。
2. **弹窗与抽屉容器全站收敛**：
   - 将高频新建/编辑表单（`Workspaces.vue`、`Roles.vue`、`ObjectTypesBody.vue`、`DimensionsBody.vue`、`ExternalSystems.vue`、`ApiKeys.vue`、`Actions.vue` 发起动作弹窗等）迁移至 `FormModal.vue`（统一 `standard: 640px` / `wide: 1040px` / `workspace: 1480px`、脏态徽标、防止误点遮罩丢草稿）；
   - 新增标准 `frontend/src/components/layout/DetailDrawer.vue`（统一 `sm: 440px` / `md: 680px` / `lg: 920px` / `full: 100%`、粘性页头操作区、标准滚动体与粘性底栏），逐步收拢 44 处裸 `<a-drawer>`。
3. **高频数据表与业务工作台界面精修**：
   - **`Actions.vue`（动作中心）**：将顶栏拆分为干净的两层——上行：`Tab（带待确认/结果未知角标计数）` + 右侧主操作（`发起动作`、`刷新`）；下行：紧凑筛选栏（动作类型 / 外部系统 / 状态 / 搜索 + 已筛选时出现一键“清除筛选”）；
   - **`WorkshopWorkspace.vue`（业务操作台）**：将常驻的 `action_bar` 升级为**上下文选中操作条**——未勾选行时隐藏或仅保留轻提示，勾选 $\ge 1$ 行时以品牌蓝淡底高亮浮现「已选 N 项 · 批量动作按钮 · 取消全选」，既省垂直空间又强化批量操作感知；
   - **`Workspaces.vue`（工作空间列表）**：补充顶部轻量关键词搜索 + 领域筛选胶囊，在表格行中清晰呈现本体名称、领域胶囊、自动化状态点与一键进入热区；
   - **全站表格微细节统一**：粘性表头（`position: sticky; top: 0`）、数值列右对齐 + `tabular-nums`、空态带明确“立即新建 / 清空筛选”行动按钮。

#### 涉及文件
- 新增：`frontend/src/components/layout/DetailDrawer.vue`
- 修改：`frontend/src/pages/Workspaces.vue`、`frontend/src/pages/ops/Actions.vue`、`frontend/src/pages/qa/pages/WorkshopWorkspace.vue`、`frontend/src/pages/qa/components/QaReadTaskPanel.vue`、`frontend/src/pages/data/Connections.vue`、`frontend/src/pages/ontology/parts/AutomationDrawer.vue`、`frontend/src/pages/ontology/parts/ActionPolicyEditor.vue`、`frontend/src/pages/admin/Roles.vue`、`frontend/src/pages/admin/ApiKeys.vue`、`frontend/src/pages/ontology/ObjectTypesBody.vue`、`frontend/src/pages/ontology/DimensionsBody.vue`、`frontend/src/pages/data/ExternalSystems.vue`

---

### WP-U6：交互主路径零断层、加载/渲染流畅度、`?variant=` 结构原型工作流与 Mock 剥离

#### 代码级痛点定位
1. **交互主路径仍存断层与控件退化**：
   - `Actions.vue:775-801` 发起动作弹窗中，非数值/非布尔参数全部退化为普通 `<a-input>` 文本框，枚举参数与对象引用参数未提供确定性下拉选择控件；
   - 除 `WorkshopFilters.vue` 已具备 `commitPending()` 外，多个含内嵌子项添加的复杂弹窗（`ScenarioDrawer.vue` / `ScenarioStepEditor.vue` / `CollectionFilterEditor.vue` / `AutomationBindingEditor.vue` / `ObjectSetAlgebraModal.vue`）需系统性核查主按钮提交是否自动归并草稿输入。
2. **加载体感与前端运行时性能瓶颈**：
   - `frontend/vite.config.ts:20-23` 无 `manualChunks`，`chunkSizeWarningLimit: 4000`，发版即致全量第三方依赖缓存失效；
   - 全站 9 个页面散落独立 `setInterval`（3s–15s），缺少统一的切后台暂停、防并发重入与指数退避；
   - 全站 74 处 `<a-spin>` 对比仅 3 处 `<a-skeleton>`（如 `AppLayout.vue:93` 切空间时白屏转圈），仅 1 处虚拟滚动；
   - `BuildAssistant.vue:691,713` 等 11 处存在 `{ deep: true }` 监听，其中第 691 行在 `prompt` 每键入一个字符都深度遍历 `history` 并同步写 `localStorage`，长对话输入明显掉帧。
3. **Mock 冗余代码静态打包进生产包**：
   - `frontend/src/mock/` 共 35 个文件 / 6,490 行、被 208 处静态导入，始终打进生产构建产物。

#### 具体实施方案
1. **推广 `commitPending()` 零断层协议 + 补齐确定性输入控件**：
   - 为所有多行/条件/步骤编辑子组件统一实现 `commitPending(): boolean`，在外层 `FormModal` / 抽屉主按钮（应用 / 保存 / 确认执行）触发前自动校验并归并用户已填妥但未点次级“添加”的输入项；
   - 增强 `Actions.vue:775-801` 发起动作弹窗：读取动作参数元数据中的枚举值（渲染 `<a-select>`）、日期/时间（渲染 `<a-date-picker>`）及对象引用（复用 `WorkshopObjectSelect`），彻底告别自由文本盲填。
2. **Vite 分包 + 统一 `usePolling` + 骨架屏与大列表流畅度**：
   - `frontend/vite.config.ts` 配置 `manualChunks`（`vendor-vue`、`vendor-antd`、`vendor-echarts`、`vendor-x6`），收紧 `chunkSizeWarningLimit` 至 `1200`；
   - 封装 `frontend/src/composables/usePolling.ts`（串行 `setTimeout` + `AbortSignal` + `document.hidden` 自动挂起/切回即刷 + 连续失败指数退避 + `workspaceEpoch` 变更自动取消），统一替换全站 9 处 `setInterval`；
   - 为 `AppLayout.vue`、`CatalogPage.vue`、`DetailPage.vue`、`QaUnifiedWorkbench.vue`、`WorkshopWorkspace.vue` 提供与真实布局等高的轻量骨架屏，消灭首屏加载跳动；
   - 对长会话（`QaConversation.vue` 超 40 轮分页折叠）与大表引入轻量虚拟列表；将 `BuildAssistant.vue:691` 改为防抖持久化且去掉对 `history` 的 `{ deep: true }` 监听。
3. **关键复杂工作区 `?variant=` 结构原型对比工作流（遵循 `C:/Users/15827/.codex/skills/prototype/UI.md`）**：
   - 封装共享开发态 `<PrototypeSwitcher>`（仅 `import.meta.env.DEV` 渲染，生产构建 Tree-Shake 为 0 字节，底部高对比度胶囊支持 `← / →` 键盘切换与 `?variant=` URL 分享）；
   - 针对平台最核心、信息密度最高的 **3 个工作区**，在真实路由、真实顶栏、真实数据上下文下提供 3 套**真正结构迥异**的原型供你浏览器点选（择优融合后收敛入正式代码，同时顺带拆解千行组件）：
     1. **本体总览图谱（`OntologyOverview.vue`，1,637 行）**：
        - `Variant A（沉浸画布 + 浮动工具胶囊 + 选中滑出检视器）`：默认全幅展示全域拓扑，点击节点才滑出右侧检视器；
        - `Variant B（三栏架构师视图：左对象树 + 中画布 + 右紧凑检视器）`：面向 30+ 对象中大型本体的高频定位与浏览；
        - `Variant C（画布 / 能力矩阵双态切换视图）`：以“对象 × 动作/函数/指标/数据源就绪度”矩阵表与图谱一键切换，工程查缺一目了然。
     2. **智能助手统一工作台（`QaUnifiedWorkbench.vue`）**：
        - `Variant A（单列沉浸对话 + 左侧可折历史 + 证据抽屉）`：极致专注回答阅读；
        - `Variant B（左右并置双画布：左 55% 回答流 + 右 45% 固定证据/图表/审批面板）`：高频问数与审批零抽屉开关；
        - `Variant C（顶部上下文能力速览条 + 居中精简对话流）`：一眼可见当前本体可用指标与对象，随时点选带入提问。
     3. **动作中心（`Actions.vue`）与业务操作台（`WorkshopWorkspace.vue`）**：
        - `Variant A（双层清爽筛选 + 主表 + 右侧可调宽审批检视栏）`；
        - **Variant B（全宽多列数据表 + 点击行滑出 `DetailDrawer` 审批抽屉）**：彻底解放宽表展示；
        - `Variant C（待确认 / 结果未知专注审批队列）`：面向高频审批人的键盘化快速核对与一键处理。
4. **前端 `src/mock/` 懒加载剥离与减债**：
   - 将纯 TypeScript 类型定义抽离至 `frontend/src/types/`；
   - 35 个文件 / 6,490 行离线 Mock 数据改为 `VITE_API_MODE === 'mock'` 条件动态导入（或按你的确认直接清理），让生产包彻底轻装。

#### 涉及文件
- 新增：`frontend/src/composables/usePolling.ts`、`frontend/src/components/PrototypeSwitcher.vue`（仅 DEV）、`frontend/src/types/`
- 修改：`frontend/vite.config.ts`、`frontend/src/layouts/AppLayout.vue`、`frontend/src/components/layout/CatalogPage.vue`、`DetailPage.vue`、`frontend/src/pages/ops/Actions.vue`、`frontend/src/pages/qa/scenarios/ScenarioDrawer.vue`、`frontend/src/components/CollectionFilterEditor.vue`、`frontend/src/components/BuildAssistant.vue`、`frontend/src/pages/ontology/OntologyOverview.vue`、`frontend/src/pages/qa/components/QaUnifiedWorkbench.vue`、`frontend/src/pages/qa/pages/WorkshopWorkspace.vue` 及 9 处 `setInterval` 与引用 `@/mock` 的模块

---

### 6.7 UI 设计验收清单（待获测试授权后经真实浏览器逐项核验）

> 遵循 `AGENTS.md` 测试授权约束：以下验收项均在**获得你明确允许后**，通过真实浏览器双主题（浅色 `#1f5fd1` & 海军蓝 `#2563EB`/`#212D4B`/`#19233C`）与多视口（`1280×800`、`1440×900`、`1920×1080`、`<768px`）真页面走查并辅以 `frontend/scripts/check-*.mjs` 与 `npm run shot` 截图回归核验。

1. **视觉一致性**：双主题下 0 处硬编码色值脱节、ECharts Tooltip 与 X6 图谱节点文字对比度达标、聊天全路径统一 `13px` 正文、全站无 `<12px` 微缩字。
2. **布局与视口预算**：`1280×800` 下顶栏恒定单行 `52px` 不折行；打开右侧停靠构建助手时主内容区不被遮死；`Home` / `Scenarios` / `Actions` / `OntologyOverview` 无横向溢出错位。
3. **信息信噪比**：首页与核心工作区无多条 Alert 垂直堆叠挤屏，静态解释文案显著精简，操作意图通过布局/图标/状态自然可读。
4. **交互零断层**：`Ctrl+K` 键盘闭环畅通；助手 `@` 提及、停止生成、代码块/表格复制、审批/自动模式辨识无误；所有表单主按钮自动归并草稿输入，枚举/对象引用均为确定性选择控件。
5. **性能与流畅度**：`dist/` 完成 vendor 拆包且不含离线 Mock 体积；切后台标签页 Network 0 轮询；切换工作空间与打开核心列表页无白屏跳动。

---

## 7. 推荐执行批次与待确认项

为了控制改动半径、每批都可独立验收与回滚，建议按以下 **4 个迭代波次**推进：

- **第 1 波（体感跃升 · AI 提速 + 稳底盘 + UI 视觉净化与助手精雕）**：
  - `WP-0`（基线锁定）
  - `WP-S1`（去串行 Embedding + 只读工具并发）+ `WP-S2`（`fast_model` 路由 + Prefix Cache 对齐）
  - `WP-B1`（去 `NullPool` / `to_regclass` / 扫表发号）
  - `WP-U1`（设计系统净化与双主题令牌统一）+ `WP-U3`（智能助手与构建助手体验精雕）
- **第 2 波（AI 准度跃升 + 壳层/画布/减噪全面升级）**：
  - `WP-A1`（`pgvector` 持久化检索 + 实体锚定补齐）+ `WP-A2`（动态工具裁剪 + 证据账本）+ `WP-S3`（快路径 + 全路径真流式）
  - `WP-U2`（顶栏减负 + `Ctrl+K` 语义命令面板 + 多栏视口预算）+ `WP-U4`（全域图谱/实例图谱/Saga 画布 + ECharts 双主题引擎）+ `WP-U5`（Alert/文案减噪 + 弹窗/抽屉/表格规范）
- **第 3 波（生产多实例扩展 + 零断层与工程体验收口）**：
  - `WP-B2`（DuckDB 向量化 + 两级图谱缓存）+ `WP-B3`（API/Worker 彻底解耦 + PG `LISTEN/NOTIFY` + `/metrics` + `trace_id` + TTL）
  - `WP-A3`（Goal 端到端评测 + 反馈闭环）
  - `WP-U6`（零断层表单 + Vite 分包/`usePolling`/骨架屏 + 3 个核心页面 `?variant=` 结构原型对比）
- **第 4 波（中长期结构减债与交付完整度）**：
  - `WP-B4`（Delivery 全资产覆盖 + 后端巨型文件拆分）
  - `WP-U6` 收尾（按你选定的 `?variant=` 原型合入正式代码、拆解千行前端组件、完成 `src/mock/` 剥离）

### 开始实施前请确认
1. **首批优先方向**：希望按上面的 **第 1 波** 齐头并进，还是先集中打透某一条主线（例如**先做 UI 设计优化并出核心工作区的 `?variant=` 原型给你挑**，或**先做 AI 速度 + 准确率**）？
2. **结构原型范围（`WP-U6`）**：上面列出的 3 个 `?variant=` 结构对比原型（本体总览图谱 / 智能助手工作台 / 动作中心与操作台），是否先挑其中 1–2 个打样，还是 3 个都做对比？
3. **数据库迁移窗口**：`WP-A1`（`pgvector` 持久化向量表）和 `WP-A3`（Goal 评测存储）涉及新增 Alembic 增量迁移，是否允许按仓库既有模式一并设计迁移脚本？
4. **当前未提交工作树（`WP-0`）与离线 Mock（`WP-U6`）**：直接在现有工作树上叠加改动还是先整理提交基线？`VITE_API_MODE=mock` 离线演示模式是否仍需保留（决定懒加载隔离还是直接移除）？
