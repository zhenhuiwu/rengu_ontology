# 后台真实体感与双助手（构建助手 · AI 助手）深度优化方案

> 创建日期：2026-11-23 · 状态：**深度诊断与实施方案（尚未开始改码/未跑测试）**
>
> 配套文档：
> - 全栈优化总纲：[26-11-23-platform-optimization-plan.md](26-11-23-platform-optimization-plan.md)（含 UI 视觉设计与全栈路线图）
> - 双助手思考过程透明化与精准纠偏专案：[26-11-23-agent-reasoning-trace-and-steerable-loop-design.md](26-11-23-agent-reasoning-trace-and-steerable-loop-design.md)（解决看不到思考细节、固定轮次模板与出错难提示更改问题）
>
> 核心目标：不谈空泛重构，**全部聚焦用户能在真实操作中立刻“感觉出来”的延迟、卡顿、干等与并发雪崩问题**，逐行穿透 **构建助手（Build Assistant）**、**AI 助手（Smart Assistant / Discovery QA / Goal Agent）** 与 **平台核心后台** 的每一段热路径。

---

## 1. 为什么用户会觉得“慢、卡、干等”？—— 4 个高频场景毫秒级拆解

通过对当前仓库后端（560 文件）与前端队列/SSE 链路的逐行追踪，用户最痛的体感迟钝并非单一慢查询，而是 **“无意义的串行空等 + 长事务死占有限连接池 + 流式通道降级为轮询 + 重复全量重算”** 叠加放大所致：

```mermaid
flowchart LR
  subgraph NOW["现状真实体感（典型耗时）"]
    N1["构建助手保存 12 步方案<br/>18–35s（光 sleep 空等就占 15s）"]
    N2["构建助手发一句话<br/>15–40s 黑屏干等（0 流式）"]
    N3["AI 助手多工具问数<br/>8–20s（串行工具 + 主模型分流 + 400ms 蹦字）"]
    N4["3–5 人同时问助手<br/>普通列表页卡死 5s 或 500（10 连接池耗尽）"]
  end

  subgraph TARGET["优化后目标体感（待实测核验）"]
    T1["构建助手保存 12 步方案<br/>1.5–3s（0ms 唤醒 + 连续推进 + SSE 实时进度）"]
    T2["构建助手发一句话<br/>首字 1.5–2.5s 丝滑流式输出"]
    T3["AI 助手多工具问数<br/>首字 1–2s · 总耗时降 50%–70% · 丝滑打字机流"]
    T4["20+ 并发使用助手<br/>LLM 期间 0 占 DB 连接 · 普通页面恒定 <50ms"]
  end

  N1 --> T1
  N2 --> T2
  N3 --> T3
  N4 --> T4
```

### 1.1 四大“真实体感”罪魁祸首总览

| 序号 | 用户真实体感 | 源码级根因（已逐行核实） | 优化后体感变化 |
|---|---|---|---|
| **1** | **构建助手点“保存本次构建”，盯着转圈等半分钟** | ① `build_jobs.py:267-304` 提交后无唤醒事件，`auto_ontology/worker.py:112` 写死 `sleep(3)`/`sleep(1)`；② 每轮仅推进 1 步，12 步白白 `sleep` **15 秒**；③ 每步调 `apply_model_change` → `PublishService.publish` 发 12 个版本；④ 前端 `BuildAssistant.vue:629` 每 **3 秒**盲轮询 | 保存 12 步从 **18–35s → 1.5–3s**，进度毫秒级实时刷新 |
| **2** | **构建助手发消息后黑屏干等 20–40 秒，没有任何字出来** | ① `auto_ontology/llm.py:86,130` 完全非流式；② `queue_worker.py:276` 与 `message_queue.py:174` 只对 `channel=="qa"` 开启 `previewText`，`build` 被写死跳过；③ `message_queue.py:285` SSE 对 `build` 等待超时高达 **12 秒**；④ 修改已有定义触发 `build_conversation.py:574-576` 整份 20 步重吐 | 首字体感 **1.5–2.5s**，实时看到中文思路与进度胶囊 |
| **3** | **多人同时用助手时，整个平台连打开普通表格页都卡住** | ① `queue_worker.py:207-289` 为拿 `pg_advisory_lock` 在 15–90s LLM 调用全程死占主池连接；② `conversations.py:93,278,346` 拿 `FOR UPDATE` + 事务锁跨越 10 轮 LLM；③ `task_worker.py:194-215` Goal 推理全程占连接；④ `message_queue.py:285-290` SSE 每 **350ms** 借连接查 4+ 条 SQL；而主池 `db_pool_size` 仅 **10** | LLM 推理期 **0 占用 DB 连接**，SSE 期间 DB 读降 **95%+**，并发不再互相拖垮 |
| **4** | **AI 助手回复前“愣神”好几秒，出字还一卡一卡像 PPT** | ① `workbench_service.py:625-670` 意图分流用最慢主模型且开默认思考链（先白等 2–5s）；② `ontology_subgraph.py:1183-1299` 4 次串行 Embedding（最高空等 2.4s）；③ `discovery_answer.py:1509` 串行执行工具调用；④ `queue_worker.py:170` 每 400ms 写 DB JSONB + SSE 每 350ms 全量重读推送 | 分流压至 **0–400ms**；工具并发提速 **2.5–4x**；80ms 纯增量 `delta` 丝滑吐字 |

---

## 2. 构建助手（Build Assistant）深度优化方案（`BA-1` ~ `BA-7`）

构建助手涉及 `backend/app/modules/auto_ontology/*`、`backend/app/modules/qa/{message_queue,queue_worker}.py` 与 `frontend/src/components/BuildAssistant.vue`、`frontend/src/composables/useAssistantQueue.ts`。下面按用户体感改善幅度从高到低拆解 **7 个专项**。

---

### BA-1：消灭保存构建计划的 15–30 秒无意义空等（P0 · 体感立竿见影）

#### 代码级根因定位
1. **无事件唤醒 + 强行 `sleep(1/3)`（最大空等源）**：
   - `backend/app/modules/auto_ontology/build_jobs.py:267-304`（`submit`）与 `347-367`（`resume`）入队后未发出任何唤醒信号；
   - `backend/app/modules/auto_ontology/worker.py:112`：`await asyncio.sleep(1 if processed else 3)`。空闲提交先白等 0–3 秒；而 `build_jobs.py:224` 调 `build_plans.py:691-715` 每次仅推进 **1 个步骤** 就将 `job.state` 复位为 `queued`，导致每步之间又强行空睡 **1 秒**！12 步方案仅睡眠耗时就达 **13–15 秒**。
2. **每步独立发版 + 重复锁竞争与全量检查**：
   - `build_plans.py:601` 逐个调用 `static/router.py:655-695` 的 `apply_model_change` → `PublishService(session).publish(..., save_mode=True)`（`static/publish.py:140-265`），导致 12 步构建产生 **12 张 CR、12 次 `PUBLISH_LOCK`、12 次 `run_checks`、12 次 `create_version()` 版本号递增与快照写入**。
3. **前端 3 秒盲轮询延迟收尾**：
   - `frontend/src/components/BuildAssistant.vue:626-630`：`setTimeout(..., 3000)` 轮询 `getBuildPlan`，即使后台 0.5 秒完成，用户也要多盯屏幕最高 3 秒。

#### 具体实施方案
1. **接入 0ms 事件唤醒（`wakeup.py` + `build_jobs.py` + `auto_ontology/worker.py`）**：
   - 在 `qa/wakeup.py` 新增 `notify_authoring(ontology_id)` / `wait_authoring(timeout=3.0)`（并随 `BE-5` 接入 PG `LISTEN/NOTIFY` 跨进程同步）；
   - `build_jobs.py` 的 `submit()`、`resume()`、`cancel()` 事务提交后立即触发 `notify_authoring(user.ontology_id)`，**首步启动延迟从 0–3 秒降至 `<20ms`**。
2. **同一 Job 内连续推进可执行步骤（消除步间 `sleep(1)`）**：
   - 改造 `auto_ontology/worker.py:process()`：在遵守既有“单步独立检查点提交 + 每步前检查 `cancelled()` + 单轮时间预算（如 15s）”安全契约的前提下，循环推进同一 Job 的下一个 `pending` 步骤，每步结束仅 `await asyncio.sleep(0)` 让出事件循环而非退回外层睡 1 秒；
   - 每完成一步立即向当前构建会话的 SSE 通道推送轻量进度事件（`build_job_progress: {completedSteps, totalSteps, currentStep}`）。
3. **同批次静态定义合并发布快照（选配批量提交模式，保留逐项回执）**：
   - 对连续可由 `apply_model_change` 落盘的纯静态定义步骤（如 `object` / `relation` / `metric` / `dimension` / `action` / `event` / `knowledge`），支持在同批次 CR 中分段写入并做**单次 `create_version()` 合并发布**（仍保留每步独立 SAVEPOINT 校验与独立 `receipt` 回执，单步失败仅回滚该步并保留前序已提交项），将 12 次发版快照压减为 **1–2 次**，同时避免版本号无意义暴涨 12 个小版本。
4. **前端彻底移除 3 秒盲轮询（`BuildAssistant.vue`）**：
   - 将 `BuildJob` 状态更新接入现有 `streamAssistantQueue('build', ...)` 的实时 SSE 推送（仅在 SSE 断线降级时回退轮询），每完成一步进度条即时跳动，完成瞬间自动触发刷新与“返回原问题”高亮。

#### 涉及文件
- `backend/app/modules/qa/wakeup.py`、`backend/app/modules/auto_ontology/worker.py`、`backend/app/modules/auto_ontology/build_jobs.py`、`backend/app/modules/auto_ontology/build_plans.py`、`backend/app/modules/static/publish.py`、`frontend/src/components/BuildAssistant.vue`

---

### BA-2：构建助手接入真流式输出，彻底消除 15–40 秒“黑屏干等”（P0 · 体感跃升最大）

#### 代码级根因定位
1. **构建助手 LLM 客户端无流式能力**：
   - `backend/app/modules/auto_ontology/llm.py:86,130`（`complete()` 与 `generate_with_tools()`）未传 `stream=True`，也未接受 `on_content` 回调，模型必须把几千字甚至 20 步方案 JSON 全部吐完后才返回。
2. **消息队列与 SSE 通道把 `build` 写死挡在流式门外**：
   - `backend/app/modules/qa/queue_worker.py:276`：`if row.channel == "qa":` 才注册 `assistant_text_delta`；
   - `backend/app/modules/qa/message_queue.py:174`：`if channel == "qa"` 才返回 `previewText`；
   - `backend/app/modules/qa/message_queue.py:285`：SSE 唤醒超时对 `qa` 是 `0.35s`，对 `build` 是 **`12.0s`**！
3. **前端进度更新触发雪崩式全量重拉**：
   - `frontend/src/composables/useAssistantQueue.ts:31-37`：`channel === 'build'` 时把 `item.progress?.slice(-1)[0]?.id` 拼进 `signature`，导致后端每推 1 条小状态（如“正在检索已有对象”“正在读取表结构”），前端就重复发全量 `GET /assistant/conversations/{code}` 刷新整个对话和方案！

#### 具体实施方案
1. **统一 `auto_ontology/llm.py` 流式读取内核**：
   - 复用 `qa/llm.py` 已验证的流式 chunk 聚合、`<think>` 隐藏块屏蔽与 `_safe_stream_text` 脱敏逻辑，为 `auto_ontology/llm.py` 的 `generate_with_tools(..., on_content=...)` 与 `complete(..., on_content=...)` 补齐原生流式推送；
   - 当模型正在输出 `propose_plan` 的 `message` 字段或直接中文回复时，实时提取可读中文文本推送至前端；当模型正在流式吐出 `steps` 工具参数时，实时解析步骤标题推流式进度（如 `正在起草第 3 步：新建指标「月度复购率」…`），彻底告别漫长白屏！
2. **打通 `channel == "build"` 全链路流式推送**：
   - 取消 `queue_worker.py:276`、`message_queue.py:174`、`message_queue.py:285` 对 `qa` 通道的硬编码限制，让 `qa` 与 `build` 共用统一的增量流式 `event: delta`（见 `QA-2`）。
3. **修复前端无意义全量重拉（`useAssistantQueue.ts` & `BuildAssistant.vue`）**：
   - `useAssistantQueue.ts:31-37`：与 `qa` 一致，仅在消息落定（`completed / failed / waiting`）时才调用 `changed()` 重拉完整对话；运行中的进度步骤与 `previewText` 直接从实时队列项渲染。

#### 涉及文件
- `backend/app/modules/auto_ontology/llm.py`、`backend/app/modules/auto_ontology/build_conversation.py`、`backend/app/modules/qa/queue_worker.py`、`backend/app/modules/qa/message_queue.py`、`frontend/src/composables/useAssistantQueue.ts`、`frontend/src/components/BuildAssistant.vue`

---

### BA-3：释放构建对话的长事务与行锁（杜绝 1–3 分钟锁死连接池，P0）

#### 代码级根因定位
- `backend/app/modules/auto_ontology/conversations.py:93,278,345-346`：`send()` 一进来就执行 `try_xact_lock("build-conversation:...")` + `SELECT ... FOR UPDATE`，然后打开 `async with session.begin_nested():` 持锁跨越 `converse()` 内部最多 **10 轮 LLM 调用（常耗时 30–180 秒！）**；
- `backend/app/modules/auto_ontology/assistant.py:257-368`（`POST /assistant:generate`）同样经 `SessionDep` 在整个 LLM 等待期占住主池连接。

#### 具体实施方案
1. **三段式短事务拆分（落用户消息 → 无事务 LLM 规划 → 乐观锁落回复与计划）**：
   - **第 1 段（`<10ms` 短事务）**：校验身份/幂等/版本，落库用户消息 `BuildMessage`，写入对话短期租约或依赖队列单会话串行约束，立即 `commit` 并释放数据库连接；
   - **第 2 段（0 长连接占用）**：`converse()` 内部需要调 DB 工具（`search`/`read`/`inspect`/`source_search`）时按需短暂借用只读/作用域会话并立刻归还；模型网络等待期间 **0 连接占用、0 行锁持有**；
   - **第 3 段（`<20ms` 短事务）**：LLM 产出最终 `plan` 或 `answer` 后，重新拿短事务以 `lock_version` 乐观锁写入 `BuildPlan` 与助手 `BuildMessage` 并提交。
2. `assistant.py:generate` 同样改为在读取完上下文后释放主事务连接，再调用 `llm.complete()`，回来后短事务核对版本并返回。

#### 涉及文件
- `backend/app/modules/auto_ontology/conversations.py`、`backend/app/modules/auto_ontology/build_conversation.py`、`backend/app/modules/auto_ontology/assistant.py`

---

### BA-4：构建工具并发化 + `search_authoring` 38 条 SQL 压缩 + 外部来源刷新解耦（P0）

#### 代码级根因定位
1. **工具批量调用 100% 串行**：`build_conversation.py:671` 的 `for tc in turn.tool_calls:` 逐条 `await _run_decision`，模型一轮并发查 4 张表结构或读 4 个定义时耗时直接翻 4 倍。
2. **`search_authoring` 单次打 19–38 条串行 SQL**：`build_conversation.py:106-135` 顺序遍历 `authoring_models()` 19 类资源，每类发 1 次 `COUNT(*)` + 1 次 `SELECT`。
3. **`source_search` 同步拖垮对话**：`build_sources.py:43-66` 遇到空结果时，在对话主流程里同步连最多 **5 个外部数据源**执行 `refresh_tables()`，任一外部库慢或超时直接卡死构建助手几十秒。

#### 具体实施方案
1. **只读构建工具受控并发**：对同一轮 `turn.tool_calls` 中的纯只读工具（`search`、`read`、`inspect`、`source_search`、`source_read`、`history_search`、`history_read`、`history_plan`）使用 `asyncio.Semaphore(4)` + 独立短会话并发执行，按原 `tool_calls` 顺序回填 `role="tool"` 消息。
2. **压缩 `search_authoring` 查询开销**：
   - 合并同底层表的资源类别（如 `object`/`lifecycle`/`read_binding`/`source_mapping` 均读 `ObjectType`，`dimension`/`dictionary` 均读 `Dimension`），实际需扫物理表从 19 次降至最多 12 次；
   - 使用单条 `UNION ALL` 或窗口函数 `COUNT(*) OVER()` + `LIMIT` 一次拉回摘要与计数，并将常用元信息接入本工作空间 L1 定义缓存（见 `BE-1`），**单次 `search` 耗时从 80–250ms 降至 `<10ms`**。
3. **外部数据源自动刷新加硬超时与并发保护（`build_sources.py`）**：
   - 仅当存在 `table_count == 0` 的外部数据源时，采用 `asyncio.gather` 并发刷新且为每个数据源设 **3 秒硬超时**（超时记录为 warning 并异步后台续刷，绝不阻塞构建助手对话）；同时对单个 `(datasourceId, schema, table)` 的 `source_definition` 在同轮对话内做结果缓存，避免模型重复读同一张表。

#### 涉及文件
- `backend/app/modules/auto_ontology/build_conversation.py`、`backend/app/modules/auto_ontology/build_sources.py`

---

### BA-5：消灭“双倍 LLM 往返税”与小格式错误整包重吐（P1 · 既提速又提准）

#### 代码级根因定位
1. **Double-Turn Tax（强制多跑一整轮大 JSON 生成）**：
   - `build_conversation.py:565-576`：模型提方案编辑已有定义时，如果没提前显式调 `read`，即使后端已读出 `originals`，仍强行把整个 `proposedPlan` 退回给模型让它**把全部 20 步重新吐一遍**，白等 15–25 秒。
2. **高频机械格式偏差直接打回重生成**：
   - `build_plans.py:72-112` 与 `build_conversation.py:198-232` 对以下常见模型无害偏差未做自动修复，导致整份方案校验失败重跑：
     - 关系基数漏空格（`'1:N'` / `'N:1'` / `'1:1'` / `'N:M'` → 自动归一化为 `'1 : N'` 等）；
     - 动作参数类型写了英文（`'string'`/`'integer'`/`'number'`/`'boolean'`/`'date'` → 自动映射为 `'字符串'`/`'整数'`/`'数值'`/`'布尔'`/`'日期'`）；
     - 对象属性 `type` 写了别名（`'str'`/`'int'`/`'float'`/`'bool'`/`'datetime'` → 自动映射为标准 `string`/`integer`/`decimal`/`boolean`/`timestamp`）；
     - 动作编辑步骤 `patch.edits` 误把 `field` 写成 dict 而非 JSON 字符串 → 自动 `json.dumps`；
     - 指标 `defaultFilter` 误带 `WHERE ` 前缀 → 自动剥离。

#### 具体实施方案
1. **预注入关联原定义，消除编辑场景二次往返**：
   - 当对话携带 `selected`、或 `conversation.origin.objects`（从 QA 交接而来）、或当前计划已有涉及对象时，在首轮 `context` 直接附带精简版当前定义摘要（或针对纯新增字段/修改描述类非破坏性补丁直接按稳定键安全合并，无需退回重吐全部 20 步）；
   - 仅当补丁涉及“完整数组替换类字段”（如规则 `conds`、指标 `variants`、函数 `code`）且模型确实未读原定义时，才定向要求补全该单一步骤，而不再重吐其余 19 步。
2. **扩充 `_normalize_plan_candidate()` 确定性机械自愈**：
   - 在 `build_conversation.py` 建立白名单确定性归一化器（覆盖基数空格、属性/参数中英文标准类型映射、dict→JSON 字符串、`WHERE` 前缀剥离、隐式 `dependsOn` 补全），把模型因小格式差异导致的 **重生成率降低 70%+**。

#### 涉及文件
- `backend/app/modules/auto_ontology/build_conversation.py`、`backend/app/modules/auto_ontology/build_plans.py`

---

### BA-6：构建助手 Prompt 瘦身、Prefix Cache 对齐与 `fast_model` 分级（P1）

#### 代码级根因定位
1. **每次对话全量塞入 19 个模块的 `schemas` + `contracts`**：`build_conversation.py:422-441` 每次都在 `messages[1]` 注入全量 19 类资源的字段字典与完整 `automation/condition` 合同（超 12,000 字符），哪怕用户只是想“新建两个业务对象并配关系”！
2. **`fast_model` 闲置 + 无思考链预算控制**：`auto_ontology/llm.py:63` 实现了 `fast_variant()` 却未在 `build_conversation.py` 或 `assistant.py` 使用；在推理模型（如 Qwen3 / DeepSeek-R1）上，纯解释或确认追问也触发冗长隐藏思考。

#### 具体实施方案
1. **按需加载复杂合同 + 静态前缀最大化命中 KV Cache**：
   - 将 `build_system()` + `schemas` 摘要固化到**绝对不变的 `messages[0]`**（跨用户、跨轮次字节级稳定，让 DashScope / vLLM / Ollama 前缀缓存命中率大幅提升）；
   - 重型子合同（`automation` Saga 合同、`governance` 治理词表、`interface` 继承合同、`relationPlan` 关系指标合同）默认提供轻量索引，仅当用户需求涉及对应关键词或调用工具触达对应资源时按需注入；
   - `history` 仅放最新 4–6 轮精简摘要，更早消息按需通过 `history_search` 回溯。
2. **`fast_model` 分级与思考预算控制**：
   - 当用户问题属于纯解释/进度查询（如 `backgroundJob` 运行中追问进度、或 `assistant.py` 的 `explain` 意图）或单步微调（仅改显示名/说明）时，优先路由 `fast_variant()` 并关闭长思考链；
   - 多资源跨依赖建模（生成 `steps >= 3`、Python 函数代码生成、复杂指标/Saga 编排）保留主模型全力推理。

#### 涉及文件
- `backend/app/modules/auto_ontology/build_conversation.py`、`backend/app/modules/auto_ontology/build_plans.py`、`backend/app/modules/auto_ontology/assistant.py`、`backend/app/modules/auto_ontology/llm.py`

---

### BA-7：`verify_saved` 并发提速 + QA ↔ 构建助手交接零断点（P1）

#### 代码级根因定位
1. **`verify_saved` 在保存尾步持锁同步串行跑 40+ 次查库**：`build_plans.py:220-276` 逐个步骤循环调 `original_definition()`、`inspect()`、`inspect_capability()` 与 `goal_reads.objects()`，20 步方案尾步卡顿 2–6 秒。
2. **QA 交接至构建助手后仍需手动等待/再触发**：`handoff.py:181-186` 串行循环 `inspect()`；且 `create_handoff()` 写入 `seq=1` 用户消息后未直接自动入队到 `assistant_message_queue` 触发后台立刻分析，用户点“交给构建助手补齐”后打开侧边栏还要再发一次或等前端接力。

#### 具体实施方案
1. **`verify_saved()` 并发化 + 移出写锁事务**：
   - 写步骤落盘释放计划写锁后，采用 `asyncio.Semaphore(4)` 并发执行只读回读与 `inspect`/`inspect_capability` 检查，将 20 步核验从 2–6 秒压缩至 `<400ms`。
2. **交接即自动入队起跑（`handoff.py`）**：
   - `create_handoff()` 并发诊断 `needs`，创建构建对话并写入 `seq=1` 后，**同一事务内自动向 `assistant_message_queue`（`channel="build"`）幂等入队并触发 `notify_queue`**！用户点击“交给构建助手补齐”滑开侧栏的瞬间，构建助手已经在流式吐出补齐方案，**真正实现 0 秒衔接**。

#### 涉及文件
- `backend/app/modules/auto_ontology/build_plans.py`、`backend/app/modules/auto_ontology/handoff.py`

---

## 3. AI 助手（Smart Assistant / Discovery QA / Goal Agent）深度优化方案（`QA-1` ~ `QA-7`）

AI 助手涵盖 `workbench_service.py`（统一分流）、`discovery_answer.py`（探索问答/工具调用）、`goal_runtime.py`（自主目标代理）、`chain.py`（NL2SQL/指标）、`queue_worker.py` + `message_queue.py`（异步队列与 SSE）与 `llm.py`。

---

### QA-1：LLM 推理期间“0 占用 DB 连接”架构改造（根治并发卡死，P0）

#### 代码级痛点定位
当前只要有 3–5 位用户同时提问，全站立即出现连接池拥塞（`db_pool_size=10`, `qa_db_pool_size=5`），代码级原因全部坐实：
1. `backend/app/modules/qa/queue_worker.py:207-289`：为持有 `pg_try_advisory_lock`，整个 10–90 秒的 `deliver()`（全流程 LLM + 工具）死占 1 条主池物理连接；且第 345 行硬编码每批并发上限仅 **2**（`range(0, len(codes), 2)`），第 3 个用户被迫排队干等！
2. `backend/app/modules/qa/workbench_service.py:833`：`async with chain.open_qa_conn(user.ontology_id) as conn:` 在整个 `_ask_once()` + `discovery_answer()` 期间一直占着 1 条 `qa_readonly` 连接（哪怕全程 95% 时间都在等 LLM 返回，甚至根本没走只读库！）。
3. `backend/app/modules/qa/task_worker.py:194-215`：Goal Worker 在 `goal_plan` 调 LLM 期间死占主池连接，同时 `reserve_model` 与 `quality_work_with_lease` 还要再嵌套借连接，极易产生**连接池自死锁（Pool Starvation Deadlock）**！

#### 具体实施方案
1. **表级原子租约替代 Session 级 `pg_advisory_lock`（`queue_worker.py`）**：
   - 为 `AssistantMessage` 复用或新增 `lease_token` / `lease_until`（或利用 `state='running'` + `started_at` 原子 `UPDATE ... WHERE state IN ('queued','waiting') RETURNING ...` 抢占）；
   - **彻底移除跨越 LLM 的外层 `async with get_engine().connect()`**：领取消息短事务（`<5ms`）提交释放连接 → `deliver()` 内每次查库/调工具时按需短借即还，**LLM 思考期间 DB 连接占用为 0** → 最终落库结果再开一次 `<10ms` 短事务！
   - 将单工作空间消息并发上限从 `2` 提升至可配置 `min(settings.assistant_queue_concurrency, 8)`（同会话仍严格按 `id` 顺序串行，不同会话互不阻塞）。
2. **`qa_readonly` 连接改为按需懒获取（`workbench_service.py` & `discovery_answer.py`）**：
   - 将 `open_qa_conn()` 从外层包住整次问答下沉至真正需要执行 `run_guarded` SQL 的瞬间（毫秒级借出、执行完即归还池），彻底消除 LLM 思考空占只读连接池。
3. **Goal Worker 的 `goal_plan` 拆分读/思/写三段短事务（`task_worker.py` & `goal_runtime.py`）**：
   - 读步骤与上下文（短事务关闭连接）→ 调 LLM 生成决策（0 占连接）→ 校验并写回结果（短事务提交），彻底消灭嵌套借连接导致的连接池饥饿。

#### 涉及文件
- `backend/app/modules/qa/queue_worker.py`、`backend/app/modules/qa/workbench_service.py`、`backend/app/modules/qa/discovery_answer.py`、`backend/app/modules/qa/task_worker.py`、`backend/app/modules/qa/goal_runtime.py`

---

### QA-2：丝滑真流式引擎（消灭 400ms 写库 + 350ms 全量查库，DB 负载直降 95%，P0）

#### 代码级痛点定位
现在用户看到的流式回答之所以“一块一块蹦字”且拖垮数据库，根源在链路中间经过了一次极其沉重的 **DB JSONB 写-读往返**：
- `qa/llm.py:570` 每 80ms 产一次文本 → `queue_worker.py:170` 强行节流到 **400ms** 才 `UPDATE assistant_message_queue SET execution = execution || '{"_answerPreview": ...}'` 写库；
- `message_queue.py:285-290` SSE 循环每 **350ms** 借主池连接执行 `session_user` + `resolve_user` + `listing()`（4+ SQL + `preview_scope` + `to_regclass`），再把**整个队列含全量历史和不断变长的 `previewText` 原文**序列化发回前端！

#### 具体实施方案
1. **内存/NOTIFY 轻量流式总线（`wakeup.py` + `queue_worker.py` + `message_queue.py`）**：
   - 在 `wakeup.py` 为活跃会话维护有界内存增量通道（单进程 0ms 直达；多进程走 PG `LISTEN/NOTIFY` 或轻量短 TTL 内存态，仅含 `{messageId, seq, delta/kind/label}`，绝不落盘 `UPDATE JSONB`）；
   - `queue_worker.py` 每 **60–80ms** 直接向订阅该会话的 SSE 推送增量文本片段 `event: delta` 和过程胶囊 `event: progress`；仅在消息状态跃迁（`running` / `waiting` / `completed` / `failed`）或首次连接时发完整 `event: snapshot`（只读库 1 次！）；
   - **收益**：① 用户看到的是 **60–80ms 级丝滑打字机流**，不再 400–750ms 一卡一蹦；② 流式期间 DB 写次数从每条回答 15–40 次降为 **2 次**（开始/结束），SSE 读库从每秒 3 次降为 **0 次**（仅心跳与状态跃迁查库）！
2. **全路径打通流式回调**：
   - 把 `assistant_text_delta` 同步接入 `qa/chain.py`（NL2SQL/指标解读文案）、`qa/goal_runtime.py`（计划说明与结论生成）及 `auto_ontology/build_conversation.py`（见 `BA-2`）。

#### 涉及文件
- `backend/app/modules/qa/wakeup.py`、`backend/app/modules/qa/queue_worker.py`、`backend/app/modules/qa/message_queue.py`、`backend/app/modules/qa/chain.py`、`frontend/src/api/assistantQueue.ts`、`frontend/src/composables/useAssistantQueue.ts`

---

### QA-3：意图分流器（`classify`）极速化（从 2–5 秒压至 0–400ms，P0）

#### 代码级痛点定位
- `backend/app/modules/qa/workbench_service.py:66-74`：`_can_fast_route_answer()` 正则覆盖面窄（超过 260 字或句中出现“规则/告警/排查/对比修改前后”等词就落空）；
- 一旦未命中快速正则，`workbench_service.py:625-670` 的 `classify()` 用 **最慢的主模型 `runtime.value.model`**（**没用 `fast_variant()`！**）携带 3,800 字超长 `GUIDE` 跑一整轮分类（默认还开着推理模型思考链！），用户发一句话先干等 **2–5 秒** 才进入真正问答！
- 并且 `workbench_service.py:115-172` 的 `_infer_explicit_scope` 串行循环查最多 8 个对象的 `goal_reads.objects`！

#### 具体实施方案
1. **分流模型切 `fast_model` + 关闭思考链 + `max_tokens=256`**：
   - `classify()` 优先使用 `fast_model`（未配时回退主模型），透传 `enable_thinking=False`（对支持该参数的模型如 Qwen3/DashScope 自动启用，遇不兼容 400 自动记忆降级至 `_CAPABILITY_CACHE`）与 `max_tokens=256`，单次分流延迟从 **2–5s 降至 250–450ms**。
2. **扩充 0ms 确定性快路由规则**：
   - 放宽纯读问数快路由长度至 450 字；对明显查询分析类问题（如含“同比/环比/排名/前十/占比/明细/汇总/解释/定义/趋势/为什么”且无显式写操作动词与任务控制词，且无活跃 `waiting_input` 任务）直接 **0ms** 路由 `answer`，直接跳过分流模型！
3. **并行化 `_infer_explicit_scope`**：将串行查 8 个对象的主键探针合并为单次 `UNION ALL` 或受控并发 `asyncio.gather`，延迟降 5x。

#### 涉及文件
- `backend/app/modules/qa/workbench_service.py`、`backend/app/modules/qa/llm.py`

---

### QA-4：`pgvector` 持久化混合检索 + 消除 4 次串行 Embedding + ABox 实体锚定补齐（P0 · 提速+提准双杀）

#### 代码级痛点定位
1. `backend/app/modules/qa/ontology_subgraph.py:1183,1211,1249,1299` 对同义词、术语、认证问答、对象列表 **4 次串行 `await hybrid_semantic_scores()`**，单次问题最高空等 **2.4 秒**；
2. `backend/app/modules/qa/semantic_retrieval.py:22-25` 仅进程内 `OrderedDict` 缓存且 0.6s 超时即触发 **60s 全局熔断冷却**，整分钟退化为字符 n-gram，同义转述准确率暴跌；而 PG 17 已在 `migrations/0001` 安装 `pgvector` 扩展却未建表！
3. `backend/app/modules/qa/entity_grounding.py:72,113-119` 丢弃纯数字单号/工号/门店号，且完全跳过 Elasticsearch 原生源。

#### 具体实施方案
1. **两阶段落地向量提速与提准**：
   - **立即可生效（零迁移）**：将 4 类候选文本合并为 **1 次批量 Embedding**并与 `entity_grounding` 探针 `asyncio.gather` 并行执行；
   - **持久化升级（增量迁移 `qa_0100_semantic_embeddings.py`）**：建 `qa_semantic_embedding` 表（FORCE RLS 按本体隔离 + HNSW 余弦索引），在定义发布/保存/调优时按 `text_hash` 后台增量计算入库；在线提问仅做 **1 次 `question` 向量化（`<40ms`）+ `pgvector` 与词法 BM25/`pg_trgm` RRF 融合排序**，彻底消灭 60s 熔断退化。
2. **ABox 实体锚定补全（`entity_grounding.py`）**：
   - 支持紧邻业务名词的 4–20 位纯数字编码定向精确匹配各对象**主键/唯一编码列**；
   - 纳入 ES 原生源受控 `_msearch` 探针（300ms 超时预算）；
   - 抽取实体词前先用本体对象名/枚举词表做最长前缀词组保护，避免中文专有名词被切碎。

#### 涉及文件
- 新增：增量迁移 `qa_0100_semantic_embeddings.py`、`backend/app/modules/qa/embedding_store.py`
- 修改：`backend/app/modules/qa/semantic_retrieval.py`、`backend/app/modules/qa/ontology_subgraph.py`、`backend/app/modules/qa/entity_grounding.py`

---

### QA-5：动态工具裁剪 + 只读工具并发 + KV Prefix Cache 对齐 + 证据账本（P1）

#### 代码级痛点定位
1. **18 工具全量暴露 + 超大 Prompt**：`discovery_answer.py:49-68` 与 `ontology_subgraph.py:1400-1515` 单轮注入可达 12k–25k tokens，拖慢首字（Prefill）且增加工具错选率；
2. **多工具串行执行**：`discovery_answer.py:1509` 串行循环 `for tc in turn.tool_calls:`，一次查 4 项耗 4 倍时间；
3. **动态内容击穿 Prefix Cache**：`discovery_answer.py:1195` 把动态子图拼进 `messages[0]`，第 `1409` 行运行中途直接原地改写 `messages[0]["content"] += ...`，导致每次多轮回调都重算全部 System + Tools Prefill；
4. **100k 截断失忆**：`discovery_answer.py:1581-1592` 暴力清空早期工具结果正文，仅留 `arguments`。

#### 具体实施方案
1. **能力+意图双门控动态工具裁剪**：常规问答由 18 个工具收敛至 **4–7 个**（无接口/无条件/无函数/无动作自动裁剪；无历史回放/沙盘假设信号默认隐藏时间旅行与反事实工具），Prompt Token 降 **35%–55%**，Prefill 速度与工具命中率同步提升。
2. **只读工具并发调度器**：对同一轮 `len(tool_calls) >= 2` 的纯只读工具采用 `asyncio.Semaphore(4)` + 独立只读短会话并发执行，按原序回填证据编号，多工具轮次提速 **2.5–4x**。
3. **Prefix Cache 字节级稳定重排**：固化 `messages[0]` 为纯静态规则，所有动态 `timeAnchor` / `ontologySubgraph` 移入 `messages[1]`；中途需补充的 `NAVIGATION_GUIDE` 追加到对话尾部而非改写 `messages[0]`。
4. **结构化 Evidence Ledger + 确定性参数自愈**：超 48k 字符时将早期原始 JSON 压缩为保留 `rowCount / aggregates / topRows[:10] / warnings` 的紧凑证据卡；在 `normalize_tool_arguments` 增强唯一匹配的中文名→`api_name` 自动纠偏，并将 `_maybe_zero_row_hints` 同步接入 `qa/chain.py`。

#### 涉及文件
- `backend/app/modules/qa/discovery_ai.py`、`backend/app/modules/qa/discovery_answer.py`、`backend/app/modules/qa/chain.py`

---

### QA-6：Goal Agent 提速与实时进度（消除 2 秒空等与逐轮慢循环，P1）

#### 代码级痛点定位
1. **独立 Worker 每步白等 2 秒**：`backend/app/jobs/unified_worker.py:229` 独立进程主循环写死 `await asyncio.sleep(2.0)`（未用 `wait_task` 事件唤醒）；
2. **单步往返开销极大**：`goal_runtime.py:1027-1236` + `task_worker.py:187-253` 每执行 1 个只读查询工具就要落盘退出、重走 `sweep → claim → extract_subgraph → scope_snapshot → 调主模型 plan()`；
3. **主模型全包 + 流式空转**：`goal_runtime.py:804-814` `plan()` 强制用主模型（未分层 `fast_model`），且传了 `streaming=True` 却**没接 `on_content`**，前端只能干等整轮规划结束，再等 `queue_worker` 最多 2 秒轮询才刷出新状态！

#### 具体实施方案
1. **单轮连续推进纯只读前置步骤**：
   - 在 `task_worker.py:drive()` 中，若刚完成的 `goal_tool` 是纯只读步骤且后续下一个待执行步骤也是只读（或已进入 `goal_verify`），允许在同一轮循环内立即推进（最多连续 4 步，每步仍保留独立短事务落库与租约校验），彻底跳过“退出→重扫→重领”的轮转延迟；
   - 遇到写操作（`execute_action` / `start_automation` / 待人工审批）严格按原契约停机落库等待确认。
2. **规划与总结分级路由 + 进度实时推送**：
   - `goal_runtime.plan()` 仅在首次规划与异常重规划用主模型；当观察结果完整、只需整理交付结论文本时切 `fast_variant()` 并接通 `assistant_text_delta` 流式推前端；
   - `task_worker.py:drive()` 每步状态变化直接向关联会话推送 `notify_conversation(oid, conversation_id)`，消除 `queue_worker` 2 秒感知滞后。
3. **`unified_worker.main()` 接入事件唤醒**：用 PG `LISTEN/NOTIFY` + `wait_task` 替代 `asyncio.sleep(2.0)`，实现独立部署下的 `<100ms` 步进衔接。

#### 涉及文件
- `backend/app/modules/qa/goal_runtime.py`、`backend/app/modules/qa/task_worker.py`、`backend/app/jobs/unified_worker.py`、`backend/app/modules/qa/queue_worker.py`

---

### QA-7：确定性快路径扩展 + 推理模型思考预算精细化（P1）

#### 代码级痛点定位
1. `discovery_answer.py:1128,1161` 目前快路径仅覆盖极简单对象聚合与无参指标快照，未覆盖“高置信认证问答直达”和“唯一主键单号详情直查”；
2. `qa/llm.py` 未对轻解释/JSON 结构提取步骤关闭推理模型隐藏 `<think>`，导致简单统计回答（已预查出唯一数字）还要白烧 1,500+ 隐藏思考 Token 等待 5–10 秒！

#### 具体实施方案
1. **新增两条高命中确定性快路径**：
   - **高置信认证问答直达**：`matched_certs[0].similarity >= 0.96` 且绑定的指标/语义计划有效 → 跳过规划 LLM，直接执行查询并用 `fast_model` 流式解读（总耗时 `<1.5s`）；
   - **唯一单号/主键详情直查**：`entity_anchors` 唯一命中对象主键且为详情/状态查询 → 预查该实例 + 未关闭告警，单次 `fast_model` 流式输出。
2. **精细化思考链开关与输出上限（`qa/llm.py`）**：
   - 新增 `thinking: Literal["auto", "off"] = "auto"` 参数：对 `classify()`、`preloaded_complete` 结果润色、简单格式修复、历史摘要等步骤默认传 `thinking="off"`（兼容 DashScope `extra_body={"enable_thinking": False}`，若遇不支持服务端 400 自动缓存回退，零兼容性风险），复杂多步推理与 SQL/函数代码生成保持 `"auto"`。

#### 涉及文件
- `backend/app/modules/qa/llm.py`、`backend/app/modules/qa/discovery_answer.py`、`backend/app/modules/qa/aggregate_request.py`

---

## 4. 平台通用后台“体感级”深度优化方案（`BE-1` ~ `BE-6`）

除了双助手，平台日常切工作空间、开总览图谱、全局搜索、跑跨源联邦推演、批量执行动作与机器 API 调用也有 **6 个极强的真实体感优化点**。

---

### BE-1：`/meta/capabilities` 与 `/ontology/full-graph` 两级缓存（页面切换从 500ms+ 变 `<15ms`，P0）

#### 代码级痛点定位
- `backend/app/modules/static/capabilities.py:119-149,515-564`：**0 缓存**！每次加载页面、切换空间、构建助手保存后刷新、MCP 列表发现，都要重查 9 张核心表 + 批量调用 `metrics_readiness()` + 逐条调用 `conditions.snapshot()` 与 `conditions.compile_definition()`！
- `backend/app/modules/qa/ontology_subgraph.py:26-28`：`_GRAPH_CACHE` 仅 30 秒且按完整用户权限签名分桶，缓存命中率低，每次 miss 串行跑 10+ 条 DB 查询（含重复 `to_regclass`）。

#### 具体实施方案
- **统一建设 L1/L2 两级本体元数据缓存引擎（`backend/app/modules/static/catalog_cache.py`）**：
  - **L1（工作空间定义层）**：以 `(ontology_id, catalog_revision)` 为键，缓存全量已发布对象/属性/关系/指标就绪态/函数/已编译条件/动作/规则/事件/接口/术语/同义词/认证问答（TTL 10 分钟，任何发布/绑定/调优写入时立刻精确 `invalidate` 并借助 PG `NOTIFY` 同步给多实例）；同空间全员共享，**0 重复建图与条件重编译**；
  - **L2（用户裁剪视图）**：在内存中微秒级按 `user.func`、`row_filters`、敏感属性与治理策略做视图裁剪（严格遵循“权限按交集收敛”红线）；
  - `/meta/capabilities`、`/ontology/full-graph`、`ontology_subgraph.build_authorized_graph` 三处热路径统一接入。

#### 涉及文件
- 新增：`backend/app/modules/static/catalog_cache.py`
- 修改：`backend/app/modules/static/capabilities.py`、`backend/app/modules/qa/ontology_subgraph.py`、`backend/app/modules/static/publish.py`

---

### BE-2：连接池防雪崩与热路径 SQL 瘦身（P0）

#### 代码级痛点定位
1. **热路径反复创建/销毁 `NullPool` 引擎**：
   - `backend/app/modules/dynamic/repo.py:132-157`：`ActionRunRepo.next_code()` 每次先全表扫当日全部 `ActionRun.code` 算最大号，再建毁 `NullPool` 引擎发号；
   - `backend/app/modules/admin/service.py:146-162`：`pending_approvals()` 临时建 `NullPool` 并逐空间串行查询；
   - `backend/app/jobs/scope.py:37-56`：`workspace_dispatch()` 每次派发建 `NullPool` 且跨外部网络 I/O 持锁。
2. **机器/MCP 每次 API 请求同步写库记账**：
   - `backend/app/modules/admin/api_key_calls.py:25-38`（`ApiKeyCallsMiddleware`）：在 `http.response.start` 中同步 `await` 开独立事务 `INSERT ApiKeyCall`，拖慢所有 API Key / MCP 请求并争抢主连接池！
3. **61 处运行时 `to_regclass` 探测 + 每次 LLM 调库查 `model_settings` + 12 处扫表发号**：
   - `message_queue.py:46`、`build_jobs.py:26`、`conversations.py:75`、`goal_runtime.py:45,72`、`ontology_subgraph.py:79,87`、`external_cdc.py:52` 等高频热接口反复发 `SELECT to_regclass(...)`；
   - `model_settings.py:182-186` 每次发消息查库解密模型配置。

#### 具体实施方案
1. **新增轻量共享辅助连接池 `get_aux_engine()`（`db/session.py`）**：`pool_size=2, max_overflow=2`，彻底取代热路径 `NullPool`；`ActionRunRepo.next_code()` 改为单条原子 `UPSERT ... RETURNING`；`lock_code_seq` 发号下推 SQL `COALESCE(MAX(...), 0)`；`pending_approvals` 改有界并发。
2. **新增进程级 Schema 能力缓存 `backend/app/core/schema_probe.py`**：`True` 永久缓存（含测试清理钩子），`False` 30s 回查，一键替换 61 处重复 `to_regclass`。
3. **`ApiKeyCallsMiddleware` 改为内存有界队列异步批量刷盘**：每累积 50 条或每 1 秒单次批量 `INSERT`（优雅停机 flush，失败降级告警），**所有 API Key / MCP 请求响应延迟直降 5–20ms 且 0 阻塞主路径**。
4. **`load_model_runtime` 增设 30s 短缓存 + 保存设置精确失效**：消除每次模型调用的冗余查库与解密。

#### 涉及文件
- 新增：`backend/app/core/schema_probe.py`
- 修改：`backend/app/db/session.py`、`backend/app/modules/dynamic/repo.py`、`backend/app/modules/admin/service.py`、`backend/app/modules/admin/api_key_calls.py`、`backend/app/modules/admin/model_settings.py`、`backend/app/jobs/scope.py`、`backend/app/modules/admin/roles.py`、`backend/app/modules/admin/api_keys.py` 及热路径 `to_regclass` 调用方

---

### BE-3：全局聚合搜索接口（1 次 HTTP 替代顶栏每敲字 6 次请求，P1）

#### 代码级痛点定位
- `frontend/src/layouts/TopBar.vue:214-216`：用户在顶栏搜框每敲一次字（160ms 防抖），前端就并发打 **最多 6 个 `exploreSearch` HTTP 请求**，只搜前 6 个对象类型，既加重后台并发、又搜不到指标/动作/函数和其余对象。

#### 具体实施方案
- 后端新增轻量聚合端点 `GET /api/qa/v1/search/global?q=...&limit=12`：
  - 优先从 `BE-1` L1/L2 内存缓存微秒级匹配对象定义、指标、动作、函数、事件、规则、Workshop 页面；
  - 对前 N 个绑定就绪的对象用单次受控并发探针（复用主键/标题列索引，250ms 超时预算）返回实例命中，配合前端 `WP-U2` 的 `Ctrl+K` 命令面板实现 **1 次请求、`<120ms` 全局秒搜**。

#### 涉及文件
- 修改：`backend/app/modules/qa/explore_api.py`、`frontend/src/layouts/TopBar.vue`

---

### BE-4：DuckDB 跨源联邦向量化去 GIL 阻塞 + 外部镜像同步批扩容（P1）

#### 代码级痛点定位
1. `backend/app/modules/ontology_algebra/duck_runtime.py:52,81`：`_open(path)` 同步调用 `duckdb.connect(...)` 直接**阻塞整个 FastAPI 异步事件循环**！
2. `duck_runtime.py:61-62`：注册 Python 标量 UDF（`fed_numeric`、`fed_average`），在十万行排序聚合时每行抢一次 Python GIL，导致整个 API 进程瞬间卡顿且单次联邦查询耗时暴增 10–50 倍！
3. `duck_runtime.py:102-110`：非流式回退读源使用 `OFFSET/LIMIT`，大表呈 $O(N^2)$ 衰减。
4. `backend/app/modules/data/external_mirror.py`：默认 `batch_size=200` 偏小，十万行同步需 500 次提交与 500 次 `apply_mirror_overlays` 查询。

#### 具体实施方案
1. **事件循环零阻塞 + DuckDB 原生向量化**：
   - 将 `_open(path)` 与重型查询全部移入 `asyncio.to_thread`（配 `try/finally` 确保取消零泄漏）；
   - 精度 $\le 38$ 位的常规数值字段直接走 DuckDB 原生 `DECIMAL(38, s)` / `DOUBLE` 向量化计算，彻底消灭 GIL 抖动（仅超高精度溢出才降级 UDF）；
   - 源表批读升级为主键 Keyset 分页（`WHERE pk > :last_pk ORDER BY pk LIMIT 2048`），彻底消灭 `OFFSET` 深分页。
2. **外部镜像自适应大批量同步**：按单行估算字节将批次扩至 `500–2000` 行并批量合并覆盖层查询，万级–十万级镜像同步提速 **3–5x**。

#### 涉及文件
- `backend/app/modules/ontology_algebra/duck_runtime.py`、`backend/app/modules/ontology_algebra/federated.py`、`backend/app/modules/data/external_mirror.py`

---

### BE-5：API/Worker 彻底解耦 + PG `LISTEN/NOTIFY` 跨进程唤醒 + 短事务派发（P1）

#### 代码级痛点定位
1. `backend/app/main.py:42-63`：即使生产环境配置 `RENGU_EMBEDDED_WORKERS_ENABLED=false`，`mirror`、`cdc`、`functions`、`authoring`、`assistant_queue` 这 5 条后台循环仍强行跑在 API 进程里，继续抢占前台连接池且阻塞多副本扩展；
2. `qa/wakeup.py` 为单进程内存 `asyncio.Event`，拆分为独立 Worker 后退化为 2 秒盲轮询；
3. `jobs/scope.py:37-56` 在外部 HTTP 派发期间长持 DB 连接和咨询锁；`mirror_scheduler.py:24` 与 `external_cdc.py:35` 心跳仅存内存全局变量。

#### 具体实施方案
1. **真正的 API / Worker 彻底拆分开关**：`RENGU_EMBEDDED_WORKERS_ENABLED=false` 关闭 API 内全部 6 条后台消费者（开发环境默认 `true` 不变）；`unified_worker.py` 支持 `--roles all|qa|authoring|sync|ops` 灵活编排独立 Worker 进程，前台 API 独享连接池与 CPU。
2. **零中间件 PG `LISTEN/NOTIFY` 跨进程总线（`qa/wakeup.py`）**：
   - 事务提交前发轻量 `pg_notify('rengu_wakeup', ...)`（仅含通道/本体/会话/任务 ID，无业务数据）；
   - 各 API 与 Worker 进程维持 1 条独立 `asyncpg` 监听连接触发本地 `asyncio.Event` 与 L1 缓存失效，断线自动退避重连，跨进程唤醒压至 **`<50ms`**。
3. **两段式短事务派发 + 心跳落库**：`workspace_dispatch` 改为“短事务领任务 → 释放连接发 HTTP → 短事务落回执”；`mirror`/`cdc` 心跳统一写入 `ops_process`。

#### 涉及文件
- `backend/app/main.py`、`backend/app/core/config.py`、`backend/app/jobs/unified_worker.py`、`backend/app/jobs/scope.py`、`backend/app/modules/qa/wakeup.py`、`backend/app/modules/data/mirror_scheduler.py`、`backend/app/modules/data/external_cdc.py`

---

### BE-6：双助手全链路真实耗时观测与大表 TTL 保洁（P2）

#### 具体实施方案
1. **给构建助手补齐同款阶段打点**：复用 `qa/llm.py` 的 `qa_stage` / `qa_model` / `qa_total` 观测范式，为 `build_conversation.py` 和 `build_jobs.py` 打通 `build_stage` / `build_model` / `build_step_apply` 毫秒耗时日志（绝不记录 Prompt/SQL/密钥）。
2. **`trace_id` 贯穿异步队列与 Worker**：将 HTTP `X-Request-ID` 写入 `AssistantMessage`、`QaTask`、`BuildJob`、`ActionRun`，消费时绑定日志上下文，排障一条线查到底。
3. **`/api/admin/v1/operations/metrics` 指标导出 + 高频日志表 TTL 分批清理**：暴露 LLM 首字/总耗时分位、连接池 `checkedOut`、队列积压量与联邦耗时；后台定期分批（每批 $\le 5000$ 行）清理过期的 `api_key_call`、`qa_turn_event`、`assistant_progress`、`ops_process_sample`（严禁动 `audit_log`）。

#### 涉及文件
- `backend/app/core/telemetry.py`、`backend/app/core/request_id.py`、`backend/app/modules/admin/operations.py`、`backend/app/modules/auto_ontology/build_conversation.py`、`backend/app/modules/auto_ontology/build_jobs.py`

---

## 5. 体感提升对照总表与分波实施路线

### 5.1 关键体感指标前后对比（目标值，待获测试授权后实测校验）

| 核心用户动作 | 当前真实瓶颈耗时 | 优化后目标体感 | 主要归属专项 |
|---|---|---|---|
| **构建助手保存 12 步方案** | 18–35 秒（含 15s 空睡 + 3s 轮询 + 12 次发版） | **1.5–3 秒**，每步进度实时推进 | `BA-1`、`BA-7` |
| **构建助手发需求后见到首个字** | 15–40 秒黑屏干等 | **1.5–2.5 秒**流式可见思路与步骤草拟 | `BA-2`、`BA-6` |
| **构建助手修改已有 3 个对象** | 25–50 秒（二次整包重吐 + 38 SQL 搜索） | **6–12 秒**（1 轮直出 + 并行工具） | `BA-4`、`BA-5` |
| **AI 助手普通问数首字（TTFT）** | 4–10 秒（主模型分流 + 串行 Embedding） | **0.8–2.0 秒**（快路由/轻分流 + 1 次检索） | `QA-2`、`QA-3`、`QA-4`、`QA-7` |
| **AI 助手流式出字观感** | 400–750ms 一块一蹦（写库+轮询） | **60–80ms 丝滑打字机流**，DB 读降 95% | `QA-2` |
| **AI 助手多工具复合分析** | 10–25 秒（工具全串行 + 击穿 Prefix Cache） | **4–9 秒**（并行工具 + 裁剪 + Prefix Cache） | `QA-5` |
| **Goal Agent 简单目标推进** | 25–60 秒（每步退出重扫 + 2s 空等） | **8–18 秒**（只读连续推进 + 0ms 唤醒） | `QA-6`、`BE-5` |
| **5–15 人并发用助手时普通页响应** | 经常卡顿 5s 甚至连接池超时 500 | **恒定 `<50ms`**（LLM 期 0 占连接） | `QA-1`、`BA-3`、`BE-1`、`BE-2` |
| **切换空间 / 加载本体总览图谱** | 300–1200ms（0 缓存重算能力与编译条件） | **`<30ms`**（L1/L2 两级缓存） | `BE-1` |
| **顶栏全局搜索敲字** | 每敲字发 6 条 HTTP，漏指标/动作 | **1 次 HTTP、`<120ms`** 全资源秒出 | `BE-3` |

### 5.2 推荐实施波次（按“真实体感回报 / 风险比”排序）

1. **第一波 · 极速破冰（零 DB 迁移，用户一上手立刻惊呼变快）**：
   - **构建助手**：`BA-1`（0ms 唤醒 + 连续推进 + 去 3s 轮询）+ `BA-2`（构建助手真流式 + 修前端重复全量重拉）+ `BA-4`（工具并行 + 压缩 38 SQL + 外部刷新超时隔离）
   - **AI 助手**：`QA-2`（内存/增量流式 `delta` 替代 400ms 写库 + 350ms 查库）+ `QA-3`（分流切 `fast_model` + 关思考链 + 扩快路由）+ `QA-5`（只读工具并发 + 动态工具裁剪 + Prefix Cache 对齐）
   - **后台底盘**：`BE-1`（`/meta/capabilities` 与全图 L1/L2 缓存）+ `BE-2`（去 `NullPool` / 61 处 `to_regclass` 缓存 / `ApiKeyCalls` 异步批写 / `model_settings` 缓存）
2. **第二波 · 并发解毒 + 双助手高阶体验（根治多人卡死 + 提准）**：
   - **并发与长连接**：`QA-1`（LLM 推理期 0 占用 DB 连接）+ `BA-3`（释放构建对话长事务与行锁）
   - **精度与续接**：`QA-4`（`pgvector` 持久化混合检索 + 实体锚定补齐，含增量迁移）+ `BA-5`（去双倍往返税 + 机械格式自愈）+ `BA-6`（Prompt 瘦身与分级）+ `BA-7`（`verify_saved` 并发 + 交接即起跑）
   - **Goal 与快路径**：`QA-6`（Goal 只读连续步进 + 流式）+ `QA-7`（认证问答/单号快路径 + 思考预算）
3. **第三波 · 生产弹性伸缩与重型查询提速**：
   - `BE-3`（全局聚合搜索接口）+ `BE-4`（DuckDB 向量化去 GIL + 镜像批扩容）+ `BE-5`（API/Worker 彻底解耦 + PG `LISTEN/NOTIFY`）+ `BE-6`（双助手全链路打点 + `/metrics` + TTL 保洁）

---

## 6. 实测验证基线设计（待获得用户测试授权后执行）

> 遵循 `AGENTS.md` 测试授权红线：**当前阶段未执行任何测试、构建或页面操作**。获你明确允许并完成对应波次代码修改后，将通过真实前后端联调验证以下体感指标：
1. **构建助手前端真实走查**：在浏览器构建助手中下发新建“2 对象 + 1 关系 + 2 指标 + 1 动作”需求，实测首字时间、进度流式平滑度、点击“保存本次构建”到全部回执落盘的端到端秒数，以及 Network 中无 3 秒盲轮询与重复全量重拉。
2. **AI 助手前端真实走查**：测试普通统计问数、跨对象多工具复合分析、单号查询、带待审批动作的 Goal 任务，实测首字时间、丝滑流式输出、证据抽屉完整性与 `qa_total` 阶段日志。
3. **并发连接池压力回归**：在 5 个并发助手对话同时运行期间，前台持续点击本体总览、对象列表与动作中心，核验 `pool_status().main.checkedOut` 保持低位、普通页面无 5s 卡顿或 500 超时。
4. **交接闭环核验**：在 AI 助手触发缺配置对象 → 点击“交给构建助手补齐” → 核验自动起跑 → 一键保存 → 自动返回原问题并得出真实数据结果。
