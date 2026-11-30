# 双助手（AI 助手 · 构建助手）可观测思考过程、动态 Agent 循环与精准纠偏设计方案

> 创建日期：2026-11-23 · 状态：**深度诊断与实施方案（尚未开始改码/未跑测试）**
>
> 配套文档：
> - 全栈优化总纲：[26-11-23-platform-optimization-plan.md](26-11-23-platform-optimization-plan.md)
> - 后台真实体感与双助手性能白皮书：[26-11-23-perceived-performance-and-assistants-deep-dive.md](26-11-23-perceived-performance-and-assistants-deep-dive.md)
>
> 核心目标：彻底打破当前 AI 助手与构建助手“**看不到真实思考、像固定轮次模板、回答完过程即消失、答错不知从何提示更改**”的黑盒体验，在不违背 `AGENTS.md` “回答优先、证据独立查看”红线的前提下，将双助手升级为**像现代专业 Agent 软件一样每步思考透明、动态探索自愈、支持“指哪改哪”精准纠偏**的工作台。

---

## 1. 现状源码诊断：为什么看不到 AI 思考过程，还像“固定轮次”？

对后端 LLM 封装、探索问答引擎、构建对话引擎、队列进度表与前端对话组件逐行审计后，确认以下 **5 处精确根因**：

### 1.1 后端主动销毁了模型的真实思考内容（零捕获、零保留）
1. **原生推理流字段完全未读取**：
   - `backend/app/modules/qa/llm.py:535-541` 与 `657-662` 在解析 OpenAI 兼容流式 `delta` 时，只读取了 `delta.content`，**完全忽略了推理模型（Qwen3 / DeepSeek-R1 / QwQ 等）的 `delta.reasoning_content` 字段**。
2. **内嵌 `<think>` 思考块被直接正则删除**：
   - `backend/app/modules/qa/llm.py:198-204`（`strip_thinking_tags`）、`230-253`（`_safe_stream_text`）以及 `backend/app/modules/auto_ontology/llm.py:154,262` 将模型输出的 `<think>...</think>` 一律删除销毁，没有分流为独立的 `reasoning` 轨道。
3. **调用工具前的真实推理文字被主动擦除**：
   - `backend/app/modules/qa/discovery_answer.py:1482-1485`：当模型在发起 `tool_calls` 前同步输出了推理说明（如“先核对订单状态枚举，再按门店汇总”），代码直接执行 `await text_sink(""); preview = ""` 将其清空，且不会写入最终回答记录。

### 1.2 所谓“思考进度”实为 5–8 句写死的模板文案（纯黑盒）
- 数据表 `assistant_message_progress`（`backend/app/modules/qa/queue_models.py:28-34`）仅包含 `kind: String(40)` 与 `label: String(300)` 两个纯文本列，无任何结构化详情字段；
- 后端发射的全是笼统静态标签：
  - **AI 助手**：`queue_worker.py:193` `"正在理解问题并选择本体能力"` → `discovery_answer.py:1455` `"正在基于本体子图推理"` → `discovery_answer.py:1498` `"正在执行本体能力（2 项：查询实际对象记录、计算指标）"` → `"正在根据实际证据整理回答"`；
  - **构建助手**：`build_conversation.py:459-464,621` `"正在结合已有定义组织构建方案"` → `"正在检索已有对象与能力"` → `"正在读取定义及原版本"` → `"正在检查方案依赖和需求覆盖"`。
- **用户完全看不到决定成败的关键事实**：
  - AI 助手到底**命中了哪些对象/指标/实体单号**？**具体用了什么筛选条件、时间区间和排序**？某次查询为什么返回 0 条？是否发生过报错或自动重试？
  - 构建助手**搜到了哪些已有定义和真实源表**？为什么决定**新建对象**而不是**复用已有对象**？方案校验到底哪一步失败导致重试？

### 1.3 运行过程“阅后即焚”，回答完成后彻底消失
- **AI 助手**：`frontend/src/pages/qa/components/QaConversation.vue:410-440` 中，可展开的 `.qa-think-bar` **只渲染在 `outgoing`（运行中的临时消息）上**。一旦回答落库转入正式 `TURNS`（第 332–383 行），`.qa-think-bar` 瞬间蒸发，正式回答下只剩一句简短的 `来源：本体图谱实证（…）`，`turn.snapshot.answer.evidence` 与 `discoveryReads` 里的完整步骤证据并未呈现给用户！
- **构建助手**：`backend/app/modules/auto_ontology/models.py:37-51` 的 `BuildMessage` 表**根本没有保存过程轨迹的字段**；运行中仅在 `AssistantQueue.vue:56,81-85` 的弹窗里展示几行纯文字“处理进度”，完成后彻底无迹可寻。

### 1.4 源码中确实存在“固定轮次 / 僵化套路”约束
- **AI 助手被 Prompt 强制压缩为 2 轮模板**：`backend/app/modules/qa/discovery_answer.py:129` 硬性指令模型 *“必须在第 1 轮一次性批量调用，拿齐证据后第 2 轮直接输出 answer！”*，抑制了复杂问题下的“提出假设 → 查证 → 发现异常/0 行 → 调整思路再查 → 交叉验证”自主多步推理；同时 `stalled >= 3`（第 1440 行）强停时未透明展示前 3 次分别卡在何处；`chain.py:83` 的 `FIX_RETRIES = 1` 仅允许 1 次 SQL 修正。
- **构建助手硬限固定循环与整包重做**：`build_conversation.py:618` 写死 `while attempts < 10:`、`assistant.py:366` 仅 `for attempt in range(2):`，且未向用户暴露每轮究竟在做检索、读表、起草还是修错，用户体感就是“黑屏转圈等几轮后直接蹦出一个结果或一句报错”。

### 1.5 结果出错时缺乏“定位错因 → 精准纠偏”抓手
当 AI 助手算错数或构建助手建偏模型时，用户无法判断错在**召回阶段、筛选口径阶段、关联方向阶段、选表阶段还是总结阶段**，只能模糊地说“不对，重来”，导致反复无效拉扯。

---

## 2. 设计原则：与 `AGENTS.md` “回答优先”的完美平衡

`AGENTS.md` 明确要求：“*当前智能助手交互要求为回答优先，提供审批模式和自动模式。聊天正文聚焦回答、必要的问题及待审批操作，运行证据通过独立详情查看。*”

**“回答优先”绝不等于“过程黑盒”**。本方案采用业界顶尖 Agent 工作台（Claude / ChatGPT Thinking / Cursor / Antigravity）的 **三层渐进式透明架构**，兼顾日常清爽阅读与深度排错纠偏：

```mermaid
flowchart TB
  L1["第 1 层 · 聊天流折叠思考条（克制 · 回答优先）<br/>运行中：实时流式展开思考摘要 + 具体工具卡片<br/>完成后：自动收起为回答上方 1 行极简胶囊（点击随时展开）"]
  L2["第 2 层 · 历史轮次永久可回溯（双助手统一）<br/>AI 助手（问数 + Goal）与构建助手每轮均持久化 AgentTrace<br/>刷新页面 / 切换历史会话后随时展开复盘每一步"]
  L3["第 3 层 · 独立「运行轨迹与纠偏」详情抽屉<br/>完整入参 / 观测样本 / 报错自愈日志 / 原始推理原文<br/>每步自带「纠正这一步」按钮，一键带入精准修改指令"]

  L1 --> L2 --> L3
```

### 必守安全与权限边界
1. **统一脱敏管线**：所有推送与落库的思考文本、工具入参和观测摘要必须经过凭证正则过滤（API Key / Bearer / 密钥前缀）及治理脱敏策略，绝不借思考过程泄露数据源密码、系统提示词或内部令牌。
2. **严格遵守 RLS 与字段权限**：轨迹中记录的对象样例和字段列表严格取自当前访问者已授权视图，受限字段按治理规则脱敏或隐藏，不越权暴露未授权表或行数据。

---

## 3. 统一 Agent 思考与执行轨迹契约（`AgentTrace v1`）

**AI 助手（探索问答 + Goal 任务）与构建助手共用同一套前后端轨迹协议**，彻底消灭多套割裂的进度视图。

### 3.1 统一数据结构（`AgentTrace`）

```ts
export interface AgentTrace {
  schemaVersion: 1;
  channel: 'qa' | 'goal' | 'build';
  status: 'running' | 'completed' | 'failed' | 'stopped';
  totalDurationMs: number;
  summary: string;             // 收起胶囊一句话，如 "已思考 2.4s · 3 步探索 · 查证 2 项真实数据"
  steps: AgentTraceStep[];
}

export interface AgentTraceStep {
  id: string;                  // 稳定步骤编号，如 "step-1"（供「纠正这一步」精准定位）
  index: number;               // 1 起序号
  kind: 'grounding' | 'thinking' | 'tool_call' | 'reflection' | 'plan_draft' | 'verification';
  title: string;               // 面向业务的中文短标题，如 "查询「订单」记录" / "检索已有对象与来源表"
  status: 'running' | 'ok' | 'warning' | 'error' | 'repaired';
  startedAt: string;
  durationMs?: number;
  reasoning?: string;          // 该步对应的真实模型思考文本（来自 reasoning_content / <think> / 工具前推理）
  summary?: string;            // 一句话业务化结果摘要，如 "命中 142 条记录（华东区 · 2026-10-01 起）"
  tool?: {
    name: string;              // 内部工具名（仅详情抽屉次级展示）
    displayName: string;       // 业务中文名
    inputs: { label: string; value: string }[];   // 已翻译为中文属性/口径的结构化入参！
    rawArguments?: Record<string, unknown>;       // 仅抽屉底层折叠查看
  };
  observation?: {
    rowCount?: number;
    matchedItems?: string[];   // 如命中的对象名、指标名、源表名、已有定义名
    warnings?: string[];
    error?: string;
    samplePreview?: Record<string, unknown>[];    // 最多 3 条脱敏样例，供核对是否查偏
  };
  steerable?: {
    hint: string;              // 一键纠偏预填模板，如 "针对第 2 步查询「订单」：请调整筛选条件..."
    targetRef?: Record<string, unknown>;          // 结构化锚点回传给后端
  };
}
```

### 3.2 六类标准步骤的真实信息含量对比

| 步骤类型 (`kind`) | 旧版黑盒文案 | 新版 `AgentTrace` 真实可见内容（AI 助手 / 构建助手示例） |
|---|---|---|
| **`grounding`**<br/>语义召回与锚定 | `正在理解问题并选择本体能力` | **AI 助手**：命中对象「订单」「门店」、指标「复购销售额(v2)」、实体单号 `PO-202611-002`、时间基准 `2026-10-01 ~ 2026-10-31`。<br/>**构建助手**：定位当前上下文选中对象「工单」，识别关联原问题缺口 2 项。 |
| **`thinking`**<br/>模型真实思考 | *(被 `strip_thinking_tags` 删除)* | 实时流式展示模型原声推理思路（如：“用户问华东区 10 月异常订单，需先按大区筛选门店再沿关联查订单，同时核对是否存在未关闭超时告警…”）。 |
| **`tool_call`**<br/>工具执行与入参 | `正在执行本体能力（2 项）` | **AI 助手**：`查询「订单」` · 条件：`大区 = 华东`、`下单日期 ≥ 2026-10-01` → **返回 142 条**（`180ms`）。<br/>**构建助手**：`读取来源表 erp.t_order_hdr` → **24 列，主键 `order_no`，外键 2 个**（`95ms`）。 |
| **`reflection`**<br/>异常反思与自愈 | *(隐藏在内部重试里)* | **AI 助手**：原条件 `状态 = 待回访` 返回 **0 条** → 自动抽样库内真实枚举 `待跟进 / 已关闭` → 改用 `状态 = 待跟进` 重查命中 **28 条**。<br/>**构建助手**：第 3 步关系基数 `1:N` 已自动规范为 `1 : N`；检测到已存在对象「客户(`OBJ-002`)」，决定**复用而非新建**。 |
| **`plan_draft`**<br/>方案/动作起草 | `正在检查方案依赖` | **AI 助手 Goal**：拟定 2 步待审批方案（修改工单状态 + 触发通知），前置条件核验通过。<br/>**构建助手**：拟定 5 步构建方案（新建 1 对象 + 1 关系 + 1 托管绑定 + 2 指标），覆盖全部 2 项业务问题。 |
| **`verification`**<br/>边界与完备性核验 | *(仅偶尔在正文角落提一句)* | 已读取完整数据（未截断）/ 分页共 320 条仅分析前 50 条 / 对象「库存」尚未绑定数据源，建议交构建助手补齐。 |

### 3.3 四轨分离实时流式协议（与 `QA-2` 联动）
在 SSE 通道（`/api/qa/v1/assistant-queue/stream`）中，将思考流、步骤流、正文流严格分离，不再互相覆盖或污染：
- `event: trace_step`：新增或更新某一步的状态/入参/结果摘要/耗时（步骤开始即推 `running`，结束即推 `ok/warning/error`）；
- `event: reasoning_delta`：增量推送当前步骤的真实思考文字片段（60–80ms 节流，支持边想边看）；
- `event: answer_delta`：增量推送面向用户的最终回答正文（仅正文，绝不混入 `<think>` 或工具 JSON）；
- `event: snapshot`：仅在连接初始化与状态跃迁（`completed / waiting / failed`）时下发最终落盘状态。

---

## 4. 打破“固定轮次”：升级为自适应动态 Agent 推理循环

为了让双助手真正像专业 Agent 一样“**简单问题一步直达，复杂问题自主多步深挖与反思**”，需同步调整 AI 助手与构建助手的循环调度机制：

### 4.1 AI 助手：从“强制 2 轮模板”升级为“证据驱动动态 ReAct 循环”
1. **解除机械 2 轮约束（`discovery_answer.py:129`）**：
   - 将 Prompt 中“必须在第 1 轮批查、第 2 轮必答”修改为分层策略：
     - **简单确定性问题**：继续走确定性快路径（`QA-7`）或 1 轮批查直出，保持极速（1–2 秒）；
     - **复杂归因 / 多跳排障 / 空结果求证问题**：明确允许模型采用 **“假设 → 查证 → 观察结果 → 反思补查/修正口径 → 交叉核对 → 交付结论”** 的动态多步循环，每步自主决定是否需要补充查询。
2. **以“真实信息增量 + 动态预算”替代死板轮次截断**：
   - 保留防死循环保护（连续 2 次无新增有效证据或达到单轮时间/成本预算上限时，优雅进入收尾总结），但**不再人为限定 2 轮**；
   - 触发收尾时，将前序已验证证据与未解决卡点清晰写入 `verification` 步骤，透明告知用户“查到了什么、卡在哪一步、为什么停下”。
3. **兼容全部模型的真实思考捕获（`qa/llm.py`）**：
   - **原生推理模型（Qwen3 / DeepSeek-R1 / QwQ 等）**：同步采集 `delta.reasoning_content` 与 `<think>...</think>` 流，实时发往 `on_reasoning` 轨道；
   - **普通非推理模型（如标准 GPT / Qwen-Plus / GLM 等）**：在原生 `tools` 模式下，鼓励模型在每次调用工具同轮的 `content` 中用 **1–2 句自然中文**简述“本步推理动机与核查意图”（例如：“先查华东区门店清单，再按门店汇总 10 月订单额以定位下滑门店”），**删除 `discovery_answer.py:1482-1485` 清空 `turn.content` 的逻辑**，将其作为该步 `thinking` 写入轨迹并实时展示！
4. **NL2SQL 反思纠错透明化（`qa/chain.py:83`）**：
   - 将 `FIX_RETRIES` 从 `1` 提升至 `2`，遇到 SQL 报错或 0 行时注入真实枚举样例，将每次失败 SQL、报错原因、修正后 SQL 以 `reflection` 步骤记录进 `AgentTrace`。

### 4.2 构建助手：从“黑屏 10 轮盲跑”升级为“分阶段透明建模 Agent”
1. **将隐藏循环转为清晰 5 阶段动态推进（`build_conversation.py`）**：
   - **阶段 1 · 需求拆解与复核**：列出本轮要覆盖的业务问题清单（实时可见）；
   - **阶段 2 · 已有定义检索与复用判断**：实时展示搜到了哪些对象/关系/指标/动作，并让模型在思考中显式交代“复用哪些、新建哪些、为什么”；
   - **阶段 3 · 真实数据源表结构核对**：实时展示查到哪些源表、读了哪些主键/外键/列映射；
   - **阶段 4 · 依赖拓扑与方案起草**：流式起草步骤时，实时推步骤进度卡片（`起草第 2/5 步：新建关系「门店-订单」`）；
   - **阶段 5 · 合同校验与局部自愈**：若有机械格式问题自动归一化并记 `repaired`；若有语义冲突，清晰展示冲突字段与修正原因，不再黑屏重试。
2. **动态步数上限与可中断续跑**：
   - 将 `build_conversation.py:618` 死板的 `attempts < 10` 替换为“有效探索进展预算”（最多 8 轮有效探索 + 最多 2 次局部纠错，无进展即主动向用户提问确认，并保留已探索的发现记录到轨迹中）；
   - `assistant.py:366` 单模块编辑同样记录每次生成的思考与校验修正轨迹。

---

## 5. 后端存储与接口改造清单

### 5.1 LLM 层双轨分流（`qa/llm.py` & `auto_ontology/llm.py`）
- 扩展 `ToolTurnResult` 增加 `reasoning: str = ""`；
- 封装通用流式分流器 `StreamThoughtSplitter`：
  - 优先捕获 `getattr(delta, "reasoning_content", None)` 或 `getattr(delta, "reasoning", None)`；
  - 同时状态机流式解析 `delta.content` 中的 `<think>...</think>` 标签（支持跨 chunk 拆分标签边界，不漏不乱码），将 `<think>` 内部实时路由给 `on_reasoning`，标签外部路由给 `on_content`；
  - 对非推理模型的 `tool_calls` 轮次，将 `turn.content` 保留并作为本轮 `thinking` 步骤正文回传给上层，**严禁再清空丢弃**。

### 5.2 中文业务入参翻译器（让业务用户也能看懂每一步！）
- 新增 `backend/app/modules/qa/trace_formatter.py`（双助手共用）：
  - 根据当前已缓存的本体子图/定义字典，把原始工具参数中的英文 `api_name` 和编码自动翻译成人类可读的中文键值对：
    - 原始：`{"objectType":"OBJ-001","filters":{"region_code":"east","status":"pending_followup"}}`
    - 展示：`对象 = 订单` · `大区 = 华东` · `状态 = 待跟进`（原始 JSON 折叠留在详情抽屉底层，业务人员与研发各取所需）。

### 5.3 持久化与接口设计（历史永久可回看）
| 通道 | 持久化位置 | 是否需要 DB 迁移 | 读取接口 |
|---|---|---|---|
| **AI 助手（普通探索/问数）** | 紧凑摘要写入 `QaTurn.snapshot["answer"]["agentTrace"]`（单轮上限 $\le 32\text{KB}$）；完整明细入 `QaTurnEvent`（`event_name="trace"`） | **无需迁移**（复用现有 JSONB 列） | 会话详情自带摘要；按需 `GET /api/qa/v1/turns/{turnId}/trace` 拉取完整推理原文与原始入参 |
| **AI 助手（Goal 任务）** | 复用既有 `QaTaskStep`，新增轻量字段或通过统一适配器投影为 `AgentTrace v1` | 无需迁移 | 复用现有任务详情接口，新增 `agentTrace` 视图字段 |
| **构建助手（对话 & 方案）** | 增量迁移为 `ontology_build_message` 增加可空 JSONB 列 `trace`；为 `assistant_message_progress` 增加可空 JSONB 列 `detail` | **需 1 步轻量可空列迁移**（`auto_ontology_0101_message_trace.py`） | `GET /api/ontology/v1/assistant/conversations/{code}` 自动返回每条助手消息的 `trace` 摘要；按需拉完整详情 |

---

## 6. 前端 Agent 思考 UI 与“指哪改哪”精准纠偏交互设计

严格遵循 `AGENTS.md` 视觉标准（浅色 `#1f5fd1` / 海军蓝 `#2563EB`·`#212D4B`·`#19233C`；极简无冗余说明；回答优先）。

### 6.1 共享组件：`frontend/src/components/AgentTracePanel.vue`（AI 助手 + 构建助手通用）

#### A. 运行态（实时流式展开，看得见 AI 正在怎么想、怎么查）
位于回答正文上方，采用极简左侧 `2px` 引导竖线时间轴（无厚重卡片套卡片）：
- **顶部标题栏**：旋转微标 + 当前实时动作（如 `正在思考与查证 · 已用 1.8s`）+ 右侧收起按钮 + 停止生成按钮；
- **步骤流**：
  - 思考节点：柔和 `12.5px` 次级灰字（`var(--text-2)`）实时流式打印推理思路（超 6 行自动柔和滚动，可一键展开全文）；
  - 工具节点：紧凑单行芯片呈现 `✓ 查询「订单」` + 中文条件胶囊（`大区=华东`、`日期≥2026-10-01`）+ 右对齐 `142 条 · 0.18s`；
  - 反思/自愈节点：琥珀微标 `↻ 自动修正：原条件「状态=待回访」返回 0 条，已改用库内枚举「待跟进」重查`。

#### B. 完成态（自动收起，严守“回答优先”）
回答正文生成完毕后，思考面板平滑收起为回答正上方 **1 行高信噪比胶囊**（`height: 30px`）：
- 示例：`已完成思考（2.4s · 3 步 · 查证 2 项真实数据 · 自动修正 1 次） ▾`
- 用户需要确认口径或发现答案有疑点时，**单击胶囊原地展开完整步骤时间轴**；点击右上角 **「在详情中查看」** 滑出右侧独立 `DetailDrawer` 查看完整原始入参、SQL/源表结构、抽样记录与原始推理全文。
- 顶部轻量偏好（存 `localStorage`）：支持在“更多菜单”勾选「默认展开思考过程」，满足调试期全程直看需求。

### 6.2 核心杀手锏：「针对此步纠偏（Steer This Step）」闭环

解决你最核心的痛点——**“AI 错了，我能立刻知道错在哪一步，并精准告诉它怎么改”**：

```mermaid
sequenceDiagram
  actor User as 用户
  participant UI as AgentTracePanel + 输入框
  participant API as 后端 QA / Build 助手

  User->>UI: 发现答案不对，点开思考胶囊
  UI-->>User: 看到第 2 步「查询订单」条件用了「状态=已下单」而非「已支付」
  User->>UI: 点击第 2 步右侧「纠正这一步」
  UI->>UI: 输入框上方挂载引用标签 [纠正第 2 步 · 查询「订单」] 并自动聚焦
  User->>UI: 输入“这里应该筛选状态=已支付，不是已下单”并发送
  UI->>API: 附带 correctionContext { sourceTurnId, stepId, stepSummary, originalInputs }
  API->>API: 直接将纠偏锚点注入上下文（跳过无关重新摸索），按修正条件重查/重规划
  API-->>UI: 流式展示新的思考轨迹（标记“按用户对第 2 步的纠偏重查”）并输出正确结果
```

具体支持以下高频精准纠偏动作：
1. **AI 助手纠偏**：
   - 在 `grounding`（召回步）点「纠正这一步」→ 快捷提示：“改用其他对象/指标（如不用『销售额(含税)』，改用『实付金额』）”；
   - 在 `tool_call`（查数步）点「纠正这一步」→ 自动带入该步的对象与条件清单，用户只需改其中出错的筛选值、时间范围或分组维度；
   - 在 `reflection` / 报错步点「纠正这一步」→ 直接说明业务真实口径或一键触发「交给构建助手补齐」；
   - **进阶联动**：用户点踩纠偏成功后，可一键将该次纠偏沉淀为「同义词」或「认证问答」（联动总纲 `WP-A3`），以后永久不再犯同类错误！
2. **构建助手纠偏**：
   - 在 `search` / `read` 步点「纠正这一步」→ 例如：“不要新建对象，请直接修改已存在的对象「采购单」”；
   - 在 `source_read` 步点「纠正这一步」→ 例如：“不要用 `ods_order` 表，改用 `erp.t_order_main` 表映射”；
   - 在 `plan_draft` 步点「纠正这一步」→ 例如：“第 3 步指标的默认过滤应排除测试门店，保留其余步骤不变”。

---

## 7. 涉及文件与分阶段实施路线

### 7.1 涉及文件清单
- **后端新增**：
  - `backend/app/modules/qa/trace_formatter.py`（统一 `AgentTrace` 构建器、流式 `<think>`/`reasoning_content` 分流器、中文业务入参翻译器与凭证脱敏器）
  - 增量迁移 `auto_ontology_0101_message_trace.py`（为 `ontology_build_message` 加可空 `trace` JSONB 列，为 `assistant_message_progress` 加可空 `detail` JSONB 列）
- **后端修改**：
  - `backend/app/modules/qa/llm.py`、`backend/app/modules/auto_ontology/llm.py`（双轨采集 `reasoning_content` + `<think>`，增加 `on_reasoning` 回调）
  - `backend/app/modules/qa/discovery_answer.py`、`backend/app/modules/qa/chain.py`、`backend/app/modules/qa/goal_runtime.py`（保留工具前思考、解除机械 2 轮模板、发射结构化步骤事件、落盘 `agentTrace`、支持 `correctionContext` 精准纠偏入参）
  - `backend/app/modules/auto_ontology/build_conversation.py`、`backend/app/modules/auto_ontology/conversations.py`、`backend/app/modules/auto_ontology/models.py`（分阶段发射构建轨迹、落库 `BuildMessage.trace`、支持 `correctionContext`）
  - `backend/app/modules/qa/queue_worker.py`、`backend/app/modules/qa/message_queue.py`、`backend/app/modules/qa/wakeup.py`（四轨 SSE 事件 `trace_step` / `reasoning_delta` / `answer_delta` / `snapshot`）
- **前端新增**：
  - `frontend/src/components/AgentTracePanel.vue`（双助手共享思考折叠条 + 步骤时间轴 + 独立轨迹详情抽屉 + 「纠正这一步」按钮）
- **前端修改**：
  - `frontend/src/api/assistantQueue.ts`、`frontend/src/composables/useAssistantQueue.ts`（消费四轨增量事件）
  - `frontend/src/pages/qa/components/QaConversation.vue`、`QaUnifiedWorkbench.vue`、`QaComposer.vue`（历史轮次永久保留思考胶囊 + 输入框纠偏引用标签）
  - `frontend/src/components/BuildAssistant.vue`、`frontend/src/components/AssistantQueue.vue`（构建助手接入同一 `AgentTracePanel.vue` 与纠偏标签）

### 7.2 分阶段实施计划
1. **阶段 1 · 零迁移快速可见（与第一波流式优化并行）**：
   - 打通 `qa/llm.py` + `auto_ontology/llm.py` 的 `reasoning_content`/`<think>` 双轨分离与工具前推理保留；
   - 落地 `trace_formatter.py` 中文入参翻译 + SSE `trace_step`/`reasoning_delta` 推送；
   - 上线 `AgentTracePanel.vue`：AI 助手运行态与历史态（复用 `QaTurn.snapshot`）**立刻可见完整思考过程**，构建助手运行态同步可见。
2. **阶段 2 · 构建助手永久回溯 + Goal 轨迹统一**：
   - 执行轻量增量迁移 `auto_ontology_0101_message_trace.py`，构建助手历史轮次永久可回看；
   - 将 Goal 任务步骤映射至同一 `AgentTrace` 协议，实现 AI 助手（问数/Goal）与构建助手视觉交互 100% 统一。
3. **阶段 3 · 动态多步推理循环 + “纠正这一步”精准纠偏闭环**：
   - 解除 `discovery_answer` 机械 2 轮模板约束，强化反思自愈循环与 `chain.py` 结构化纠错；
   - 上线单步「纠正这一步」前端引用胶囊与后端 `correctionContext` 精准注入，并打通纠偏后一键沉淀同义词/认证问答。

### 7.3 验收标准（待获得用户测试授权后经真实界面核验）
1. **思考过程真实可见**：在 AI 助手与构建助手分别提问，运行中能实时看到模型真实推理文字及每步工具的中文入参、返回行数与耗时；不再只显示笼统固定模板句。
2. **历史永久可回看且回答优先**：回答结束后思考区自动收起为 1 行极简胶囊，不干扰正文阅读；刷新页面、切换会话后重新点开仍能完整复盘每一步。
3. **复杂问题自主动态探索**：测试含错误枚举值或跨多跳关系的问题，能清晰观察到 AI 自主经历“初查 0 行 → 抽样真实值反思 → 自动修正重查 → 得出结论”完整轨迹，不再硬停 2 轮。
4. **指哪改哪精准纠偏**：在 AI 助手与构建助手中各点击历史某一步的「纠正这一步」，仅输入简短修正意见即可精准改动该步筛选条件/复用对象/目标源表，且思考过程严守脱敏与权限边界。
