# 04 · 权限治理、动作编排、推演沙盘与 AI/MCP 开发指南

[返回文档中心](../README.md) · [上一篇：本体建模、数据源与迁移](03-data-and-ontology-model.md) · [下一篇：前端开发与视觉规范](05-frontend-ui-conventions.md)

## 身份认证、多角色 RLS 与治理守卫

### 1. 真人会话与所有者模型
- **登录会话（`admin/login.py`）**：`HttpOnly; SameSite=Lax` Cookie + 服务端令牌哈希（默认 8 小时）；密码采用 PBKDF2-SHA256（60 万次迭代），修改密码或停用/重置账号立即撤销旧会话；当前 `consume_login_attempt` 已放开真实登录次数限制，浏览器写请求严格校验同源 `Origin`。
- **所有者默认全权**：登录用户创建本体后即成为该空间 `owner`，凭成员身份拥有空间内全部构建、读取、计算、执行与发布能力；其他成员通过角色、行级范围和治理策略按配置收窄。
- **只读预览与交集收敛**：携带 `?ver=` 或 `?previewAs=` 时由全局 `ReadonlyGuardDep` 拒绝写操作（`403 READONLY`），页面读取保持原有业务筛选并与访问者权限取交集，绝不因带行级范围就清空查询条件。

### 2. 多角色行级过滤与 NL2SQL AST 网关
- **合并规则（`app/common/row_filter.py`）**：计算有效授权角色（排除 `defaultDeny` 且未配范围的角色）；任一有效角色不限则放行；否则所有有效角色的正向规则（`=`、`in`）摊平取 **OR**；未映射字段、非正向操作符或未建表对象一律 **fail closed**（`DENY_ALL`）。支持一跳 `<关系id>.<属性>` 编译为 `EXISTS` 与子对象继承（`InheritVia`）。
- **NL2SQL 守卫（`app/common/sql_guard.py`）**：AI 生成的 SQL 必须经过 `sqlglot` AST 检查（只允许单条只读 `SELECT`、`public.*` 表及白名单函数/类型转换，拒绝 `pg_catalog`、`dblink`、写 CTE 等）并由服务端按作用域注入绑定参数 `$1..$n` 的行过滤子查询，最后**仅在 `RENGU_QA_READONLY_DATABASE_URL` 上执行**。

---

## 动作执行、Saga 编排与事件驱动

### 1. 六类编辑操作与动作生命周期
- `ontology_edit_rule.op`（`action_0089`）支持 `modify / create / delete / link / unlink / function` 六类规则；执行前由 `action/checker.py` 和 `dynamic/lifecycle_runtime.py` 重读当前权威状态并校验提交条件与生命周期迁移（不通过返回 `422 SUBMISSION_CRITERIA_FAILED`）。
- **策略模式**：`auto`（配额内自动执行，超限/需审批转人工）、`confirm`（只生成待确认 `ActionRun`）、`suggest`（仅建议，不导出机器工具）。
- **外部 HTTP 写回与 `结果未知` 对账（`integration/`）**：
  - 每次动作执行必须带 `Idempotency-Key` 与目录 `expectedTypeVersion`；
  - 外部系统超时或缺失明确 `renguLifecycleReceipt` 时落入 `结果未知` 并创建 `reconcile_task`（每 15 分钟由 `action.reconcile` 轮询，最多 3 次后转人工）；**主动作遇到 `结果未知` 绝对禁止盲目重试，仅阻止同目标重复派发并引导人工对账**。

### 2. 事件入站、Outbox 与可视化 Saga 流程（`automation/`）
- **事件入站（`POST /internal/v1/events`）**：按 `eventId` 全局去重，按 `dedupKey` + 窗口聚合，空订阅直接进入无需投递终态；业务表变更同时写 `outbox_event` 驱动站内通知与目标唤醒。
- **可视化 Saga 流程**：在「构建 → 规则与自动化 → 自动化编排」编辑画布，支持 `action`、`function`、`branch`、`parallel`、`foreach`（支持数组或 `ObjectCollection`）、`repeat` 和阻塞式 `approval` 节点（支持首审人 `assigneeId`、超时秒数 `timeoutSeconds` 及超时自动升级转派 `escalateTo`）。
- **逆序补偿（Saga Compensation）**：配置“失败后补偿”时，明确的业务失败会从最后完成步骤向前逆序执行声明的补偿动作（`compensation`）；某步补偿失败会记录错误并继续推进更早补偿；遇到 `结果未知` 保留原运行和对账入口。

---

## 业务条件、推演、联邦查询与 Scenario 沙盘

| 能力模块 | 核心入口与职责 | 关键约束与配额 |
| --- | --- | --- |
| **统一业务条件 & 事实维护**（`semantics/`） | 三值逻辑比较内核（真/假/未知/冲突）；支持属性、组合、固定引用、指标阈值与关系计数；`semantics_0081` 支持按主键游标持续后台维护与选择器依赖精准失效 | 关系核验首版上限 2000 行；过期、撤权或来源不全统一返回未知 |
| **复杂方案推演**（`semantics_0082`） | `simulation` 合同（耗时/窗口/外部情景）、`$plan` 步骤输出引用、本地纯函数预演与 Unified Planning 验证（`GET /goals/{id}/plan-validation`） | ≤64 对象×64 字段、≤20000 组合、≤32 情景、UP 进程 **15 秒**强杀 |
| **DuckDB 跨源联邦引擎**（`ontology_algebra/`） | 同源 PG 自动原生 `UNION ALL` 下推与 `NULLS LAST` 深分页；异构跨源（PG + 达梦 + MySQL + ES）启用请求级 **DuckDB** 执行 Traverse/SetOp/聚合 | 每批 ≤1024 行；**192 MB** 内存 / **2 GB** 临时磁盘；超 38 位十进制报精度错误 |
| **Scenario 虚拟沙盘**（`qa_0096`） | `/api/qa/v1/scenarios*` 支持私有 ≤40 步多方案编辑、`:from-goal/:from-turn` 导入、`:recalculate`（区分 `state_verified` 与 `contract_predicted`）、A/B 双案对比与 `:submit/:continue` 批次推进 | 按方案版本 + 幂等键绑定唯一批次；未知步仅阻塞依赖后续 |
| **实例图谱**（`instance_graph.py`） | 按需展开 1–3 跳（`:expand`）、最长 6 跳最短路径（`:path` 返回 `shortestProven`）、15 秒告警轮询与节点就地推演/执行 | 单图上限 300 节点 / 1200 边 / 180 次读取 |
| **`ont` SDK & AI 语义函数**（`functions/`） | 本地 Python 注入行权限收窄的 `ont.get_object / query_objects / count_objects / get_links / edit.batch`；`runtimeMode="llm"` 支持 JSON Schema 自动修复重试与最多 8 项上下文绑定 | 本地 SDK 上限 24 次查询 / 200 行 / 32 条批编辑 / 深度 4 |

---

## 智能助手、构建助手、Workshop 与 MCP/机器接入

### 1. 智能助手与构建助手双助手协同
- **智能助手（`qa`）**：统一入口 `POST /api/qa/v1/workbench/dispatch`（回答优先，区分 `plan` 审批模式与 `auto` 自动模式）；持久会话通过 `expectedHead` 乐观锁与 `?settled=true` 恢复；目标运行采用 `worldVersion=2`、`60 秒滑动操作窗口`（`qa_0097` 默认 512 读 / 64 模型 / 256 工具）及四层验收状态（`report_ready / goal_verified / not_met / unverifiable`）。
- **构建助手（`auto_ontology`）**：支持持久多阶段对话（`0084`）、后台逐项构建作业（`0083`，租约 120s / 步超时 90s）、需求覆盖映射（`0086`）以及共用消息队列（`qa_0088` `/assistant-queue`）。
- **跨助手交接**：共享 `ontology_readiness.inspect` 诊断缺口，通过 `:from-answer` / `:from-goal`（`0087`）带入原问题、时间与过滤需求一键交给构建助手补齐。

### 2. Workshop 操作页与评测 v2 门槛
- **Workshop 操作页（`qa_0094`）**：可从问答或目标直接 `POST /api/qa/v1/pages:from-workbench` 生成全尺寸画布（`object_table` / `linked_detail` / `action_bar` / `report_cards`），单批支持最多 200 目标独立执行并保留逐行回执，支持传统报表向上编排。
- **问数评测 v2（`qa/eval/`）**：结构化期望（`schemaVersion: 2`）与三态评分（通过 / 失败 / 不可判定），支持最多 10 轮场景续问和 `expectedSql` AST 核对；启用 `qa_eval_gate` 后阻断不达标的 `:formal` 发布与分支合并。

### 3. 机器 API 与 MCP 无状态服务端点
外部集成完整协议请直接查阅 [AI-INTEGRATION.md](../AI-INTEGRATION.md)，核心规则摘要如下：
- **能力先发现**：`GET /api/ontology/v1/meta/capabilities`（需 `meta:read`）获取精确编码、参数及版本。
- **API Key**：前缀 `rg_live_` / `rg_test_`，权限等于 `scopes ∩ 绑定主体角色权限`，支持类型白名单与 CIDR/限流控制。
- **MCP 端点**：`POST /api/qa/v1/mcp`（Stateless Streamable HTTP，JSON-RPC 2.0，协议 `2025-06-18`），内置工具涵盖 `qa_ask`、`object_query`、`metric_query`、`interface_search`、`capabilities_get`、`condition_evaluate`、`condition_facts`，以及动态导出的 `action_*` / `event_*` / `fn_*` / `get_action_run` 和仅限管理会话使用的 `builder_*` 工具。
