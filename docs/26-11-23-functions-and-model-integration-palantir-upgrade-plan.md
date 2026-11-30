# 函数引擎与多模型集成升级实施方案（对标 Palantir Foundry / AIP）

> **文档定位**：本文档面向仁谷本体平台（FastAPI + PostgreSQL 17 + DuckDB + Vue 3），深度诊断当前函数模块与模型接入层显得“简单、割裂”的架构根因，系统拆解 **Palantir Foundry / AIP** 如何将函数（Functions）与异构模型（传统 ML、深度学习、运筹优化、商业/私有大语言模型、多模态与向量模型）统一封装并供给 AI Agent 与业务应用使用，并给出立足本仓现有架构、无需引入重型基础设施即可落地的**全栈升级实施方案**。  
> **配套文档**：
> - 平台非权限总优化方案：[26-11-23-platform-optimization-plan.md](./26-11-23-platform-optimization-plan.md)
> - 助手与后台体感性能优化：[26-11-23-perceived-performance-and-assistants-deep-dive.md](./26-11-23-perceived-performance-and-assistants-deep-dive.md)
> - AI 思考过程透明化与可纠偏循环：[26-11-23-agent-reasoning-trace-and-steerable-loop-design.md](./26-11-23-agent-reasoning-trace-and-steerable-loop-design.md)
> - 安全、权限与生产部署审计：[26-11-23-security-permission-and-deployment-audit.md](./26-11-23-security-permission-and-deployment-audit.md)
>
> **状态说明**：本文档为纯架构与实施方案设计，尚未改动业务源码，也未运行任何自动化测试或验收（遵循 `AGENTS.md` 测试授权边界）。

---

## 1. 现状深度诊断：已有的好底子 vs 为什么用起来显得“很简单”

通过对 `backend/app/modules/functions/`、`backend/app/modules/admin/model_settings.py`、`backend/app/modules/integration/action_edits.py`、`backend/app/modules/qa/`、`backend/app/modules/machine/tools.py` 及前端 `frontend/src/pages/{functions,admin}/` 全栈源码的核查，当前平台在函数层**其实已经具备了不错的骨架基础**，但“最后一公里”的模型注册、协议适配、多步逻辑编排与消费端语义绑定存在 6 处关键断层，导致外部感知停留在“写几行简单 Python 或单个 Prompt 的小工具”。

### 1.1 已有可复用的工程资产（无需推倒重来）

| 已有资产 | 关键源码位置 | 当前已具备的能力 |
|---|---|---|
| **四类运行模式骨架** | `functions/schemas.py:36`、`functions/service.py:28-33` | 已区分 `local`（本地 Python）、`llm`（AI 语义函数）、`remote_http`（同步远程）、`remote_job`（异步长任务） |
| **本体 SDK (`ont`) 与内置算法库 (`algo`)** | `functions/ontology_sdk.py`、`functions/algo_lib.py` | 支持对象查询/聚合/对象集代数/双时态时间线/条件求值/跨函数编排 `ont.call_function`，内置排产、背包、加权评分、线性回归、最短路等确定性算法 |
| **函数驱动动作编辑原语 (`ont.edit`)** | `functions/ontology_sdk.py`、`integration/action_edits.py:260-318, 957-1052` | 已支持函数返回 `ont.edit.create/modify/delete/link/unlink/batch` 并由动作引擎编译为受控写回 |
| **独立版本、变更单与持久化回执** | `functions/models.py` (`FnVersion`/`FnInvocation`/`FnJob`)、`functions/jobs.py` | 已具备语义版本、回滚、CR 发布集成、异步任务幂等提交、加密 I/O、进度轮询与取消对账 |
| **安全网络出站基础** | `functions/remote.py:42-90` | 已实现 DNS IP Pinning、CIDR 白名单与 `httpx` 受控连接，可作为统一模型网关的安全底座 |
| **多端契约导出基础** | `static/capabilities.py`、`machine/tools.py`、`delivery/{sdk,python_sdk}.py` | 已能将已发布函数导出为能力目录、MCP / OpenAI Tools 与 TypeScript / Python OSDK |

### 1.2 导致函数显得“简单”且难集成各类模型的 6 大核心断层

1. **模型注册层极度贫瘠且彻底割裂（最大架构瓶颈）**：
   - **LLM 被硬编码锁死为 2 个全局槽位**：`admin/model_settings.py:27-28` 仅支持 `Usage = Literal["qa", "ontology"]`，且驱动写死为 `openai`（兼容）和 `ollama`。系统无法登记多个异构模型（例如“强推理模型 / 极速低价分类模型 / 视觉多模态 VLM / 专业代码模型 / Reranker”）并按任务按需路由。
   - **Embedding 向量模型藏在环境变量里**：`core/config.py:45` 的 `QA_EMBEDDING_MODEL` 在管理后台 `ModelSettings.vue` 完全不可见；`qa/semantic_retrieval.py:22-48` 仅在单进程内存中用 2048 条 `OrderedDict` 临时缓存元数据向量，重启即丢，也未向对象实例或函数开放语义检索能力。
   - **传统 ML / 深度学习 / 运筹优化 / CV 等外部模型沦为“隐形环境变量”**：`functions/remote.py:92-110` 要求通过环境变量 `RENGU_FUNCTION_TARGETS` 手写整段 JSON 注册远端目标——**零管理 UI、零连接测试、零健康状态、零版本切换、改一次必须 SSH 改 `.env` 并重启全套服务**。
2. **远程计算强行绑定私有信封，99% 的真实模型服务无法直连**：
   - `functions/remote.py:165, 189` 写死了专有协议：请求必须为 `{"functionId", "version", "revision", "input"}`，响应必须严格为 `{"revision", "output"}`，且单次响应硬截断在 `MAX_BYTES = 64 KiB`（`remote.py:180`）。
   - 市面上几乎所有真实模型服务端（Triton / KServe v2、TorchServe、BentoML / FastAPI sklearn / XGBoost / Prophet、vLLM、HuggingFace TEI、PaddleOCR、阿里云 PAI-EAS、AWS SageMaker、Dify / 内部算法 API）都不可能原样吐出 `{"revision", "output"}`。**缺少 Model Adapter（协议适配器 + 请求/响应字段映射）**——讽刺的是，本仓库 `integration/http_mapping.py` 已经为动作写过映射器，函数与模型层却完全空白。
3. **`runtimeMode="llm"` 只是“单轮静态 Prompt 封装”，远非 Palantir AIP Logic**：
   - `functions/llm_runtime.py:45` 只能从 `qa` / `ontology` 二选一，不能选定具体模型，无降级备选模型（Fallback），无思考预算控制，不支持多模态（图片/文档/PDF）输入。
   - `contextBindings`（最多 8 条）是调用前一次性静态拼装的文本快照，**LLM 执行期间不能主动调用工具**（无法动态查本体对象、无法在推理中途调用 ML 预测模型或 `algo` 运筹算法、无法做条件分支与对象集循环、无法链式编排多步思考）。
4. **本地 Python 沙箱无法承载真正的算法/ML 代码，且缺少对象集批量计算能力**：
   - `functions/runtime.py` 是纯 Python AST 逐节点解释器，**不能导入 `numpy / pandas / scipy / scikit-learn / ortools`** 等科学计算与轻量推理库；重逻辑放进主进程还会阻塞事件循环并引发 OOM/ReDoS 风险（详见安全审计 `S-07` / `A-03`）。
   - 入参缺乏 **Object / ObjectSet 原生一等类型与批量向量化执行（Batch Scoring）**，业务往往只能传单个字符串 `object_id`、函数内部逐条查库再逐条调模型，性能呈 N+1 崩塌。
5. **消费端断层：无派生属性、函数动作隐蔽、AI 助手对函数的发现靠“猜”**：
   - **无函数派生属性（Function-Backed Derived Properties）**：`static/models.py:206-250` 的 `Property` 仅支持物理表列映射，模型算出的“流失概率 / 预测交期 / 异常评分”无法作为对象一等属性展示在对象列表、详情页与图表上。
   - **AI 助手对函数的感知过于原始**：`qa/ontology_subgraph.py:585` 的 `_infer_function_objects()` 居然靠参数名和标题正则去**猜测**函数绑定了哪个对象类型！`qa/discovery_ai.py:268-278` 也只给智能助手暴露了一个光秃秃的通用 `invoke_function(id, version, input)`，缺少能力分类（预测 / 优化 / 抽取 / 分类 / 动作推演）、绑定对象、耗时级别、自动版本解析及异步长算力 `submit_function` 支持。
6. **缺少评测与回归闭环（无 AIP Evals）与现代开发体验**：
   - 没有 Golden 测试集、没有多模型同题横向对比（准确率 / Schema 合法率 / P95 延迟 / Token 成本）、没有函数发版前自动回归门禁；调试器缺乏对象选择器、代码补全与 `ont.edit` 变更预览。

---

## 2. Palantir Foundry / AIP 是如何做函数与多模型集成的

Palantir 的核心竞争力**不是自己造某一个大语言模型**，而是用 **Ontology（本体）作为语义与安全中间层**，把“异构模型接入”、“确定性业务逻辑”、“LLM 编排逻辑”和“业务/AI 消费端”彻底解耦又无缝串联。

### 2.1 整体分层架构图

```mermaid
flowchart TB
    subgraph L1["1. 异构模型统一接入层（Model Abstraction Layer）"]
        M1["商业与私有 LLM / VLM\n(OpenAI / Claude / Gemini / vLLM / Ollama)"]
        M2["传统 ML 与深度学习模型\n(XGBoost / PyTorch / ONNX / Triton / PAI)"]
        M3["运筹优化与物理仿真\n(OR-Tools / Gurobi / 离散仿真容器)"]
        M4["向量与重排模型\n(Embedding / Rerank / OCR)"]
        AD["Model Adapter 统一协议适配层\n(输入输出 Schema · 批处理 · 密钥 · 路由 · 限流 · 降级)"]
        M1 --> AD
        M2 --> AD
        M3 --> AD
        M4 --> AD
    end

    subgraph L2["2. 本体函数编排层（Kinetic / Functions Layer）"]
        F1["Functions on Objects (FOO)\nTypeScript / Python OSDK 确定性代码\n支持 ObjectSet 批量读写与 ont.edit"]
        F2["Model-Backed Functions\n模型注册即自动生成强类型只读函数\n支持特征自动从本体装配"]
        F3["AIP Logic（多步工具编排函数）\nQuery -> Call ML/Algo -> Use LLM(Tools)\n-> Branch/Loop -> Stage Action"]
        F4["Compute Modules（隔离重算力容器）\n承载 C++/GPU/科学计算/长耗时作业"]
        AD --> F1
        AD --> F2
        AD --> F3
        AD --> F4
    end

    subgraph L3["3. 评测、治理与契约层（Governance & AIP Evals）"]
        G1["统一语义注册表 & 能力目录\n(绑定对象类型 · 能力标签 · 版本 · 成本/延迟等级)"]
        G2["AIP Evals 评测套件\n(测试集 · 多模型 A/B 对比 · 回归门禁)"]
        G3["安全与权限交集\n(RLS 行过滤 · 字段脱敏 · 数据出境策略 · 审计回执)"]
        F1 --> G1
        F2 --> G1
        F3 --> G1
        F4 --> G1
        G1 --> G2
        G1 --> G3
    end

    subgraph L4["4. 全链路消费层（Consumers）"]
        C1["AI 智能助手 / AIP Agent\n自动发现并串联 ML预测 + 运筹优化 + LLM解释 + 动作提案"]
        C2["Function-Backed Actions\n复杂多对象计算写回 + Dry-Run 预览 + 审批闭环"]
        C3["Function-Backed Properties\n对象派生计算列（实时/缓存风险分、预测交期）"]
        C4["规则自动化 / 应用画布 / 外部 MCP & OSDK"]
        G3 --> C1
        G3 --> C2
        G3 --> C3
        G3 --> C4
    end
```

### 2.2 Palantir 五大关键设计原则（值得本平台精准吸收的精髓）

1. **一切模型皆有统一契约（ModelAdapter + Live Deployment）**  
   在 Palantir 中，无论是平台内训练的 Scikit-learn/PyTorch 模型，还是外部托管的 SageMaker / Triton / vLLM / 第三方行业算法 API，都通过 **`ModelAdapter`** 封装为统一接口：屏蔽底层认证方式、HTTP/gRPC 协议与 JSON 字段格式，对外只暴露**标准化的 `Input Schema`、`Output Schema`、版本（Revision）、健康状态与延迟 SLA**。外部模型接入称为 **External Model / Direct Deployment**，底层通信细节与上层业务代码彻底隔离。
2. **k-LLM 模型无关主义（Model-Agnostic / k-LLM）**  
   Palantir 从不把平台绑死在 1~2 个全局模型上。每个 AIP Logic 函数、每个 Agent、甚至同一个多步流程中的不同节点，都可以按场景自由选择模型：简单分类/抽取用高速小模型（毫秒级、低成本），复杂因果推演用强推理模型，图纸/单据解析用多模态 VLM，且支持**主模型失败/限流时自动切备选模型**，并通过 **AIP Evals** 用真实业务样本对比换模型后的准确率变化。
3. **函数是“确定性代码 + ML 数值模型 + LLM 语义推理”的混合胶水**  
   Palantir 最强的一点不是让 LLM 直接算一切，而是**把 LLM 放在它最擅长的语义理解与编排层，把数值预测与组合优化交给确定性函数和 ML 模型**：
   - 在 Python/TS 函数（FOO）里：直接从本体拉取 `ObjectSet` → 拼装特征向量 → 调用 ML 预测模型拿到量化概率 → 调用运筹求解器算最优排程 → 返回 `ont.edit` 动作提案。
   - 在 AIP Logic 函数里：以低代码/可视化 Block 方式串联 `Retrieve Objects` → `Execute Function / Model` → `Use LLM (with Ontology Tools)` → `Conditional / Loop` → `Apply Action (Draft)`，**把 AI 工作流本身发布成一个有版本号、强类型入出参的标准本体函数**。
4. **Compute Modules 解决重算力与生态依赖隔离**  
   对于需要 `numpy/pandas/scipy/ortools`、专有求解器、视觉推理或长耗时仿真的场景，Palantir 不把它们塞进核心 API 进程，而是通过 **Compute Modules** 隔离为独立的无状态/异步执行单元，通过标准函数契约向本体暴露为同步函数或异步作业（Job）。
5. **“一处发布，四处消费”——特别强调给 AI Agent 用的工具语义**  
   一旦某个模型被封装成函数并发布，它自动同时具备 4 种身份：
   - **AI Agent 的强类型 Tool**：附带绑定对象类型、适用场景说明、参数枚举和 Few-Shot 示例，Agent 在推理时自主决定“先查对象 → 调预测函数 → 调优化函数 → 起草动作”；
   - **对象类型的派生属性（Function-Backed Property）**：直接在对象表和详情卡片上显示实时预测值；
   - **动作的执行引擎（Function-Backed Action）**：让动作不再局限于静态字段赋值，而是运行完整算法生成多对象级联编辑；
   - **自动化与规则引擎节点（Automate）**：事件触发后自动跑模型推理并生成告警或审批单。

---

## 3. 仁谷本体平台 vs Palantir 逐维差距矩阵与“轻量化平替策略”

仁谷平台采用 **FastAPI + PostgreSQL 17 + DuckDB + Vue 3**，定位于可控部署的企业级本体平台，**绝不能照搬 Palantir 的重型 K8s/Spark/Apollo 全套基建**。下表逐维对标差距，并给出契合本仓技术栈的**轻量化高性价比平替方案**：

| 维度 | Palantir Foundry / AIP | 仁谷平台现状 | 核心差距 | 仁谷轻量化平替策略 |
|---|---|---|---|---|
| **1. 模型资产注册** | Modeling Objectives + External Models + Live Deployments | 仅 2 个 LLM 全局槽位 (`qa`/`ontology`) + 隐藏 `.env` JSON (`RENGU_FUNCTION_TARGETS`) | 无法可视化接入多 LLM、Embedding、Rerank、ML/DL、CV、运筹服务 | 数据库化 **Model Registry（模型中心）**，平台共享+本体私有双层可见，Fernet 密文凭据 + 连通性自检 |
| **2. 协议适配** | `ModelAdapter` 屏蔽异构推理协议 | 写死 `{functionId, version, revision, input}` ↔ `{revision, output}` 且限 `64 KiB` | 无法直连 Triton/KServe、FastAPI ML、PAI、vLLM、OCR 等标准服务 | 内置 **6 种开箱适配器** + 声明式 **JSONPath/模板映射器**（复用 `http_mapping.py` 理念），放宽受控上限 |
| **3. 模型即函数** | 注册模型一键绑定为强类型函数 | 需运维改 `.env` + 手工建函数 + 手写 Schema | 接入链路长达 5 步，业务无法自助使用模型 | 模型注册后**一键生成 Model-Backed Function**，并在 Python SDK 新增 `ont.call_model()` 与 `ont.semantic_search()` |
| **4. AI 语义编排** | **AIP Logic**（多步 Block + LLM Tools + 循环/分支 + k-LLM） | `runtimeMode="llm"` 仅单轮固定 Prompt + 静态 `contextBindings` | LLM 不能动态调本体/调 ML 模型，不能多步编排，不能自由选模型 | 升级 `runtimeMode="llm"` 为 **Logic Flow v2**（自由选模型/降级链 + 动态工具白名单 + 多步顺序/分支/循环块 + 多模态） |
| **5. 重计算与算法库** | Python OSDK 容器 + **Compute Modules** | 纯 AST 解释器，无 `numpy/pandas/ortools`，共享主进程风险大 | 复杂特征工程与数学优化写不了，容易拖死主进程 | 保留毫秒级 AST 沙箱（修 OOM/ReDoS）+ 新增可选 **`sandbox_py` 受控隔离 Worker 池**（独立进程/容器，白名单开放 `numpy/pandas/scipy/ortools`） |
| **6. 批量对象计算** | 原生 `ObjectSet` 入参 & 向量化批处理 | 仅标量 `object_id: str`，逐条查库调用 | 批量预测/排产存在严重 N+1 延迟 | 引入 **`ObjectRef` / `ObjectSetRef`** 一等函数参数类型与 `ont.call_model_batch()` |
| **7. 对象派生属性** | Function-Backed Derived Properties | `Property` 仅映射物理列 | 模型预测/健康分无法直接挂到对象视图与列表中 | 为 `Property` 新增 `source_kind="derived_function"`（按需计算 + TTL 缓存 + 批量折叠求值） |
| **8. AI Agent 工具发现** | AIP Agent Studio 强类型工具绑定 + 语义路由 | `_infer_function_objects` 靠标题猜；`discovery_ai` 只给通用 `invoke_function` | AI 选不准函数、填错版本号、问答模式无法触发异步长算力模型 | 函数增加显式语义元数据（绑定对象/能力标签/成本等级）；子图召回后动态展开为**强类型专用工具**并打通异步进度回推 |
| **9. 评测与回归** | **AIP Evals**（测试集 + 多模型 A/B + 指标看板） | 仅有单条手动试运行 (`sampleIn`) | 改 Prompt 或换模型全靠人工盲测，上线心里没底 | 轻量 **Function Evals**：Golden 测试集 + 同题多模型对比（Schema 合法率/断言得分/P95 延迟/Token 成本） |

---

## 4. 核心升级方案（6 大工作包 `WP-FM1` ～ `WP-FM6`）

所有升级严格遵守 `AGENTS.md` 通用本体边界：**不按具体行业或演示本体写硬编码分支**，一切能力由已发布本体定义、模型注册表与权限交集驱动。

---

### `WP-FM1`：统一模型资产注册中心与协议适配器（Model Hub + Adapters）

> **目标**：彻底消灭 `admin/model_settings.py` 的“2 槽位硬编码”和 `RENGU_FUNCTION_TARGETS` 环境变量黑盒，建立统一、可视化、安全可控的企业模型资产注册中心。

#### 1. 支持的 5 大模型类型（`modelKind`）

| `modelKind` | 覆盖场景 | 开箱即用内置协议适配器（`adapterType`） |
|---|---|---|
| `llm` | 对话、推理、结构化抽取、视觉多模态（VLM）、代码生成 | `openai_chat`（兼容 DeepSeek / Qwen / vLLM / OneAPI / Azure）、`anthropic_messages`、`ollama_chat`、`dashscope` |
| `embedding` | 对象文本向量化、知识库检索、函数内 `ont.semantic_search` | `openai_embeddings`、`ollama_embeddings`、`tei_embeddings`（HuggingFace TEI） |
| `rerank` | 知识召回与对象检索精排 | `cohere_rerank`（兼容 BGE-Reranker / Jina / DashScope） |
| `ml_sync` | 传统 ML/DL 实时预测（流失、需求、风控、缺陷 CV、OCR、异常检测） | `kserve_v2`（Triton / Seldon / TorchServe）、`rest_mapped`（**自定义 JSON 模板映射，适配任意 FastAPI / BentoML / PAI-EAS / 内部算法 API**）、`rengu_envelope_v1`（向下兼容现有 `remote_http`） |
| `compute_async` | 运筹排产求解（OR-Tools / Gurobi）、物理仿真、大批量离线推理 | `rengu_job_v1`（向下兼容现有 `remote_job` + `FnJob`）、`rest_async_poll`（自定义提交/轮询/取消映射） |

#### 2. 关键工程能力设计

- **双层作用域与权限隔离**：
  - **平台共享模型**（`scope="platform"`，由平台管理员在管理中心注册）：如公司统一采购的 DeepSeek / Qwen / Embedding 集群，本体可按策略授权引用，不暴露底层 API Key。
  - **本体私有模型**（`scope="ontology"`，带 `ontology_id` 与 PG RLS 隔离）：由特定本体所有者接入该业务域专有的预测/排产/CV 模型服务。
- **向下兼容平滑迁移**：
  - 现有 `model:qa`、`model:ontology` 自动映射为模型中心的两个**默认路由别名（Routing Profile）**：`default_qa`、`default_ontology`，外加新增 `default_fast`（轻量分类/路由）、`default_reasoning`（复杂推演）、`default_vision`（多模态）、`default_embedding`、`default_rerank`。
  - 既有 `.env` 中的 `RENGU_FUNCTION_TARGETS` 保留只读回退解析，确保老版本函数快照升级零中断。
- **通用声明式协议适配器（`rest_mapped`）**：
  - 借鉴本仓 `integration/http_mapping.py` 的有界映射思想，升级支持受控嵌套路径（如 `$.input.features` → `$.instances[0]`，响应 `$.predictions[0].score` → `$.output.riskScore`），并支持响应体上限按模型配置（默认 `1 MiB`，上限 `10 MiB`，流式限额防 OOM，替代原来写死的 `64 KiB`）。
- **企业级稳定性与数据治理（衔接安全审计 `S-01` / `A-04` / `A-06`）**：
  - **密钥加密**：所有凭据（Bearer / Custom Header / Basic / HMAC 签名密钥）使用已有 Fernet 密文入库，前端脱敏只显示末尾 4 位，不落日志。
  - **SSRF 防护**：复用 `functions/remote.py` 的 DNS 解析 IP Pinning + 全局/模型级 CIDR 白名单，默认禁止访问云元数据 `169.254.169.254` 及未授权内网段。
  - **数据出境/分级标签（`dataBoundary`）**：模型可标记 `internal_only`（内网私有部署）或 `external_cloud`（外部公有云）。当对象属性标记了 `is_sensitive=True` 时，若目标模型为 `external_cloud`，执行网关自动执行**字段脱敏/占位符替换或按策略拦截**，彻底堵住敏感业务数据泄露给公网模型通道的风险。
  - **自动降级与熔断（Fallback Chain）**：每个模型端点支持配置 `fallbackModelKey`、并发上限、超时及滑动窗口熔断；主模型 429/5xx 时无缝切至备用通道并在调用回执中记录实际执行模型。
  - **一键自检（Test Connection）**：管理页支持用样例输入直接探活并回显延迟、HTTP 状态、映射后输出与字段校验结果。

---

### `WP-FM2`：模型即函数（Model-Backed Functions）与 `OntologySdk` 增强

> **目标**：让“接入一个模型 → 挂到本体上 → 在代码与 AI 中调用”从 5 步重运维操作缩短为 1 分钟闭环。

#### 1. 模型一键生成强类型函数（`runtimeMode="model_binding"`）

在模型中心注册一个 `ml_sync` 或 `compute_async` 模型（例如 `demand_forecast_xgb`）并填写其输入/输出 Schema 后，提供**“生成本体函数”**按钮，自动创建绑定该模型的强类型函数，支持两种绑定层次：
- **直通模式**：函数入参与模型输入一一对应，零代码即可发布给 AI 助手和 MCP 使用。
- **特征映射模式（Feature Mapping）**：直接绑定一个目标对象类型（如 `Product` / `Order`），声明“函数只收 `objectId`（或 `objectIds` 列表），执行前由平台自动读取对象属性及 1 跳关联聚合指标，映射拼装为模型特征字典，再调用模型并返回结果”。**让 AI 助手调用预测模型时只需传一个对象 ID，无需自己先查十几个字段再手拼特征向量！**

#### 2. Python 本体 SDK (`ont`) 升级：多模型混合编排

在 `functions/ontology_sdk.py` 中新增 3 组一等能力，让一个 Python 函数就能优雅串联“本体图谱 + 向量检索 + 传统 ML 模型 + 运筹算法 + LLM 语义解释”：

```python
# 示例：通用混合编排函数（纯概念示范，完全由当前本体定义驱动）
def assess_and_recommend(target_id: str) -> dict[str, Any]:
    # 1. 本体取数与图谱关联（自动遵循调用者 RLS 与字段脱敏）
    obj = ont.get_object("WorkOrder", target_id)
    related = ont.get_links("WorkOrder", target_id, direction="both", limit=50)

    # 2. 调用已注册的传统 ML 预测模型（经过 ModelAdapter，自动脱敏/熔断/审计）
    pred = ont.call_model(
        "delay_risk_xgboost",
        {"qty": obj["quantity"], "related_cnt": len(related), "lead_days": obj["leadDays"]},
    )

    # 3. 利用 PG17 pgvector + 已注册 Embedding 模型做相似历史案例语义检索
    similar_cases = ont.semantic_search(
        "IncidentRecord",
        query=obj.get("description", ""),
        top_k=5,
        filters={"status": "resolved"},
    )

    # 4. 仅在风险超过阈值时，调用快速 LLM 归纳处置建议（k-LLM 按需触发，省成本提速度）
    advice = None
    if pred["delayProb"] >= 0.7:
        advice = ont.call_model(
            "qwen_fast_json",
            {
                "prompt": "结合历史案例给出简明处置建议",
                "risk": pred,
                "cases": similar_cases,
            },
        )

    return {"delayProb": pred["delayProb"], "similarCases": similar_cases, "advice": advice}
```

新增 SDK 原语清单：
1. `ont.call_model(model_key, payload, *, version=None, timeout_s=None)`：调用任意已注册且对当前本体授权的模型（同步 ML / LLM / Rerank），自动计入 `FnInvocation` 血缘与耗时拆解。
2. `ont.call_model_batch(model_key, items: list[dict], *, max_concurrency=8)`：自动按模型适配器支持情况合并为单次 Batch HTTP 请求（如 KServe v2 批量张量或 OpenAI batch embeddings），消除循环 N+1 瓶颈。
3. `ont.semantic_search(object_type, query, *, fields=None, top_k=10, filters=None, min_score=0.5)`：基于 **PostgreSQL 17 `pgvector`**（无需另起 Milvus/Qdrant 等额外向量库！）提供持久化、受 RLS 过滤的混合语义检索（向量余弦 + 关键词 BM25/trigram 融合），同时大幅升级现有 `qa/semantic_retrieval.py`。

#### 3. 一等本体入参类型：`ObjectRef` 与 `ObjectSetRef`

在 `backend/app/contracts/functions.py` 的受控类型合同中新增：
- `ObjectRef["<ObjectApiName>"]`：前端调试器和动作表单自动渲染为**对象搜索选择器**（遵循 `AGENTS.md` 零纯手输文本规范），运行时自动校验对象存在性与读权限，并支持向函数注入完整字段快照。
- `ObjectSetRef["<ObjectApiName>"]`：允许直接传入对象集代数表达式或对象 ID 列表，供函数一次批量读取并调用 `ont.call_model_batch(...)`，支撑大批量预测与排产。

---

### `WP-FM3`：AIP Logic 升级——从单轮 Prompt 演进为多步工具编排 Logic Flow

> **目标**：把当前薄弱的 `runtimeMode="llm"`（单轮静态模板）升级为对标 Palantir **AIP Logic** 的受控多步 AI 逻辑编排引擎，同时与已设计的 `AgentTrace v1` 推理透明化体系完全统一。

#### 1. 单轮 LLM 函数立即可得的增强（完全向下兼容）
- **自由选模型（k-LLM）**：`llm.modelKey` 可指定模型中心任意已注册 LLM（或路由别名如 `default_fast` / `default_reasoning` / `default_vision`），取代写死的 `modelUsage: "qa" | "ontology"`，支持 `fallbackModelKey`。
- **多模态输入绑定**：`inputSchema` / `contextBindings` 支持绑定对象上的文档/图片 URL 或受控附件引用（经 SSRF 检查与 MIME 白名单校验），传入 VLM 完成单据解析、质检图片判定、铭牌 OCR 等任务。
- **结构化输出稳定性增强**：优先使用模型原生 `response_format: json_schema` / Structured Outputs（对不支持的端点平滑降级至 Tool-Calling 约束或 JSON Prompt + 修复重试）。

#### 2. 多步编排模式（`runtimeMode="logic_flow"` 或 `llm.mode="agentic_flow"`）

允许通过**有界声明式 DAG / 步骤清单（最多 16 步，支持低代码可视化编排与 JSON 互转）**组合 6 种原子块（Blocks），无需写胶水代码即可将“查数 + ML 模型 + 运筹算法 + LLM 推理 + 动作提案”打包成一个版本化函数：

```mermaid
flowchart LR
    B1["1. Query / Semantic Search\n按对象条件或向量检索证据"] --> B2["2. Call Model / Function\n调用 ML 预测或运筹优化函数"]
    B2 --> B3["3. Use LLM (with Tools)\n指定模型 + 勾选只读工具白名单\n自主多轮追问本体与算子"]
    B3 --> B4{"4. Condition / Loop\n按阈值分支或遍历对象集"}
    B4 -->|高风险| B5["5. Propose Action\n生成待审批动作提案 / ont.edit"]
    B4 -->|正常| B6["6. Return Output\n按 outputSchema 强校验输出"]
    B5 --> B6
```

- **动态工具白名单（Tools in `Use LLM` Block）**：编排者可以为某个 `Use LLM` 节点勾选它可自主调用的只读工具（指定对象类型查询、指定已发布函数/ML 模型、指定业务条件、内置计算器），执行引擎复用智能助手的可纠偏 ReAct 循环（设 `maxTurns <= 6` 与 Token/耗时预算），彻底打破原来 `contextBindings` 只能静态预查的死板限制。
- **推理过程全透明（复用 `AgentTrace v1`）**：`logic_flow` 每次运行都在 `FnInvocation` 中持久化结构化步骤轨迹（每步的输入、调用的模型/函数、思考摘要、耗时、Token 消耗与中间输出），在函数调试台和智能助手的证据抽屉里直接可视化展开。

---

### `WP-FM4`：受控隔离算力层（轻量 Compute Module / `sandbox_py`）

> **目标**：既不把重型 K8s 塞进小团队部署包，又彻底突破纯 AST 解释器的能力天花板，并根治主进程安全风险。

采用**双层 Python 运行时策略**：

| 运行模式 | 适用场景 | 执行载体 | 可用依赖 | 超时 / 内存边界 |
|---|---|---|---|---|
| **`local`（默认轻量 AST 沙箱）** | 毫秒级规则计算、字段拼接、轻量本体遍历、简单 `algo` 调用 | 现有 `functions/runtime.py`（先按审计 `A-03` 补齐循环步数、列表/字符串内存配额与正则超时） | 标准安全子集 + `ont` + `algo` | ≤ 10s，无进程启动开销 |
| **`sandbox_py`（受控科学计算隔离层，新增）** | 特征工程、统计建模、线性/整数规划、时序分解、批量数据处理、自定义轻量模型推理（如 ONNX / joblib） | 独立 **Python 沙箱 Worker 进程池**（生产部署可一键切换为独立 Docker Sidecar 容器 `--network=none` + `read-only` 根文件系统 + cgroups CPU/内存硬限额） | 平台白名单科学计算包：`numpy`、`pandas`、`scipy`、`ortools`、`scikit-learn`、`statsmodels`、`onnxruntime` + RPC 代理版 `ont` SDK | 同步 ≤ 60s；长耗时自动走 `FnJob` 异步队列（≤ 30min） |

**核心安全边界**：
- 沙箱进程/容器内**零数据库直连凭据、零 API Key、零公网访问权限**。
- 沙箱内的 `ont.*`（包括 `ont.get_object`、`ont.call_model`、`ont.semantic_search`）全部通过受控单次调用令牌回连平台内部 RPC 端点，**每一次读数和模型调用仍 100% 受原调用者的 RLS 行过滤、字段脱敏与模型访问策略约束**。
- 复用仓库现有的 `worker` 模式，中小型部署只需在 `docker-compose.yml` 里多起一个 `rengu-sandbox` 服务，零额外编排学习成本。

---

### `WP-FM5`：全链路消费打通——派生属性、函数动作与 AI 助手深度赋能

> **目标**：让升级后的函数与多模型真正渗透到“对象浏览、动作写回、智能助手、构建助手、外部 MCP”全链路，做到**“注册一个模型、写好一个函数，全平台立刻变聪明”**。

#### 1. 对象派生属性（Function-Backed Derived Properties）

在 `static/models.py` 的 `Property` 定义中扩展 `derivation` 配置（保持对现有物理映射属性的 100% 兼容）：
- **绑定方式**：对象属性可选择来源为“绑定已发布只读函数”（如绑定 `FN-012 客户流失风险预测` 及其输出字段 `riskScore` / `riskLevel`）。
- **两级求值策略**：
  - `on_demand_cached`（按需计算 + TTL 缓存）：打开对象详情或分页列表（如 20 行）时，引擎自动**合并为单次 `ObjectSetRef` 批量调用**（而非 20 次串行 HTTP），并按 `(ontologyId, objectType, objectId, rowUpdatedAt, fnVersion)` 缓存结果（Redis/PG 短期缓存）。
  - `materialized`（事件/定时物化）：配合现有规则与自动化，当对象属性变化或每日定时任务触发时，后台 Worker 批量计算并写回专用派生值表 `object_derived_value`，从而支持对该派生属性做**全量排序、筛选与指标聚合**（例如“筛选出流失概率 > 80% 的高价值客户并按预测损失额排序”）。

#### 2. Function-Backed Actions（函数驱动动作一等化）

现有 `integration/action_edits.py` 底层其实已经支持编译 `ont.edit`，但缺乏前端与验证闭环：
- **动作编辑页可视化绑定**：在动作的“写回编辑”配置中提供“由函数动态生成编辑项”一等选项，下拉选择返回 `ont.edit` 协议的已发布函数，并可视化映射“动作参数 / 目标对象字段 → 函数入参”。
- **试运行（Dry-Run）与差异预览**：在函数调试台和动作审批卡片中，执行 `ont.edit` 函数后自动渲染**结构化 Before/After 差异对比表**（受影响对象类型、主键、修改前值、修改后值、新增/解除关系），人类确认后才真正原子落库并写双时态账本。
- **AI 推演与批量动作联动**：智能助手在提案阶段可先调用“排产优化函数”生成包含 15 条 `ont.edit` 的方案，交由用户审阅或分项确认，遵循 `AGENTS.md` 逐项独立回执与状态分层原则。

#### 3. 给 AI 智能助手更好用（彻底告别“猜绑定”和“通用黑盒调用”）

针对 `qa/ontology_subgraph.py`、`qa/discovery_ai.py`、`qa/discovery_answer.py` 与 `qa/goal_tools.py` 做 4 项关键改造：

1. **函数显式语义元数据（替代正则瞎猜）**：
   在函数定义中增加结构化语义字段（均可选，向后兼容）：
   - `boundObjectTypes: list[str]`：显式声明服务的对象类型（不再靠 `_infer_function_objects` 猜）。
   - `capabilityKind`：`compute`（公式计算）| `predict`（预测/评分）| `optimize`（运筹优化/排产）| `extract`（抽取/解析）| `classify`（分类/诊断）| `action_logic`（动作方案生成）。
   - `executionProfile`：`fast_sync`（<1s）| `llm_sync`（1~15s）| `heavy_async`（异步作业）。
   - `aiUsageHint`：1~2 句给 Agent 看的调用时机说明 + 绑定 `sampleIn` 作为 Few-Shot。
2. **动态展开为强类型专用工具（Per-Function Typed Tools）**：
   - 当 `ontology_subgraph` 为当前用户问题召回 Top-K（如 ≤ 8 个）相关函数/模型函数时，**不再只给 AI 一个光秃秃的 `invoke_function(id, version, input)`**，而是像 `machine/tools.py` 那样，直接向当前轮次的 LLM 动态注入强类型函数工具（例如 `fn_predict_delay_risk(work_order_id: str)`）：
     - 自动填充当前已发布最新版本号（消除 LLM 编造/记错 `version` 导致的报错）；
     - 完整展开每个参数的类型、中文说明、枚举值与 `ObjectRef` 提示；
     - 在工具描述中清晰标注能力类型与延迟等级（例如 `[预测模型 · 约 200ms]`、`[运筹优化 · 异步任务]`）。
3. **问答模式与目标模式统一支持异步长算力模型（`remote_job` / `compute_async`）**：
   - 打通 `discovery_answer.py` 的异步作业提交与流式进度推送（SSE），用户在智能助手中问“帮我重新优化下周产线排程”时，助手可直接提交 OR-Tools 异步优化任务，界面实时展示进度条与可取消按钮，算完后自动总结排产结果并附带“一键转为审批动作”按钮。
4. **构建助手联动（Build Assistant）**：
   - 更新 `auto_ontology/assistant.py:337` 的系统提示与工具集，让构建助手具备读取模型中心可用模型列表的能力，并支持用户用自然语言一句话生成“模型特征绑定函数”、“多步 Logic Flow 诊断函数”或“带 `ont.edit` 的优化动作函数”。

---

### `WP-FM6`：函数与模型评测套件（Lightweight AIP Evals）与前端交互重构

> **目标**：把“调一次看一眼”升级为工程化、可量化对比的迭代体验，同时严格遵守 `AGENTS.md` 视觉与设计规范（浅色品牌蓝 `#1f5fd1`、海军蓝主色 `#2563EB` / 面板 `#212D4B` / 画布 `#19233C`，克制界面、消除冗余解释文案）。

#### 1. 轻量级函数评测套件（Function Evals）

- **测试集管理（`FnEvalCase`）**：每个函数可维护一组 Golden 测试用例（支持从历史真实 `FnInvocation` 记录中“一键收藏为测试用例”，或关联真实对象 ID 构成样本集）。
- **断言与评分器（Evaluators）**：
  - 确定性断言：JSON Schema 合规率、精确字段匹配、数值误差容限（如 `abs(pred - expected) <= 0.05`）、延迟阈值；
  - LLM-as-a-Judge 断言（针对开放文本/建议类 `llm` / `logic_flow` 函数）：指定裁判模型按评分规则打分（1~5 分）。
- **多模型横向对比（k-LLM Benchmark）**：
  - 对同一个 `llm` 或 `logic_flow` 函数，一键勾选模型中心的 2~4 个候选模型（例如 `DeepSeek-V3` vs `Qwen-Max` vs `Qwen-32B-Local`），并行重跑整套测试集，生成直观对比矩阵：**通过率 / 平均分 / Schema 合法率 / P95 延迟 / 估算 Token 成本**，帮助团队基于数据而非直觉选模型。
- **发布前回归提示**：修改函数代码或 Prompt 发起发布时，自动展示最近一次评测通过率（或一键触发回归）。

#### 2. 前端信息架构与界面重构方案

遵循 `AGENTS.md` 要求（先读 `C:/Users/15827/.codex/skills/prototype/SKILL.md` 及 `UI.md`，沿用 Ant Design Vue + 现有组件库，保持界面克制无多余标签）：

1. **新增「模型中心（Model Hub）」一级管理页**（替代原仅 2 张表单卡片的 `ModelSettings.vue`）：
   - **顶部能力分组切换**：`全部` / `大语言与多模态` / `向量与重排` / `ML 在线推理` / `异步算力引擎` + `默认路由配置` 抽屉（设置问答/构建/快速/强推理/向量默认模型及降级链）。
   - **列表信息密度清晰**：模型名称、类型图标、部署边界徽标（内网私有 / 外部云端）、健康灯（绿色正常 / 红色异常 + 最近延迟 ms）、关联函数数、操作（`测试连接` / `生成函数` / `编辑`）。
   - **新建/编辑模型抽屉**：选择 `modelKind` 与协议模板后自动预填请求/响应映射样例，右侧内嵌实时“探活测试”区，主按钮“保存”自动归并当前已填写但未点添加的映射行与 Header（零断层交互）。
2. **函数目录与详情页升级（`RealFunctions.vue` 演进）**：
   - **新建函数向导按场景直选 4 大卡片**：`Python 本体函数`、`模型封装函数`、`AI 逻辑流（Logic Flow）`、`重算力/远程服务`（去掉晦涩的底层 `remote_http` 术语暴露，用图标与简短标签直观表达）。
   - **一体化调试与评测工作台**：
     - 左侧：代码编辑器（增加 `ont.` / `algo.` / 当前本体对象类型与属性名自动补全）或 **Logic Flow 可视化步骤画布**（卡片式步骤列表 + 模型选择器 + 工具勾选）。
     - 右侧上方：结构化测试表单（`ObjectRef` 自动渲染对象搜索下拉框，枚举自动下拉选择，不退化为纯手输 JSON）。
     - 右侧下方：分标签切换 `运行结果` / `步骤轨迹（AgentTrace）` / `动作差异预览（ont.edit）` / `批量评测（Evals）`。

---

## 5. 数据库与 API 增量设计草案

遵循本仓 PostgreSQL 17 + RLS + Alembic 增量迁移模式，所有新表均按规则纳入租户/本体隔离。

### 5.1 新增与扩展数据表

| 表名 | 作用域 / RLS | 核心字段设计 | 说明 |
|---|---|---|---|
| `ml_model_endpoint` | 支持 `scope='platform'`（共享只读）与 `scope='ontology'`（本体 RLS 隔离） | `id`, `code` (`MDL-001`), `model_key` (唯一键), `name`, `scope`, `ontology_id`, `model_kind` (`llm`/`embedding`/`rerank`/`ml_sync`/`compute_async`), `adapter_type`, `provider`, `base_url`, `model_name`, `capabilities_json` (`vision`/`json_schema`/`tools`/`batch`/`reasoning`), `adapter_config_json`（映射规则、超时、响应上限、并发）, `auth_cipher`（Fernet 密文）, `network_allowlist_json`, `data_boundary` (`internal_only`/`external_cloud`), `fallback_model_key`, `health_status`, `last_latency_ms`, `status` | 统一模型注册表，取代 2 槽位硬编码与 `.env` 黑盒 |
| `ml_model_route` | 平台默认 + 本体可覆写（RLS） | `id`, `ontology_id` (可空), `slot` (`qa`/`ontology`/`fast`/`reasoning`/`vision`/`embedding`/`rerank`), `primary_model_key`, `fallback_model_keys_json`, `policy_json` | 路由别名层，完全兼容现有 `model:qa` 与 `model:ontology` |
| `object_embedding` | 按 `ontology_id` 强 RLS 隔离 | `id`, `ontology_id`, `object_type_code`, `object_pk`, `source_hash`, `model_key`, `embedding` (`vector(N)` 配合 PG17 `pgvector` HNSW 索引), `content_preview`, `updated_at` | 对象实例向量索引表，支撑 `ont.semantic_search` 与智能助手语义召回 |
| `object_derived_value` | 按 `ontology_id` 强 RLS 隔离 | `id`, `ontology_id`, `object_type_code`, `object_pk`, `property_api`, `fn_code`, `fn_version`, `value_json`, `computed_at`, `expires_at` | 物化/缓存的函数派生属性值表 |
| `fn_eval_case` & `fn_eval_run` | 按 `ontology_id` 强 RLS 隔离 | 测试用例（`fn_code`, `name`, `input_json`, `expected_json`, `assertion_rule`）与评测批次（`fn_version`, `model_key`, `pass_rate`, `avg_score`, `p95_ms`, `tokens_used`, `results_json`） | 轻量 AIP Evals 持久化存储 |
| 现有 `fn_definition` / `fn_version` 增量字段 | 原表扩展（JSONB 向后兼容） | 在快照与元数据中增量支持：`runtimeMode` 扩充 `model_binding` / `logic_flow` / `sandbox_py`；增加 `boundObjectTypes`, `capabilityKind`, `executionProfile`, `aiUsageHint`, `modelBinding`, `logicFlow` | 老快照读取时自动缺省填充，100% 向后兼容历史 CR 与已发布版本 |
| 现有 `property` 增量字段 | 原表扩展 | 新增可空字段 `derivation_json`（`{fnCode, fnVersion, outputPath, inputMapping, mode: "on_demand_cached"|"materialized", ttlS}`） | 支撑 Function-Backed Derived Properties |

### 5.2 核心 API 契约增量

- **模型中心 API（`/api/ontology/v1/models`）**：
  - `GET /models`：按当前身份与本体返回可用模型清单（自动合并平台授权共享模型 + 本体私有模型，脱敏凭据）。
  - `POST /models` / `PUT /models/{modelKey}` / `DELETE /models/{modelKey}`：管理注册与编辑。
  - `POST /models/{modelKey}:test`：使用测试样本执行端到端探活、映射验证与延迟探测。
  - `POST /models/{modelKey}:generate-function`：一键生成强类型 `model_binding` 函数草稿/定义。
  - `GET /models/routes` & `PUT /models/routes`：管理默认模型槽位与降级路由链。
- **函数扩展 API（`/api/ontology/v1/functions`）**：
  - 既有 `:invoke`、`/jobs`、`machine/functions/{code}:invoke` 契约保持不变，新增响应可选字段 `traceId` / `stepsSummary` / `modelUsageMetrics`（供调试台与监控消费）。
  - `POST /functions/{code}:dry-run-edits`：试运行返回 `ont.edit` 的函数，返回结构化 Before/After 差异清单（零写入）。
  - `GET/POST /functions/{code}/evals/cases` 与 `POST /functions/{code}/evals:run`：管理测试集并触发单模型或跨模型 A/B 对比评测。
- **能力目录（`GET /api/ontology/v1/meta/capabilities`）增量字段**：
  - `functions[]` 增量暴露 `boundObjectTypes`、`capabilityKind`、`executionProfile`、`aiUsageHint`、`hasEditsOutput`，不破坏任何现有客户端反序列化。

---

## 6. 分阶段实施路线图（按投入产出比排序）

建议结合安全审计的 P0 项与用户真实体感收益，分 3 个阶段稳步推进：

### Phase 1（高 ROI 筑基期，预计 2~3 周）：模型中心化 + 协议适配 + AI 强类型函数发现

> **阶段目标**：彻底摆脱“2 个模型槽位 + 改 `.env` 接模型”的窘境，让外部 ML/LLM 都能可视化接入并立刻被智能助手精准调用。

1. **落地 `WP-FM1` 核心**：新建 `ml_model_endpoint` / `ml_model_route` 表与后端 Model Gateway（含 `openai_chat`、`ollama_chat`、`kserve_v2`、`rest_mapped`、`rengu_envelope_v1`、Fernet 加密、DNS Pinning、敏感字段出境防护、降级链），上线前端「模型中心」页并向下兼容 `model:qa` / `model:ontology` 与 `RENGU_FUNCTION_TARGETS`。
2. **落地 `WP-FM2` 核心**：支持模型一键生成 `model_binding` 函数（含对象特征自动映射），在 `OntologySdk` 中新增 `ont.call_model()` / `ont.call_model_batch()`。
3. **升级 `runtimeMode="llm"` k-LLM 与多模态**：函数可直接从模型中心任意选模型与降级模型，支持原生 Structured Outputs。
4. **落地 `WP-FM5` AI 工具语义升级**：函数补齐显式 `boundObjectTypes` / `capabilityKind` / `aiUsageHint`，改造 `qa/discovery_ai.py` 动态展开 Top-K 强类型函数工具并打通 `discovery_answer.py` 的异步作业执行。

**阶段交付体检指标**：业务/算法人员可在 UI 上 3 分钟接入一个外部 FastAPI/Triton/DeepSeek 模型并生成函数，智能助手能自动识别并正确调用该模型回答业务问题，全程零改代码、零改 `.env`、零重启服务。

### Phase 2（核心质变期，预计 3~4 周）：AIP Logic 多步编排 + 向量检索 + 派生属性 + 评测套件

> **阶段目标**：补齐与 Palantir AIP 的核心功能代差——把单轮 Prompt 升级为多步工具逻辑流，把模型输出直接挂到对象视图上，并用评测数据驱动迭代。

1. **落地 `WP-FM3` Logic Flow**：实现可视化/JSON 双态多步编排（`Query` / `Semantic Search` / `Call Model & Function` / `Use LLM with Tools` / `Condition & Loop` / `Propose Action`），全链路接入 `AgentTrace v1` 展示每步思考与中间结果。
2. **启用 PG17 `pgvector` 语义检索**：落表 `object_embedding`，开放 `ont.semantic_search()` 与对象文本增量向量索引任务，并反哺升级 `qa/semantic_retrieval.py`。
3. **落地 `WP-FM5` 派生属性 & 函数动作可视化**：支持对象属性绑定只读函数（按需批量缓存 + 物化表两种模式），在动作配置与调试台补齐 `ont.edit` 可视化选择与 Before/After 差异预览。
4. **落地 `WP-FM6` 轻量 AIP Evals**：实现 Golden 测试集、自动断言与多模型 A/B 横向对比看板。

### Phase 3（重算力与生态期，预计 2~3 周）：隔离科学计算沙箱 + 构建助手全自动建模

> **阶段目标**：支持复杂数据科学/运筹求解代码直接在平台内安全编写运行，并实现 AI 构建助手端到端自动装配。

1. **落地 `WP-FM4` `sandbox_py` 隔离 Worker/Sidecar**：受控开放 `numpy / pandas / scipy / ortools / scikit-learn / onnxruntime`，所有本体访问通过受限回连 RPC 强制走 RLS 与脱敏边界；同步修补 `local` AST 解释器的循环/内存/正则安全边界（对应安全审计 `A-03`）。
2. **引入 `ObjectRef` / `ObjectSetRef` 批量向量化入参**：前端自动提供对象选择器与对象集筛选器，彻底消灭函数批量计算 N+1。
3. **构建助手深度融合**：构建助手能查询模型中心清单，根据用户业务目标自动编排“对象派生风险分 + Logic Flow 归因函数 + 排产优化动作函数”并自动生成初始 Evals 测试用例。

---

## 7. 待用户授权后的前端真机验收清单（当前均未执行）

遵循 `AGENTS.md` 测试授权规则，本文档落地实现并获用户明确测试授权后，须全部通过前端真实界面完成以下端到端验收：

1. **异构模型可视化接入闭环**：在「模型中心」分别注册 1 个额外 LLM（含降级模型）、1 个 Embedding 模型与 1 个标准 REST ML 推理接口（通过 `rest_mapped` 映射非标准 JSON），点击“测试连接”通过，确认凭据密文保存且页面不可回显明文。
2. **敏感数据出境拦截验证**：用含 `is_sensitive=True` 字段的对象调用标记为 `external_cloud` 的模型，验证平台按策略脱敏或拦截；调用 `internal_only` 模型正常放行。
3. **模型即函数 & 混合编排闭环**：从 ML 模型一键生成带对象特征映射的函数，并在 Python 函数中通过 `ont.call_model()` + `ont.semantic_search()` 串联调用，在调试台使用对象选择器试运行并核验调用记录与耗时拆解。
4. **Logic Flow 多步编排与推理透明化**：创建一个包含“查对象 → 调 ML 预测 → Use LLM（勾选工具） → 生成 `ont.edit`”的 Logic Flow 函数，在调试台运行并核验每一步轨迹、耗时、Token 消耗及 Before/After 写回差异预览。
5. **AI 智能助手端到端联动**：在智能助手中以自然语言提出需预测/优化的问题，验证助手无需手动指定函数编号与版本即可自动发现并调用对应强类型函数（含异步长任务进度展示），并基于真实结果给出带证据来源的回答。
6. **对象派生属性与 Evals 对比**：为对象类型挂载 1 个函数派生属性并在对象列表/详情页确认批量加载与缓存生效；在函数评测页对同一套 Golden 用例对比 2 个不同 LLM，确认通过率、延迟与成本矩阵准确渲染。
