# 本体平台 AI 集成指南

> 面向 AI 代理、自动化脚本和外部软件开发者。目标：把一个已有软件的数据、事件和可执行动作接入本体平台，并让 AI 通过机器 API 或 MCP 稳定使用。
>
> 适用范围：本仓库的 FastAPI 后端（默认 `http://127.0.0.1:8000`）。所有路径都以 `/api/<module>/v1` 开头，MCP 和内部事件入口除外。

---

## 0. 给 AI 的硬规则（先读这一段）

1. **不要直接连接业务数据库或平台数据库来读数据。** 运行时只走本指南中的 HTTP API 或 MCP。平台只查询已经登记、发布、绑定并授权的对象。
2. **每个业务请求都必须带 `X-Ontology-Id`。** 使用实际选定的工作空间编号，缺失上下文时返回 `ONTOLOGY_CONTEXT_REQUIRED`。
3. **机器调用使用 Bearer API Key。** 人类浏览器使用登录 Cookie；API Key 形如 `rg_live_...` / `rg_test_...`，一个密钥只应授予完成本集成所需的最小 scope。
4. **动作执行必须带 `Idempotency-Key`。** 同一个键重复提交只应产生一个执行记录。不要把“已提交”当成“已成功”，必须查询 `runId`。
5. **MCP 的动作工具只按动作策略执行。** `auto` 可能直接执行，`confirm` 只生成待人工确认的记录，`suggest` 不导出。问数（`qa_ask`）永远只给建议，不执行。
6. **事件写入必须使用 `eventId` 幂等。** 同一 `eventId` 加同一信封只会入站一次；信封内容不同会返回 `409 EVENT_ID_CONFLICT`。
7. **不要猜对象、指标、动作、事件或参数的编码。** 先调用能力目录 `GET /api/ontology/v1/meta/capabilities`，使用其中返回的 `id` / `api` / `params` / `payload`。
8. **定义变更后重新发现能力。** 保存定义会立即生效，但正式发布（formal release）和事件投递有版本保护；变更后重新调用能力目录和 `releases/current`。
9. **不要用轮询扫描全表当实时同步。** 关系型外部源使用受控镜像/CDC；Elasticsearch 使用受控原生查询，不把全量文档复制到 PostgreSQL。详见 [ES 接入说明](26-11-06-elasticsearch-data-source.md)。
10. **结果未知时停止并人工对账。** 外部系统超时或 `结果未知` 不得盲目重试；用动作详情/对账接口确认。

---

## 1. 系统模型

### 托管本体存储、本体函数 SDK、规模化查询下推与外部 Python 生态（P0–P2）

2026-11-18新增平台迁移 `action_0089_edit_ops`、`data_0090_managed_table_ddl`、`data_0091_mirror_perf_indexes` 及配套运行时：

- **工作空间托管物理表与原生动作 CRUD（P0）**：正向建模对象在尚无外部源表时，可通过 `POST /api/data/v1/governed-bindings/{code}:provision`（或构建计划 `read_binding` 的 `managed: true`、MCP 构建工具 `builder_provision_managed_table`）自动初始化工作空间隔离表 `public.ont_m_<oid>_*`（启用 `FORCE ROW LEVEL SECURITY` 与受控读写绑定）。本体编辑规则支持 `新建 / 修改 / 删除 / 关联 / 解绑 / 函数` 六类原子与批处理操作；对象搜索与机器查询新增嵌套布尔条件树。
- **Python 本体函数 `ont` 上下文与 AI 语义函数（P1）**：本地 Python 函数（`runtimeMode="local"`）沙箱支持受控标准库（`math`、`statistics`、`datetime`、`decimal` 等）、循环/推导式/辅助函数，并注入当前工作空间与调用者行级权限收窄的 `ont` SDK（`ont.get_object`、`ont.query_objects`、`ont.count_objects`、`ont.get_links` 及 `ont.edit.batch(...)` 函数驱动动作）。新增 `runtimeMode="llm"` AI 语义函数，支持结构化 JSON Schema 输入输出强校验、自动修复重试及本体对象/关系上下文绑定。
- **万级–十万级规模性能下推（P2）**：共享接口跨对象搜索（`POST /api/qa/v1/interfaces/{id}/search`）在同快照 PostgreSQL 来源下自动启用原生 `UNION ALL` 下推排序、`NULLS LAST` 深分页与 `GROUP BY` 精确聚合，异构跨源使用 DuckDB；外部镜像新增复合查找与 `jsonb_path_ops` GIN 索引并在连续同步批次间复用远端表结构反射；ES 原生读取在同一 PIT 快照内复用标量字段数组安全核验。
- **Python OSDK、动态 OpenAPI 3.1 与 MCP 扩展（P2）**：新增 `GET /api/ontology/v1/delivery/sdk/python`（零依赖强类型 `rengu_ontology_sdk.py`，内置 `Idempotency-Key`、`expectedTypeVersion` 及 `结果未知` 熔断保护）与 `GET /api/ontology/v1/delivery/openapi.json`（按当前本体可见能力生成 OpenAPI `3.1.0` 合同），均支持 `meta:read` 密钥获取；MCP 新增运行时 `capabilities_get`、`interface_search` 及仅对具备模块管理权限会话开放的构建工具（`builder_datasources_list`、`builder_provision_managed_table`、`builder_function_save`）。

### 通用本体运行边界

通用目标按当前本体的对象、关系、指标、函数、动作、规则、事件及流程定义运行。执行配置接受任意领域标识，新配置使用通用合同。领域名称作为元数据保存，能力选择依据实际资源定义。工作台使用当前工作空间或明确选择的工作空间，首页进入智能助手。

动作修改字段由受控来源绑定及已发布属性映射决定。数据质量检查保存明确字段，类型名称与编号均不提供默认业务字段。外部系统适配器使用 `{ontologyId}/{systemCode}` 配置，事件路由使用 `{ontologyId}/{eventType}/{subscriber}` 配置，静态内部事件令牌使用按本体配置的 `RENGU_INTERNAL_EVENT_TOKENS`。机器入口优先使用 Bearer API Key。

历史任务保留原合同、操作编号及回执。新任务及模型发现合同使用通用能力，旧应用工具仅用于明确保存的兼容任务。改动范围、配置兼容事项和待授权验证见[通用本体边界改造记录](26-11-17-generic-ontology-boundary.md)。

旧执行历史的无工作空间键编码通过 `RENGU_LEGACY_UNSCOPED_ONTOLOGY_IDS` 显式配置。新安装默认使用带工作空间的编码，已有环境保持历史编码与原回执对应，调整该配置前核对原事件及动作编号。

### 本体所有者

2026-11-17按单账号使用场景调整所有者权限。已登录账号创建本体后成为所有者，自动拥有该本体内的构建、读取、计算、执行和发布能力。角色范围及治理用途对成员按配置生效，所有者通过实际本体成员身份直接使用。

当前本体接口返回本体有效功能权限及平台权限，前端使用对应能力入口。用户密钥遵循声明的作用域及白名单，服务账号使用服务角色。平台共享管理使用平台身份。源码、验证状态及正常使用核对步骤见[所有者默认权限记录](26-11-17-owner-default-access.md)。

### 大本体规模适配

2026-11-16新增 `qa_0085_ontology_scale` 迁移及规模热点改造源码。对象候选批量读取，当前事务内复用有序权限推导，来源指纹使用目录版本和绑定摘要，事实依赖增加类型敏感选择索引及 SQL 集合失效。目标消费者按连接池预算有界并发，并保留本体扫描位置和独立维护循环。默认目标步骤并发配置为4。

首次绑定装载改为批量读取 RLS、策略、唯一索引和只读授权。容量验收尚未执行，当前没有实测容量保证。版本影响、配置、剩余开销及正常业务验收矩阵见[大本体规模适配记录](26-11-16-large-ontology-adaptation.md)。

### 复杂方案推演

2026-11-16 新增版本化动作 `simulation` 合同及平台迁移 `semantics_0082_simulation`。方案验证扩展固定版本本地纯函数、临时对象存在性、关系变化、完整有限集合、时间包络和外部结果情景。方案内结果依赖使用 `$plan`，实际执行解析为原已完成步骤的真实证据。条件化结果使用 `conditional` 并保留情景及假设。

动作类型页提供“推演合同”，目标详情提供情景与时间安排。15秒后终止推演进程。远程函数只接受已提供且符合输出合同的证据。流程耗时只汇总已发布合同，未声明的内部等待保持无法核验。支持范围、预算及真实使用验收步骤见[复杂方案推演记录](26-11-16-complex-plan-simulation.md)。

### Scenario 虚拟沙盘与联邦读取

沙盘通过 `qa_0096_virtual_scenarios` 保存私有方案、有序步骤、最近推演及真实执行回执。需要在 API 和统一消费者更新前应用迁移，并按 `backend/uv.lock` 部署 DuckDB。原单步 `POST /api/qa/v1/object-sets/what-if` 保留，动作表单增补创建模式、外部情景选项和已发布枚举。

以下接口位于 `/api/qa/v1`，使用当前登录用户与 `X-Ontology-Id`。

| 接口 | 主要合同 |
| --- | --- |
| `POST /object-sets/what-if` | 单步只读预演。传 `actionId,objectId?,params,actionVersion?,outcome?`。保留 `passed,preconditionChecks,entityDiffs,declaredExternalEffects,downstreamImpacts`；新增 `scenario` 提供对象、关系、指标和含未知值的规则/条件结果。指定情景须采用表单 `simulationOutcomes` 中的名称。 |
| `POST /scenarios:preview` | 临时草稿预演。传 `steps`，可附 `rightId` 与另一个已保存方案在同一基线上比较。可附 `source:{turnId,evidenceIndex?}` 或 `source:{taskId}`。返回解析后的 `steps` 以及 `leftResult,rightResult,rightName,importIssues`。计算后释放沙盘，无需保存或提交。 |
| `GET /scenarios`、`POST /scenarios`、`GET /scenarios/{id}` | 分页列表、创建 `{name,steps}`、详情含 `version,result,lastBatch` |
| `PATCH /scenarios/{id}`、`POST /scenarios/{id}:clone` | `{expectedVersion,name?,steps?}` 保存，或 `{name,expectedVersion?}` 克隆 |
| `POST /scenarios:from-goal`、`POST /scenarios:from-turn` | 按原任务或轮次读取对象动作。传 `{taskId}` 或 `{turnId}`；导入问答里的单步推演用 `{turnId,evidenceIndex}` 指定原假设，保留动作版本、参数和外部情景。可传 `{scenarioId,expectedVersion}` 追加。缺少已解析参数的原步骤独立列在 `importIssues` |
| `POST /scenarios/{id}:recalculate` | `{expectedVersion}` 重算并保存对象、关系、告警、条件和指标变化 |
| `POST /scenarios:compare` | `{leftId,rightId?}` 对比当前基线、方案 A 及可选 B。返回 `leftResult,rightResult,leftVersion,rightVersion,baselineChanged` 和各方案单独的基线变化标志。双方案结果各带 `comparisonEvidence`，提供变更行在对侧重新读取的对象字段值及关系状态 |
| `POST /scenarios/{id}:submit` | `{expectedVersion,baselineFingerprint?}` 加 `Idempotency-Key` UUID。可直接提交对比中选定的一案。服务端重新核对该案版本和基线。一个方案版本绑定一个批次，原键可查询原回执 |
| `GET /scenarios/{id}/batches/{batchId}`、`POST /scenarios/{id}/batches/{batchId}:continue` | 读取或重新核对原运行。每步保留状态和可见的 `runId`，未结清的运行继续阻止依赖步骤 |

单方案可保存最多 40 步。步骤保存 `id,actionId,objectId,actionVersion?,params,enabled,outcome?,dependsOn?`。默认依赖上一个启用步骤，`dependsOn:[]` 表示独立步骤。引用前序生成对象的批次步骤仍须等待该对象创建。`outcome` 是已发布的外部情景名称。提交只包含有成功预期且已通过沙盘校验的步骤，其余步骤保留各自的结果。发布版本变化或相关基线变化时先重算。实际动作继续经过已发布的动作策略和审批，外部结果未知时在动作中心按原运行编号对账。无依赖步骤可继续推进。

本地托管数据与关系型镜像通过同一 PostgreSQL 重复读事务比较。A/B 按两案影响范围的并集核验指标、业务条件和监控规则。规则与条件可计入关联端点及同身份下已有证据指向的依赖对象，超过该次可复验范围时返回覆盖提示。顺序 ChangeSet 区分业务实算 `state_verified` 与合同预测 `contract_predicted`，合计只显示净对象和关系变化。外部源各自使用受控读取，跨独立物理源的时间点按各源观测。需要真实事件载荷的规则保留未知状态。缺少可写入虚拟覆盖层的源按步骤显示原因，已取得的其他结果保留。

异构共享接口以及对象集的跨源 Traverse、SetOp 和聚合使用请求级 DuckDB。PostgreSQL 和镜像使用游标，达梦分批读取，Elasticsearch 在同一 PIT 中用 `search_after` 连续读取。每批最多 1024 行，各来源按当前访问身份执行行过滤和属性授权，同源可继续原生下推。共享接口先用主键和排序属性计算分页，再读取当前页的属性并脱敏。联邦关系连接不向源端发送跨源键名单，深分页采用外部排序。临时上下文使用 192 MB 内存配额和 2 GB 磁盘配额，在请求结束时释放。超出 38 位十进制范围的求和返回精度错误，来源不完整时保留不完整标记。

前端入口为「智能助手 → 更多 → 沙盘」、目标方案或回答卡的「加入沙盘」，也可从「本体概览 → 对象集推演 → 反事实推演」带入已填参数。容量验收从本体概览运行经过至少两个不同来源的 Traverse、SetOp、分组聚合和深分页，并从「对象接口 → 数据」运行共享接口的排序和聚合。分别记录 1 万及 10 万行样本的响应耗时、总数与聚合基准、`NULLS LAST` 页边界和各身份下的可见范围。

2026-11-21 本机真实前端验收。在采购合成空间保存并刷新打开 12 步方案，11 步返回状态核验，最后一步返回外部合同预测。克隆后同屏显示订单行跟进状态「跟进中 / 待核实 / 跟进中」。两步先改后恢复时属性净变化为零，交换顺序后净变化为「待核实」。从对比页选定 B，仅启用两条同值本地更新，通过动作中心先后确认 `ACT-20261121-0004` 和 `ACT-20261121-0005`，刷新后两步仍为成功。验收进程关闭了嵌入式消费者，通过沙盘「继续执行」推进同一批次。办公设备空间另核对两项已发布指标，真实基线与两案均返回实算数值和差值 0。本轮没有执行外部 HTTP 写回，监控规则及业务条件的变更正样本尚未通过前端核验。

2026-11-25 在供应链空间通过真实前端验收。概览和实例图谱对同一承运批次均得到延误 36 → 4 小时、平均延误差值 −32 小时、业务条件由满足转为未满足。事件触发规则显示未知及缺失的事件载荷。未保存的草稿先设为 4 再设为 9 小时得到 9，交换步骤得到 4。退出后重新推演，基线仍为 36 小时。另核对了假设新建供应商后真实对象集命中 0 条，以及已有编号的拒绝原因。问答中的特定假设在独立验收实例经正常消息处理器返回，打开推演依据并带入草稿重算得到了同一指标差值。本轮为只读预演验收。

### 多源对象与在途写回

从「对象类型 → 数据源与同步」进入「配置读取授权」。已就绪的镜像也可在此直接打开「配置补充来源」，使用平台已经保存的镜像，无需现场连接源库。主身份保留原业务主键，最多接入八个已经授权的补充来源。可选择平台托管对象、本地受控对象、已就绪的关系库同步镜像，或兼容原有的本地归一表配置。每个来源独立配置关联键、基数、列映射与冲突策略。一对多来源先聚合再左关联，同一个主对象保持一行。受控对象各自应用行权限、字段治理与关联键筛选授权，无法读取的补充列保留空值或按已配置的主表回退策略取值。受控镜像通过原有同步链路提供来源数据。补充字段继续由其所属来源的写入合同管理。

绑定详情 `GET /api/data/v1/governed-bindings/{objectCode}` 与 `GET /api/data/v1/external-read-bindings/{objectCode}/composition` 新增 `supplementarySources: [{objectType,table,name,kind}]`。根据来源选择 `kind=managed|local|mirror`，读取 `/governed-bindings/{objectCode}/supplementary-columns?table=…&objectType=…` 后沿用原 `version:2` 字段映射和并发版本保存。原 `mirrorSources` 仍用于已有调用。

对象搜索、对象集、对象集合、操作页和机器对象查询接受可选 `includePendingOverlay: true`。对象搜索、集合和机器查询的记录通过 `pendingFields` 给出实际叠加的属性 API 名。对象集与操作页的 `rowPendingFields` 与结果行按序对应。筛选、排序、聚合和分页按选定视图计算，访问者的行权限依据权威记录。默认查询、历史快照、动作校验和业务事实读取继续使用权威值。

外部执行器在迁移 `integration_0098_pending_overlay` 后持久保存领取时通过校验的字段差异，支持结构化本体修改、HTTP 生命周期合同和已授权的源数据库写列。领取后两分钟内，目标字段的权威值仍等于提交前的值时，可在已选择的列表视图显示在途值。源端变化后立即按权威值展示。外部返回失败、进入结果未知或本地写回失败后，相关在途值停止展示。外部成功回执和对象值更新分别核验。

普通列表入口为「对象类型 → 对象数据」，在途开关也可在 Workshop 和对象集推演中使用。列表只在页面可见且开启时每 10 秒重拉数据。查询时可在同一合成工作空间组合数据库主身份、已就绪的关系库镜像属性和平台托管标签。分别核对成功后同步追平、失败与结果未知，另用受限身份核对各来源范围，历史版本用于核对原权威记录。

2026-11-21 本机应用 `integration_0098_pending_overlay` 并通过 Codex 真实前端验收。合成空间 8 的 MySQL 镜像保留原两路聚合，加入平台托管标签后总行数仍为 3。托管动作 `ACT-20261121-0001` 成功创建键为 2 的合成标签，该设备行显示 `2 / 50 / 托管验收标签`，其余两行标签为空。筛选标签只返回设备 2，升序排序时该设备位于空值前。保存并刷新后仍能读到组合。

合成空间 10 使用隔离的回环 HTTPS 接收端。等待期间，同一设备开启开关显示 `standby` 和「在途」，关闭显示 `ready`。明确拒绝 `ACT-20261121-0001` 和缺回执导致结果未知 `ACT-20261121-0002` 均撤下覆盖，接收端分别只收到一次写回。历史回放隐藏在途开关。原外部系统已停用、超时恢复 1 秒，工作空间恢复暂停，测试接收端已停止。平台本机演示地址锁定，原测试系统记录保留本次 HTTPS 地址。结果未知的合成回执保留在动作中心。此批验收未涵盖写回成功后的 CDC 追平、达梦源及独立受限账号。

七项前端回归中修正了历史对象页的元数据加载。合成空间 33 的 `v2026.11.47` 读取到 12 个历史属性和 `history:39` 的 5 条订单行，页面隐藏在途开关。切回当前版本仍读取到 5 条，并恢复显示该开关。

### 可视化 Saga 流程

在「规则与自动化 → 自动化编排」编辑流程画布，连接后续步骤、分支的两条路径和结束节点。画布同时展示审批 SLA、外部动作和声明的逆序补偿。规则的「触发方式 → 查看已绑定流程」打开该规则发布的关联流程。事件按原订阅合同进入规则，规则命中后将已声明的对象和载荷字段映射到固定流程版本。定时规则与人工发起共用该流程定义和运行快照。

流程中选择已发布且版本固定的本体函数或 AI 语义函数，用已声明的输入和结构化输出计算局部判断，例如风险等级。分支节点对结果按明确条件求值，动作节点始终使用画布已选择的动作、参数映射、发布版本和原执行策略。人工审批是单独的阻塞节点，等待期间保留原游标。可设置首位审批人和超时秒数。配置升级接手人时，第一次超时后转派并重新计时。最终超时或人工拒绝执行流程声明的失败策略。

在「使用 → 运行 → 流程运行」处理「我的待审批」或检查全部可访问运行。告警详情的「关联流程」可进入原运行。审批记录保留审批人、转派时间与决策，流程继续使用原业务执行身份。动作步骤保留原运行编号。选择失败后补偿时，明确的业务失败会从最后一个已完成步骤向前执行其声明的补偿动作。明确失败的补偿保留原错误和回执，仍会推进更早的补偿。没有外部结论的步骤保留原回执和对账入口，由对账推进已有记录。

原 `/api/ontology/v1/automations` 保存合同增补 `kind: "approval", approval: {assigneeId, timeoutSeconds, escalateTo?}`。运行列表 `GET /api/ontology/v1/automation-runs?state=waiting_approval&assignedToMe=true` 返回当前审批人的待办。运行详情的步骤返回 `approval` 状态。`POST /api/ontology/v1/automation-runs/{id}:decide-approval` 使用 `{stepId,decision:"approve"|"reject",comment?}`，后端持锁复核游标、期限及实际审批身份后推进。同一运行的步骤绑定与回执随原快照保留。

2026-11-21 在本机采购合成空间 33 通过 Codex 内置浏览器验收。未命中运行 `FLOW-bb3a5854f63d46ec8d3b` 成功结束，后续四步全部跳过。命中运行 `FLOW-1b35d3620e2e47f587e5` 等待临时只读首审员 40 秒后转派给管理员。转派前管理员没有可用的批准按钮。转派后从「我的待审批」批准，两次正向更新分别得到 `ACT-20261121-0006` 和 `ACT-20261121-0007`。末端审批拒绝后，补偿依次生成 `ACT-20261121-0008` 和 `ACT-20261121-0009`，每步沿用原动作确认策略。独立订单页读回「跟进中 → 待核实 → 已催办 → 待核实 → 跟进中」，终态为「已补偿」。

AI 函数的手动运行 `FLOW-b4e715e653474a5583a7` 返回 `needs_review`（`FI-2cf150bc990e480481d980541be0ac03`），网关命中。真实事件副作用由 `ACT-20261121-0010` 发出。修复「规则 + 对象」去重身份解析后，在原发布 `v2026.11.41` 核对并重试同一订阅，事件投递第二次成功，未重新发起动作。告警的关联流程打开 `FLOW-6923855b8c104feeae25`，该次 AI 调用 `FI-5bc24c7bfc3240ba92cce4f34c5946dc` 再次命中分支，审批后成功结束。补偿验收流程和事件规则的自动触发已关闭，临时账号已停用。当前验收未覆盖独立首审员登录后的详情刷新、外部 Action 结果未知或补偿动作本身失败。

### 跨跳指标与贡献对象处置

在「指标口径」为每个关系度量选择贡献对象和字段。编译器沿已发布 `LinkType` 路径分别按贡献键去重，再做汇总。同一个对象沿多条关系路径到达时，按同一贡献身份计算。分子和分母各自应用度量筛选，可在同一个关系指标中用 `m1 / m2` 计算，也可用两个固定版本的 `METRIC` 引用组成比率。跨组归属沿用已有的每组独立和禁止跨组策略。分母为零时结果为空。

`MOM(expr)` 和 `YOY(expr)` 分别比较前一日历月和上一年对应粒度。按月比较同月份，按周同比使用上一 ISO 年同周，按日遇到月末或闰日时对齐到对应月最后一日。对照期缺失或为零时结果为空。问答保留原指标版本、日期、筛选和未格式化的分组键。声明式关系度量通过可选的 `relationPlan.measures[].filter` 保存独立筛选。

从问答结果、指标查询结果或 Workshop 卡片点击数字，分页查看对应贡献对象。比率分别显示分子和分母，时序比较显示原期和对照期。历史版本和固定执行输入支持只读下钻。Workshops 可在「报表卡片 → 添加指标卡」选择已发布版本与查询方式，或固定带指标证据的问答结果。刷新、共享与模板继续使用卡片固定的口径和查看权限。

`POST /api/qa/v1/metrics/{id}/drilldown` 接收原始 `query`、结果行键 `row:{date,objectCode?,dimensions?}`、可选 `component`、`executionId` 和分页。返回 `components` 及当前组件的贡献对象明细。动作目录位于 `GET /metrics/{id}/drilldown/actions?objectType=…`。执行位于 `POST /metrics/{id}/drilldown/actions/{actionId}:execute`，使用原 Workshop 批次参数加 `drill`，并发送一致的 `Idempotency-Key`。后端以同一受控读快照重新核对所选对象属于原分组，逐行按动作策略校验和执行。使用 `GET /metrics/{id}/drilldown/action-batches/{requestId}` 读取原批次及动作回执。结果未知时以原运行编号对账。Workshop 添加发布指标使用 `POST /pages/{pid}/metric-cards`，请求为 `{metricId,metricVersion,period}`。

2026-11-21 在本机采购合成空间 33 通过 Codex 内置浏览器验收。原对象页确认 `PO-202611-001` 关联 4 笔收货。两跳关系指标「指标下钻验收 · 待核实占比」v1 返回 `0.20`，分母为 5 个唯一订单行，分子仅为 `PO-202611-005`。Workshop 的 P002 固定此卡，从分子勾选该行执行 `ACT-20261121-0011` 后读回 `0.00`。从分母恢复原状态并取得 `ACT-20261121-0012` 成功回执，数字与订单状态分别恢复为 `0.20` 和「待核实」。

月环比验收以实际承诺到货日期计数，十一月 4 条，十二月 1 条。十二月结果为 `-75.00%`，下钻返回本期 1 条、对照期 4 条。同比对照年没有样本，返回空值。固定执行输入下钻读回原分子且保持只读。智能助手查询同一 v1 指标返回可点击的 `0.20`，下钻得到同一分子。

验收修复了带 `ROUND` 的计数比率被误判为非数值、固定快照遇到未捕获的物理列映射返回 500，以及真实智能助手标量指标结果只显示文字的问题。当前验收未覆盖有基期数据的同比和独立受限账号。

### 实例图谱

从「本体概览 → 实例图谱」或「智能助手 → 更多选项 → 实例图谱」搜索并批量选择实例。真实对象抽屉和告警关联对象也可直接带入当前实例。对象与边分别使用真实实例主键和已发布关系定义。通过 `POST /api/qa/v1/instance-graph:expand` 提交 `{seeds:[{objectType,objectId}],hops,relationIds?}`，可按需展开 1–3 跳。

`POST /api/qa/v1/instance-graph:path` 使用 `{source,target,hops?,relationIds?}` 搜索指定跳数内的路径，上限 6 跳。`shortestProven` 表示已读取足够的可见关系来确认最短性。查询容量或来源覆盖限制会反映在 `complete`、`issues` 中。`POST /api/qa/v1/instance-graph:alerts` 按节点批量查询待处理和处理中的告警，画布可见时每 15 秒更新。历史视图沿用可回放的发布时点，并标明实时告警不可用。

节点菜单从 `/api/qa/v1/instance-graph/actions` 和 `/actions/{action_id}/form` 读取当前发布动作及参数合同。`POST /api/qa/v1/instance-graph/actions/{action_id}:simulate` 返回对象、关系和业务影响。`:execute` 需要当前登录用户确认及 `Idempotency-Key`，沿用已发布动作策略、审批和原 `runId` 的回执与对账。权限预览按查看人读取，动作执行禁用。

2026-11-20 在 Codex 内置浏览器验收。采购验收空间的两条订单行展开 8 个实例，`GR-202611-01` 至 `GR-202611-02` 返回已证实的 2 跳最短链路。节点推演显示状态前后值，标亮 1 个实例，相同步骤可保存到「实例图谱前端验收」并重算。订单行 `PO-202611-002` 同值更新仍为「跟进中」，`ACT-20261120-0007` 从待确认进入成功。设备验收空间验证了未关闭告警的叠加和原告警跳转。该空间的本机 ES 观测源未能建立读取快照，图谱保留可读节点与告警，并显示原因。

### 持续维护本体事实

2026-11-16 新增持续维护源码及平台迁移 `semantics_0081_facts`。通过业务条件页的“持续维护”配置当前身份、本体和数据用途下的已发布条件维护，使用原消费者分批覆盖对象并按依赖重算。事实及依赖持久化，读取时重新检查有效期、定义和权限。普通问答及目标新增 `read_condition_facts`，MCP 新增 `condition_facts`；业务验收继续独立读取。

补充来源组合变更会撤回仍在有效期内的旧判断，单字段等值指标改为选择器依赖。来源事件完整性、其余聚合口径及真实验收步骤见[持续事实维护记录](26-11-16-persistent-condition-facts.md)。

### 构建助手统一对话

2026-11-17补充对象邻域探索、普通问答关系遍历、目标两端依赖和构建需求覆盖。构建计划保存具体问题与对应步骤，保存后从原服务读回定义，结构错误在原轮次内修正。构建合同及交接需要平台迁移 `auto_ontology_0086_coverage`、`auto_ontology_0087_handoff`，本机已通过项目迁移入口完成两项升级，功能测试及页面验收待授权。设计依据、实际覆盖及后续真实用户验收见[智能助手与构建助手改进记录](26-11-17-ontology-assistants.md)。

后续补充两助手共享的对象工程检查，覆盖主键、发布、字段和读取来源。普通问答及目标使用 `inspect_readiness`，构建对话使用 `inspect`，构建读回结果包含 `engineering`。配置就绪和真实数据验证分别记录。普通问答增加重复调用收敛及可分页恢复的证据索引，历史构建阶段编号可直接用于重新读取当前定义。

`POST /assistant/conversations:from-answer` 接受 `{sessionId,turnId}`，`POST /assistant/conversations:from-goal` 接受 `{taskId}`，从本人原记录交接工程补齐事项。服务端保存原问题与稳定消息标识，客户端重复发起会取得同一对话。`POST /assistant/plans/{code}:verify` 接受 `{lockVersion,readData}`，重新核对本阶段定义，明确指定 `readData=true` 时额外读取对象记录。上述入口沿用当前本体及真实用户身份。

2026-11-15新增当前本体范围的统一构建对话，使用、构建和管理页面共享同一入口。`POST /api/ontology/v1/assistant:chat` 按需搜索与读取定义，支持解释、构建及原计划修订。阶段最多20项，覆盖条件、流程和来源映射适配。源码范围见[构建助手改造记录](26-11-15-build-assistant-conversation.md)。

2026-11-16整体保存接入持久后台作业。`POST /assistant/plans/{id}:submit` 使用 `{lockVersion}` 和稳定 `Idempotency-Key` 提交，API 消费者逐项通过原定义服务保存。关闭浏览器后可继续推进，进程中断后保留原检查点。连接池等待不把作业标成失败。原 `:apply` 合同保留。进度、取消、同作业恢复及分页历史见[后台构建作业](26-11-16-background-build-jobs.md)。需要平台迁移 `auto_ontology_0083_build_jobs`。

2026-11-16补充构建会话长期保存源码及迁移 `auto_ontology_0084_conversations`。页面使用 `/assistant/conversations` 和 `/assistant/conversations/{id}/messages`，服务端保存全文、顺序及跨阶段计划关联。用户问题在模型开始前提交，生成中断后用原 `requestId` 继续。支持分页历史、重命名、删除和按需查找早期原文。旧标签页仍存在的缓存可导入。原 `/assistant:chat` 保持兼容。实现、待授权验收及无法重建的旧缓存范围见[长期保存记录](26-11-16-build-conversation-persistence.md)。

### 智能助手与执行模式

2026-11-17新增普通问答与构建对话共用的后台消息队列。`/api/qa/v1/assistant-queue` 接收 `{channel,conversationId?,message,requestId,mode}`，返回持久队列记录。消息按会话顺序处理，运行中的目标、审批或外部等待通过原任务继续。过程记录提供实际步骤及公开方案摘要，完整记录可分页查询。平台迁移 `qa_0088_assistant_queue` 已应用，功能及页面验收待用户授权。

2026-11-15后续重构统一导航、表单和工作区排版，保留指定品牌蓝及海军蓝色板。问答正文13px，时间及详情作为12px辅助信息；办公、条件和账号管理采用分区工作流。实际服务链路、色值锁定、页面范围及回归见[平台界面重构验收](26-11-15-platform-interface-rebuild.md)。

聊天以回答为主，业务操作使用“审批模式”和“自动模式”。内部模式值继续为 `plan/auto`。查询和纯计算可直接处理，审批模式的业务写入先展示具体操作，自动模式按目标授权及已发布策略执行。原运行详情、事实和验收证据通过独立详情入口查询。

工作台走一次问答时，审批模式的探索额度为 6 轮，自动模式默认 24 轮。可通过后端环境变量 `RENGU_QA_AUTO_EXPLORATION_ROUNDS` 调整自动模式额度（整数，至少 2）。一次模型决策发出的多项并行查询算一轮。取得足够证据即可回答，连续补查没有进展时提前收尾。已进入持续目标的事项按目标引擎自己的预算、等待和验收条件推进。

工作台新事项使用 `goalMode`；当前事项修订仅在用户主动选择时携带可选 `revisionMode`。已明确的只读及审批要求仍参与当前事项检查，独立新事项重新解释其授权。缺少操作范围时直接进入业务对象选择并保留原任务及累计预算。会话使用唯一编号，任务关联核验实际会话和已保存消息。实际页面、模式、兼容及清理记录见[聊天体验验收记录](26-11-15-chat-experience-rebuild.md)。

### 动作效果与方案验证

目标规划会使用已发布条件、动作字段效果和生命周期合同，对有明确状态模型的步骤执行独立方案验证。`GET /api/qa/v1/goals/{id}/plan-validation` 提供当前本人目标的只读验证结果。结果为 `valid/invalid/unverifiable/unsupported/timeout`，携带版本、时间、失败原因及预计变化，实际执行仍使用原动作和流程服务。

已确认的提交拒绝、终态失败或真实观测到的效果偏离会保留原始记录，使用最新业务观测重新规划。自动调整连续最多三次，有已验证的新操作效果后重新计数。审批模式下备选方案仍须审批。在途和结果未知的操作继续使用原回执核对。

通用目标使用持久化的 60 秒滑动窗口。每个窗口默认允许 512 次业务读取、64 次模型调用和 256 次工具调用。API 和任务消费者使用同一 `RENGU_GOAL_READ_LIMIT` 配置读取额度。额度用满时保留原检查点，释放后自动继续。已开始的只读核验可以跨窗口取完证据。单次原子动作校验若超过整个窗口容量，会返回该次操作需要的额度，未派发动作。累计计数继续用于审计，工作台的 `budget` 返回窗口内用量、累计读取数和可继续时间。升级使用迁移 `qa_0097_goal_read_window`，存量计数保留。

等待原回执按原运行编号核对。镜像尚未发布到动作完成时点，或效果需要后续采样时，任务等待新观测并继续核验。明确的失败或效果偏离仍触发受控重规划。目标截止时间、审批、对象集合权限和固定验收条件在自动继续时仍生效。

目标范围可选动态对象集合。提交 `scope` 项 `{objectType, collection:{id,version}, dynamic:true}` 授权同一版本集合的实时成员，并继续受目标配置、当前身份和行权限约束。规划和派发时均校验集合范围。审批模式要求目标同时属于本次审批范围和当前集合。集合定义修改后须重新选择版本。存量的固定范围及集合快照沿用原行为。

2026-11-21 在 Codex 内置浏览器完成本机采购验收。临时读取额度为每分钟 2 次时，`QT-0f80c84951964ee0b82c8fa16e178fde` 显示额度等待并在原检查点自动继续，累计读取从 2 次增至 8 次。恢复默认额度并刷新验收镜像后，原目标连续达标 30 秒。撤回 `ACT-20261121-0001` 后，`QT-1c2dd2761e8540f7904a93c76ea76826` 保留原回执、自动重新观察和规划，进入只读等待。`QT-9e2d59d4702e41cf88c12079909b763c` 的集合成员由 1 条变为 2 条，旧审批被拒绝，重规划使用同一集合版本纳入新增成员。该审批样本已取消，临时改动的验收订单状态已恢复。

业务目标的 `wait` 决策用于等待数据变化，固定条件和累计预算保留，相关事件可在原目标内唤醒核验。原标准与方案补充条件合并处理。实际页面证据、HTTP生命周期兼容和当前范围见[方案验证实施记录](26-11-15-plan-validation-implementation.md)。

用户发起的只读目标在等待固定验收条件时，连接器、指标及缺少有效变更事件来源的条件默认每 30 秒安排一次检查。`wait` 可声明整数 `pollIntervalSeconds`（15–300）。目标详情的 `dataPollIntervalSeconds` 给出实际使用的间隔，`nextWakeAt` 给出下次检查时间。全为对象条件且对应 CDC 事件订阅健康时，由事件唤醒。定期检查复用现有验收、读取预算和截止时间，保留原目标及证据。

### 统一业务条件（0080，分批实施）

2026-11-15新增 `conditions` 能力类型，可通过现有资源发现服务取得编号及固定版本。正常登录可在“构建 → 规则与自动化 → 业务条件”维护定义。`POST /api/ontology/v1/business-conditions/{id}/evaluate` 使用 `{version:整数,objectId}` 核验实际对象，机器调用要求 `objects:read` 及当前本人相应页面/对象权限。MCP工具为 `condition_evaluate`。返回真假、未知或冲突、来源、定义版本及观察编号，缺少证据时保留无法核验状态。

支持属性、逻辑组合、条件引用、固定指标口径及完整关系数量/存在性。属性合同可绑定动作、规则与生命周期，目标验收可引用固定业务条件。数据变化使相关观察失效，历史结果保留。实现、实际页面证据和后续计划见[统一语义实施记录](26-11-15-semantic-runtime-implementation.md)。

### 民用目标统一循环（0073–0079，核心民用链路已验收）

2026-11-14后续增加目标相关的可执行状态机制：新目标 `worldVersion=2` 先观察固定验收条件，仍须处理请求中的计算/流程工作，派发前检查真实操作条件，步骤完成后独立观察效果再推进；未知、未满足和已证实分别保存。普通问答可只读检查已发布动作的条件及预计效果。最新代码已重载，实际结果和未验收边界见[可执行本体记录](26-11-14-ontology-grounded-runtime.md)。已删除绑定可用 `GET /goals/triggers?retired=true` 查询本人历史，原回执接口继续有效。

本轮代码将办公维修和资产盘点接到既有任务、函数、动作、流程与事件服务。2026-11-15已完成当前平台的双账号返修闭环、盘点原流程与持续采样、异步在途跨进程恢复和取消、事件合并后的最新状态报告、多源续问及历史缺失处理。新目标另保存 `requirementContractVersion=1`，固定用户要求的计算/流程及成功证据；读取和报告不扩大写入范围。实际证据与未承诺的容量边界见[收尾记录](26-11-15-capability-goal-loop-closeout.md)，迁移历史见[实施台账](26-11-14-capability-goal-loop-implementation.md)。

- 新页面 `/use/business-goals` 管理目标、执行范围和事件绑定；办公新目标在该空间启用统一运行时后使用新合同，旧 `officeGoal` 任务保持原解释器。
- `GET /api/ontology/v1/meta/resources?q=...&kind=...&cursor=...` 返回当前本人获授权候选；`GET /meta/resources/{kind}/{code}?path=...&offset=...` 按需读定义。完整 `/meta/capabilities` 继续兼容，机器发现仍须 Bearer `meta:read` 和本体头。
- `PUT /api/qa/v1/goals/profile` 由空间所有者在独立民用空间配置动作、规则、流程及可修改对象类型。`POST /goals` 使用本人会话、本体头、稳定幂等键；`mode=plan|auto`，`deliverable=business|report`，`scope` 固定对象编号或集合版本，`acceptance` 保存结构化完成条件。
- Plan 可读取和纯计算，业务写入方案等待审阅；Auto 在当前目标授权与已发布策略内推进。报告交付、方案待审阅、目标经独立验收达成分别记录；不将本目标模式延续为其他新事项的永久限制。
- 新工具适配指标、同步/异步函数、接口、历史/分页/聚合/关系读取、规则评估与效果、动作、原流程运行。等待保存原 `jobId/runId`，恢复不新建资源；结果未知保留原记录并进入核对状态，取消未确认不显示为已取消。
- `/goals/triggers` 提供绑定的增删改查，`/{id}/receipts` 查询处理记录。绑定执行身份为创建者，每次触发检查当前身份、权限、定义和版本。事件消费使用独立已处理标识，不能用序号游标假设事务提交顺序。
- 办公资产和工单变更与 outbox 同事务保存。内置 `office.asset.changed` 与 `office.ticket.changed` 由业务服务发出；不能通过外部事件接口伪造。外部事件仍按原正式 schema、`eventId` 和凭据入口写入。
- 多人登录与凭据管理：密码仅保存哈希，首次登录要求更换初始密码；重置或停用撤销会话，存量用户不自动获得凭据或权限。双账号实际协作、非受派人员反馈拒绝、重置/停用撤销原会话已验收；临时账号已停用。

持续达标按实际采样证据计算，采样中断标记无法核验并重新计时，不证明未观察间隔内的全部状态。台账核验也不等于实物设备已经修复或清点。

### 独立办公维修 Plan/Auto（0072）

已实现范围是办公打印机、电脑、投影与会议屏的维修工单。通过独立工作空间、本人权限和固定工具白名单隔离，不向1030或其他既有业务本体开放自主执行。首次使用从 `/use/office-maintenance` 创建独立空白空间；已有对象或动作定义的空间不能安装该应用。

- 能力声明位于 `GET /api/ontology/v1/meta/capabilities` 的 `applications.officeMaintenance`，包含固定操作说明、目标输入schema和方案schema。该应用使用本人登录会话；不把服务账号、机器密钥或模型输出当作人工维修、验收身份。
- `POST /api/qa/v1/office/goals` 带本体头和幂等键。正文包含 `goal`、`mode: plan|auto`、`assetIds`（最多3台）、`outcome: assigned|closed`，以及可选 `preferredAssignee`。目标范围与核心完成标准由请求固定，模型不能缩减。
- Plan读取当前范围并生成带依赖的方案，停在 `plan_ready`，不建立工单。`POST /office/goals/{id}:approve` 必须带当前任务版本和planHash；设备/工单在规划后变化、任务暂停/取消或方案过期时拒绝旧批准。批准后的方案需要改变时重新审阅。
- Auto生成方案后，在固定白名单内自动执行建单、指派、提高优先级及验收后关单。已知版本或状态冲突最多自动重新规划一次，原步骤与回执保留。不能执行外部地址、任意对象、SQL或通用动作工具。
- 实际维修反馈、验收通过/拒绝由本人会话调用 `/office/tickets/{id}/feedback`，带版本和幂等键。反馈和目标唤醒在同一事务保存；重复反馈请求只返回原回执，不重复唤醒或消费目标预算。暂停期间的反馈保留，继续任务时重新观察。AI没有这些人工反馈工具。
- 办公操作返回runId，可通过 `/office/operations/{runId}` 查询持久成功回执。建单与回执同一数据库事务，且同一设备最多一个在办工单；网络恢复使用原键核对，不用新键重发。验收结果通过另一步读取实际工单记录判定，不根据模型总结宣布成功。
- `/office/assets`支持登记、版本化编辑和可恢复归档；有在办工单时不能归档。成员、工单、目标和回执均受当前工作空间及功能权限约束。
- 验收逐台核对方案承诺的维修人和优先级，不能用“已有任意维修人”代替指定人。成员目录只返回当前空间启用的 owner/editor，且同时满足智能助手查看、动作中心管理权限；批准方案和实际派工时重新检查。新凭据管理代码已补充，并核对账号是否开通；多用户权限检查不等于多人实用验收。
- 模型人员发现按20条分页，可用持久化 `office_members` 步骤搜索姓名/编号和读取下一页，不把首页之外的人当作不存在；每轮最多6次查询，结果进入原任务记录，重新规划时重新发现。前端 `/office/members?q=...&page=...` 使用同一权限过滤。
- `/office/status.runtime` 返回当前空间可执行队列的心跳、暂停状态和本人任务计数；`online` 只表示消费者心跳有效，`ready` 还要求空间未暂停。只读消费者和其他空间消费者不计为可执行后台，超过65秒没有心跳按离线显示。离线时目标可以排队，不谎报已开始执行。
- 办公页面在运行中每4秒更新，空闲时每20秒更新状态；连接失败时清除旧在线标识，恢复后自动清除加载错误。工单列表的 `rejectionReason` 从已保存回执取得最近一次未通过原因，仅在返修中展示；原维修报告和回执保留，重新提交、验收通过后可继续原目标。

默认最多9个计划步骤，保留现有模型/工具/读取预算；30分钟计算期限在等待人工补充、维修或验收时暂停，继续时使用剩余额度。该能力核验的是工单及人工确认记录，不等同于检测真实硬件是否修好。[本地实测与使用方式](26-11-11-unified-workbench-verification.md#2026-11-12-独立办公维修-planauto-交付)

### 数据质量目标与事件触发（0071）

数据质量目标支持1至12条当前正式关系。服务端固定检查范围与验收条件，逐项调用既有受控关系检查器，保存来源证据；AI只解释质量统计和数据维护建议，不决定验收是否通过，不接收原始对象行或事件载荷。此功能属于数据质量核查，不是任意业务目标的通用Auto执行。

- 本人登录创建：`POST /api/qa/v1/quality-goals`，带 `Idempotency-Key`、`X-Ontology-Id`，正文为 `{"relationIds":["能力目录中的关系编号"],"requireClean":true,"requireStreaming":false,"timeBudgetMinutes":30}`。编号应先通过元数据目录或 `/quality-goals/resources?section=relations&q=名称` 发现。运行时限可选1–120分钟，原请求未传此字段时仍为15分钟，保证原幂等请求兼容。
- `requireClean`要求没有错误级质量问题；关闭时验收要求是完成检查并报告实际问题。`requireStreaming`要求镜像证据具备正常CDC流状态，不代表零延迟或跨源原子快照。
- 返回原任务ID，继续用既有 `/api/qa/v1/tasks/{id}` 查询、暂停、恢复或取消。`state=completed`表示本轮处理结束；业务验收以 `acceptance.status`及逐项证据为准。报告已交付与目标达成分开记录。
- 创建事件配置：`POST /quality-goals/triggers`，在上述正文增加 `name`、`eventType`、`enabled`，同样使用幂等键。本人通过GET列表、PUT版本化编辑、POST `/{id}:pause`暂停、DELETE版本化移除；`/{id}/runs`分页查询事件与任务对应记录。配置由当前本体可编辑成员本人维护，外部生产方继续使用原事件入口和Bearer密钥，不冒充登录身份。
- 仅选择检查关系端点上正式发布的数据同步或外部事件；实时校验用户权限、正式版本及受控来源。暂停、修改或恢复配置从新事件开始，不重放旧事件。事件与任务在同一事务内记录；重复扫描不会重复派发。事件突发合并到尚未开始的同范围任务，开始读取后到达的变化形成后续任务。
- 来源暂未就绪时保留等待记录，最多等待15分钟再明确阻断。对象删除事件仍可检查已授权的完整关系范围，不要求被删除行继续存在。版本或权限变化停止派发，重新核对配置后再启用。

数据质量目标对平台PostgreSQL表及关系型镜像使用同一只读快照内的完整聚合核查，不再受单对象200行限制；返回完整计数及每类最多20个异常身份样例，原始全量数据不进入Python或模型。文本/整数类型、空白、大小写、基数和来源完整性继续核验。非共享本地快照来源保留原有界读取方式并明确超限；普通问答及旧固定核查的200行合同未改变。累计读取/工具/模型预算仍保留，长质量核查定期续租但不延长用户设置的截止时间，暂停/权限变化会停止运行。部署与本次实测见[维护及目标闭环验收记录](26-11-11-unified-workbench-verification.md#2026-11-12-数据质量目标规模与运行时限接续)。

一次集成涉及以下对象：

| 概念 | 含义 | 对 AI 的接口 |
|---|---|---|
| 工作空间 / 本体 | 一个独立的业务语义空间，数字编号如 `6`；名称“1030”不是编号 | `X-Ontology-Id` |
| 数据连接 | PostgreSQL、MySQL、达梦DM8及Elasticsearch来源连接，类型从当前元数据接口读取 | `/api/data/v1/datasources` |
| 对象类型 | 业务实体（如平台实例、探测事件） | capabilities `objects[]` |
| 属性 | 对象字段，带 API 名、类型、主键/标题/维度标记 | capabilities `objects[].properties[]` |
| 共享属性 / 对象接口 | 多种具体对象通过显式字段映射复用属性合同与通用规则，不合并对象身份 | capabilities `sharedProperties`、`interfaces`、`objects[].interfaces` |
| 关系类型 | 对象之间的有向关系 | `/api/ontology/v1/link-types` / capabilities |
| 受控绑定 | 已映射对象的字段授权；本地表、关系型外部镜像或 ES 原生单索引读取 | `/api/data/v1/governed-bindings`、`/external-read-bindings` |
| CDC | 达梦捕获、MySQL已提交binlog到平台镜像；视图只支持已验证身份的镜像 | `/api/data/v1/external-read-bindings/{code}/cdc/*` |
| 指标 | 固定版本聚合及组合/窗口程序；无时间指标支持当前快照计算 | capabilities `metrics[]` |
| 函数 | 本地受限计算、同步远程纯计算或持久异步任务，版本与合同固定 | capabilities `functions[]` |
| 动作类型 | 可对某对象执行的业务动作，带参数、策略、外部写回 | capabilities `actions[]` |
| 动作执行 | 一次动作的持久记录（暂存/执行中/成功/失败/结果未知/已对账） | `/machine/actions/{id}:execute`、`/machine/action-runs/{runId}` |
| 事件类型 | 外部软件产生的事件定义，带载荷 schema、去重、订阅 | capabilities `events[]` |
| 事件入站 | 生产方推送事件 | `POST /internal/v1/events` |
| 订阅 / 规则 | 事件触发规则、告警或动作 | capabilities `rules[]` |
| 正式发布 | 对已发布定义做完整校验并记录快照 | `/api/ontology/v1/releases/current`、`/releases:formal` |

正式发布和带定义改动的分支合并需要启用核心评测门槛。从「问答调优 → 评测」保存固定题集、最低通过率和有效期，再以配置该门槛的成员身份在「版本发布」或分支合并弹窗试跑。静态检查扫描当前空间 Workshop 页面及模板、业务条件、规则、认证问答与核心题集中的失效引用。检查输出 `impact`、`quality` 和 `blocked`，提交时后端重新校验。

| 预检查 | 请求方式与路径 | 请求参数 |
|---|---|---|
| 正式发布 | `POST /api/ontology/v1/releases:precheck` | `lockVersion` |
| 分支合并 | `POST /api/ontology/v1/delivery/branches/{id}/precheck` | 比较后返回的 `lockVersion`、`reviewDigest` 及所选 `choices` |

上述路径加 `/run` 即可送入已有 QA 评测队列。`quality.runId` 指向评测回执。分支试跑在回滚事务中套用已审阅差异并运行固定题集，保存评分回执。主线版本、分支审阅内容、题集、模型、授权范围或评分版本改变后须重新试跑。

2026-11-21 在本机采购合成验收空间实际操作。必填动作参数改名命中 4 张操作页和 1 个模板，合并保持禁用。兼容候选完成核心题集 `ER-27cd408ffe93488ca000` 后正式发布为 `v2026.11.47`。兼容分支用独立试跑 `ER-0f67be75e0284ac5bb6b` 通过门禁并完成合并。

集成有四个独立通道：

```text
软件数据库 ──只读连接──> 对象定义 ──受控绑定/CDC──> 平台可查询
软件业务 API <──动作写回──── 动作类型 <──人/规则/AI── 动作执行
软件事件   ──HTTP 入站──> 事件类型 ──订阅/规则──> 告警/动作
AI / 自动化 ──MCP 或机器 API──> 对象查询 / 指标 / 问数 / 动作 / 事件 / 函数
```

共享接口的业务读取使用能力目录 `interfaces[].query` 返回的 POST 路径（当前为 `/api/qa/v1/interfaces/{id}/search`），需要 `objects:read`，仍带 `X-Ontology-Id`。先读目录取得共享属性和实现映射；接口不是 SQL 表，不能猜表名、按同名字段自动关联或把不同对象的相同编号去重。返回行以 `objectType + id` 标识身份。元数据目录的 `meta:read` 不代替业务读取权限；字段、行级范围及用途授权仍按每个具体对象执行。配置、迁移、查询参数与通用规则边界见[共享属性与对象接口](26-11-07-shared-properties-interfaces.md)。

集合执行目标、接口继承与全局查询、并行/循环/集合流程、镜像历史读取及七类扩展 AI 计划新增 `interfaces_0066_inheritance`、`data_0067_mirror_history`。历史时点只读取当时已被平台捕获并发布的镜像，不回退到当前数据；平台事务与各 ES PIT 分别固定，不构成跨源原子快照。已有部署不重灌数据库，按[六项能力升级指南](26-11-09-six-capabilities-migration.md)迁移与配置；[前端验收记录](26-11-09-six-capabilities-verification.md)区分实际结果与未覆盖边界。

当前本地函数的能力目录入参带 `required`，依据已发布固定版本的实际签名及默认值生成。SDK和MCP工具使用同一声明，有默认值的参数可以省略，无默认值的可空参数仍须传入。远程函数使用固定 `inputSchema.required`。旧目录未声明时应重新读取新版目录，避免自行推测默认值。正常函数编辑也支持参数说明和登记示例，具体操作及实际回执见[四项接续修复](26-11-09-four-capabilities-followup.md)。

本地表与关系型镜像在同一逻辑请求内共用只读事务快照，公开来源提供 `dataVersion` 和 `consistency`。ES 等独立外部来源仍分别读取，不能将本地镜像版本解释成跨源提交点。部署需增量应用 `data_0059_mirror_read_snapshot`，保留已有对象及镜像。[读取合同与迁移](26-11-07-source-lifecycle-consistency.md)

治理与运行来源新增 `data_0061_source_read_evidence`。新运行按实际成功读取保存 `sourceRead`，镜像记录绑定和数据版本，CDC保留实际应用位置与来源观察，ES保留索引身份和读取时间。本人、当前本体的QA历史按原始档案展示，提问、回答、历史表格翻页和事件回放保留，不因当前权限或来源变化隐藏；访问者与本体边界仍生效。新查询、页面缓存、CSV、函数结果与远程外发分别执行当前用途和授权校验。升级步骤及展示合同分别见[治理与来源部署](26-11-07-governance-source-read.md)、[历史展示复验](26-11-09-eight-capabilities-recheck.md#历史会话按原始档案展示)。

QA的HTTP及SSE展示会将绝对值超过`2^53-1`的整数转为精确十进制字符串，原始快照和数值评分保留原类型。评测表单通过服务端提供的精确JSON文本保存结果与完整续问期望。新评分与执行引擎版本为3，旧评测需重新运行后才能认证当前正式发布。[闭环实操及接入兼容](26-11-09-capability-closure.md)

运行监控新增 `ops_0062_observability`，规则与 QA 页面分别使用独立 worker。部署须增量迁移并执行幂等队列运维准备，旧混合 worker 正常停止后再启两个入口。监控与周期外壳恢复仅供有权限的人类管理员会话访问，机器集成继续使用原业务运行接口。[运维升级与统计口径](26-11-07-operations-isolation.md)、[前端实际验证](26-11-07-operations-isolation-verification.md)

配置 HTTP 生命周期的动作在最终请求中携带保留字段 `renguLifecycle`，接收端须在自己的事务内核验状态、可选强 ETag、guard、effects 及幂等键，并返回严格匹配的 `renguLifecycleReceipt`。超时、缺证明的冲突和缺失成功证据保留未知，只按原运行查询回执。达梦新计划使用 v2 原生逐变更行镜像，旧 v1 需要显式升级，新历史从新捕获生效后开始。[HTTP 接收端合同](26-11-07-source-lifecycle-consistency.md)、[达梦捕获升级](26-11-07-dm-row-image-capture.md)

---

### 运行时序与业务验收基线

系统运行页新增“变更时序”，通过 `GET /api/admin/v1/operations/cdc-timeline` 展示同一源变化的捕获、平台应用、目标核验及分段耗时。独立 worker 的镜像和 CDC 调度状态读取持久化心跳。

问数调优页新增“业务验收基线”。迁移 `qa_0109_business_baselines` 提供追加保存的基线版本与运行回执，接口前缀为 `/api/qa/v1/tuning/eval/baselines`。可固定清单、指标、认证原题、写回收敛、超时对账、补偿及跨源分页期望。运行使用 UUID `Idempotency-Key`，逐项记录通过、失败和缺少证据。完整接口及本轮前端结果见 [变更时序与版本化业务验收](26-11-28-monitoring-business-baselines.md)。

## 2. 接入前准备

### 2.1 环境与工作空间

- 后端：`http://<host>:8000`；交互式接口文档：`/docs`；前端开发代理：`http://127.0.0.1:5280`。
- 健康检查：`GET /healthz`、`GET /readyz`。
- 查询当前工作空间编号：

```http
GET /api/ontology/v1/workspaces/current
X-Ontology-Id: 6
```

返回的 `id` 是数字编号，集成时写入 `X-Ontology-Id`。工作空间名称、页面上的“1030”等不是 API 编号。

`workspaces/current` 的 `workersPaused=true` 表示该本体后台任务已暂停。此时可以继续查询、诊断和编辑定义，但不能新发起/继续持久化流程、启动镜像或启用/推进CDC；后台分别返回 `AUTOMATION_PAUSED` 或 `WORKSPACE_PAUSED`，不要循环重试或重新创建运行。暂停与启用由真实所有者在工作空间管理页操作，接口为 `POST /api/ontology/v1/workspaces/{id}:pause-workers` / `:resume-workers`；机器密钥与预览身份不能代替该人工管理权限。暂停不会撤回已经发出的外部请求，查询原回执和恢复已确认的平台效果仍须使用原运行编号。

### 2.2 权限

- 工作空间成员角色：`owner` / `editor` / `viewer`。
- 数据源、对象、绑定、动作、事件和发布需要在对应页面有功能权限；所有写操作还需要工作空间非只读。
- 机器调用使用 API Key。API Key 绑定一个用户或服务账号，实际权限是“密钥 scope”与“绑定角色权限”的交集；行级范围也按绑定角色执行。

### 2.3 创建 API Key

只允许管理员在工作空间内创建。`POST /api/admin/v1/api-keys`：

```json
{
  "name": "erp-integration",
  "env": "生产",
  "scopes": [
    "meta:read",
    "objects:read",
    "actions:dry-run",
    "actions:execute",
    "events:ingest",
    "functions:invoke",
    "dynamic:read"
  ],
  "binding": { "kind": "服务账号", "serviceAccountId": "SA-..." },
  "lifeDays": 90,
  "actionTypes": ["dispatch_destroyer"],
  "eventTypes": ["SubmarineDetected"],
  "functionTypes": ["FN-1030-001"],
  "ratePerMinute": 120,
  "quotaPerDay": 10000,
  "ipAllow": ["10.0.0.0/8"],
  "note": "ERP 只读数据 + 动作执行 + 事件上报"
}
```

要点：

- `name` 只能是小写字母、数字、连字符，3–40 位。
- `env` 只能是 `生产` 或 `测试`；分别生成 `rg_live_` / `rg_test_` 前缀。
- `lifeDays` 只能是 `0 / 30 / 90 / 180 / 365`。
- `actionTypes` / `eventTypes` / `functionTypes` 为空列表表示“全部拒绝”，不传表示“该 scope 下全部允许”。动作/事件/函数白名单分别要求 `actions:*` / `events:ingest` / `functions:invoke` scope。
- 响应中的 `secret` 只返回一次；服务端只能保存哈希。丢失后只能轮换或重新签发。
- 生产集成建议使用服务账号，不要用个人账号密钥。

### 2.4 发现能力目录

```http
GET /api/ontology/v1/meta/capabilities
Authorization: Bearer rg_live_...
X-Ontology-Id: 6
```

返回：

```json
{
  "notes": ["..."],
  "omitted": [],
  "objects": [
    {
      "id": "PltPlatform",
      "api": "PltPlatform",
      "name": "平台实例",
      "rowAccess": "all",
      "properties": [
        {"api":"platform_id","name":"平台编号","type":"string","pk":true,"title":false},
        {"api":"platform_name","name":"平台名称","type":"string","pk":false,"title":true}
      ]
    }
  ],
  "metrics": [
    {"id":"first_detect_km","name":"目标发现距离","version":"v3","dims":["推演阶段","手段"],"trialReady":true}
  ],
  "actions": [
    {
      "id":"ddg_turn",
      "name":"驱逐舰转向",
      "object":"PltPlatform",
      "params":[{"api":"ddg_id","name":"驱逐舰编号","type":"字符串","required":true}],
      "policy":{"mode":"auto"},
      "machine":{
        "execute":{"method":"POST","path":"/api/ontology/v1/machine/actions/ddg_turn:execute","scope":"actions:execute","idempotencyHeader":"Idempotency-Key"}
      }
    }
  ],
  "events": [
    {
      "id":"SubmarineDetected",
      "name":"潜艇目标发现",
      "payload":[{"api":"detect_id","name":"事件编号","type":"字符串","required":true}],
      "ingest":{"method":"POST","path":"/internal/v1/events","scope":"events:ingest","accepting":true}
    }
  ],
  "functions": [
    {"id":"FN-1030-001","name":"cross_locate","inputs":[{"name":"bearing_mdeg","type":"Any"}]}
  ],
  "rules": [
    {"id":"R-001","name":"阶段门控：确认后前出","trigger":"事件","actionType":"dispatch_destroyer"}
  ]
}
```

约定：

- 对象用 `objects[].id` 作为 `objectType`。
- 指标用 `metrics[].id`；`trialReady:false` 的指标不能直接查询。
- 动作参数来自 `actions[].params`，动作目标对象类型来自 `actions[].object`。
- 动作的 `desc`、`conds`、`writeback` 为受控定义声明，不证明本次条件已通过、业务效果已发生或目标已达成；结构化执行映射与 Webhook 地址不在这些摘要中展开。
- 事件只导出 `ingest.accepting:true` 的外来源类型；载荷字段和必填项来自 `events[].payload`。
- 若某分节无权限，目录里可能没有该键或出现在 `omitted`；不要假设所有分节都存在。

`GET /api/ontology/v1/meta/capabilities` 需要 `meta:read`。对象查询还需要 `objects:read`；动作/事件/函数分别需要对应 scope。

---

## 3. 五分钟路径：让 AI 能查你的软件数据

### 3.1 新建数据连接

先测试未保存的连接参数：

```http
POST /api/data/v1/datasources:test
Content-Type: application/json

{
  "type": "达梦 DM8",
  "host": "192.168.3.19",
  "port": 5236,
  "database": "smrw",
  "user": "SYSDBA",
  "password": "...",
  "compatMode": "Oracle",
  "ssl": false
}
```

当前可新建的连接类型从 `GET /api/data/v1/datasources/meta` 的 `types` 获取，包含 `PostgreSQL`、`达梦 DM8`、`MySQL`、`Elasticsearch`。金仓和ERP历史类型保留查询与维护，新建及切换进入这两种类型由服务端拒绝。金仓原有PG协议别名尚缺专用适配和端到端验收。

当前能力范围、历史兼容与实际界面核验见[数据源能力清理记录](26-11-15-database-support-visibility.md)。

达梦和ES默认 `ssl:false`，PostgreSQL和MySQL默认 `ssl:true`。达梦TLS身份校验当前尚不可用，启用TLS的连接会明确失败。ES的 `database` 表示索引范围，默认 `*`，端口默认9200，技术schema固定为 `elasticsearch`。

同步镜像及CDC仅适用于达梦DM8和MySQL。PostgreSQL业务读取使用应用同库受控授权，ES使用原生读取。PostgreSQL和ES的新连接采用手动方式，当前同步入口按实际能力显示。达梦表单中的Oracle、SQL Server等项目属于DM兼容模式，库类型仍为达梦DM8。

保存连接：

```http
POST /api/data/v1/datasources
X-Ontology-Id: 6
Content-Type: application/json

{
  "name": "ERP 生产库",
  "type": "达梦 DM8",
  "host": "192.168.3.19",
  "port": 5236,
  "database": "smrw",
  "user": "SYSDBA",
  "password": "...",
  "mode": "实时（CDC）",
  "owner": "王敏",
  "ssl": false
}
```

`mode` 可选：`定时增量`、`定时全量`、`实时（CDC）`、`手动`。达梦以外的数据源如果启用了镜像定时同步，只有工作空间 owner 能操作。ES只接受 `手动`，该兼容字段不表示需要同步：ES通过已导入对象及 `/external-read-bindings/{code}` 的显式列授权进行原生只读查询，不建立平台镜像或CDC。

刷新库表目录：

```http
POST /api/data/v1/datasources/{dsId}/tables:refresh
```

或测试已保存连接：`POST /api/data/v1/datasources/{dsId}:test`。

### 3.2 预览并导入对象

```http
POST /api/data/v1/datasources/{dsId}/import-preview
Content-Type: application/json

{
  "schema": "smrw",
  "tables": ["PLT_PLATFORM"],
  "sampleValues": true
}
```

返回 `fingerprint`、`proposal.objectTypes[]`（表、主键、属性）和 `proposal.linkTypes[]`（根据外键生成的关系）。`sampleValues:true` 会只读采样低基数字段，用来建议维度和筛选，不会写源库。多表导入时，`objectTypes` 必须覆盖预览中的每一张表。

正式导入并发布：

```http
POST /api/data/v1/datasources/{dsId}/import-to-cr
Content-Type: application/json

{
  "schema": "smrw",
  "tables": ["PLT_PLATFORM"],
  "sampleValues": true,
  "fingerprint": "<预览返回的 64 位指纹>",
  "objectTypes": [
    {
      "table": "PLT_PLATFORM",
      "id": "PltPlatform",
      "name": "平台实例",
      "api": "PltPlatform",
      "owner": "王敏",
      "pk": "PLATFORM_ID",
      "titleField": "PLATFORM_NAME"
    }
  ],
  "includeLinks": false,
  "publish": true,
  "releaseLockVersion": 318,
  "title": "接入 ERP 平台实例",
  "reason": "AI 集成初始化"
}
```

- `publish:true` 会保存并生成一个新的工作版本，`releaseLockVersion` 必须等于 `GET /api/ontology/v1/releases/current` 的 `lockVersion`，否则 `409 VERSION_CONFLICT`。
- `publish:false` 只生成变更单草稿，需要之后在“变更与发布”里处理。
- `objectTypes[].id/api` 必须唯一，且不能与现有对象或未发布变更单冲突。
- 导入只生成对象/属性/关系定义，不会自动授予平台查询权限。还需要 3.3 的受控绑定。

### 3.3 受控绑定与实时同步

平台运行时只查询“受控表”。两条路径：

#### A. 达梦 DM8：外部只读绑定 + 触发器 CDC（推荐实时）

对象必须已发布，`source_table` 形如 `smrw.PLT_PLATFORM`，且绑定唯一达梦数据源。

1. 保存只读绑定：

```http
PUT /api/data/v1/external-read-bindings/PltPlatform
Content-Type: application/json

{
  "version": 0,
  "readColumns": ["PLATFORM_ID", "PLATFORM_NAME", "SIDE", "STATUS", "LON", "LAT"]
}
```

`version` 从 `GET /api/data/v1/external-read-bindings/PltPlatform` 读取：首次为 `0`。读取列必须来自对象的公开属性映射，且包含主键。

2. 探测、预览安装计划、安装、启用：

```http
GET  /api/data/v1/external-read-bindings/PltPlatform/cdc
POST /api/data/v1/external-read-bindings/PltPlatform/cdc/probe
POST /api/data/v1/external-read-bindings/PltPlatform/cdc/plan
     {"version": 1}
POST /api/data/v1/external-read-bindings/PltPlatform/cdc/install
     {"version": 1, "planDigest": "<plan 返回的 64 位摘要>"}
POST /api/data/v1/external-read-bindings/PltPlatform/cdc/enable
     {"version": 1, "reinitialize": true}
```

- 安装会向达梦源库安装私有触发器/日志对象，需要源库 DDL 权限；这是“需要源端写”的唯一场景，平台不写业务表。
- `enable` 会建立初始快照，随后进入 `catching_up`，再转为实时消费。
- 绑定列变化后必须重新 `plan` → `install` → 重新建立基线。
- 详细说明见 `docs/26-10-31-cdc-deployment-ai-guide.md` 和 `docs/26-10-31-cdc-live-verification.md`。

#### B. 非达梦 / 已有平台本地镜像：受控绑定

如果数据已经落到平台 PostgreSQL 的 `public.*` 表（你自己的 ETL、批同步或平台镜像），给对象登记受控读取列：

```http
PUT /api/data/v1/governed-bindings/PltPlatform
Content-Type: application/json

{
  "readColumns": ["platform_id", "platform_name", "side", "status"],
  "writeColumns": [],
  "bindingVersion": "<详情返回的 bindingVersion>"
}
```

- 对象 `source_table` 必须是 `public.<table>`。
- 需要 owner 角色和对象管理权限。
- `readColumns` 是列白名单；平台不会查询未登记列。
- 这条路径是“平台本地表”，不支持直接查询远端 PostgreSQL/MySQL；远端数据必须先镜像到平台库。

### 3.4 验证可查询

```http
POST /api/ontology/v1/machine/objects:query
Authorization: Bearer rg_live_...
X-Ontology-Id: 6
Content-Type: application/json

{
  "objectType": "PltPlatform",
  "kw": "DDG-101",
  "filters": {"status": ["UNDERWAY"]},
  "sort": "-last_update",
  "page": 1,
  "size": 20
}
```

成功时 `bound:true`，`items[]` 含 `id`、`title`、`values`。如果 `bound:false`，说明对象没有可查询的受控表，回到 3.3。

---

## 4. 运行时机器 API

### 4.1 对象查询

```http
POST /api/ontology/v1/machine/objects:query
Authorization: Bearer rg_live_...
X-Ontology-Id: 6
Content-Type: application/json

{
  "objectType": "EvtDetection",
  "kw": "",
  "filters": {
    "false_alarm": [0],
    "detect_time": {"min": "2026-11-01", "max": "2026-11-02"},
    "distance_km": {"min": 0, "max": 50}
  },
  "sort": "-detect_time",
  "page": 1,
  "size": 200,
  "withFacets": false
}
```

规则：

- `filters` 的键必须是对象属性 API 名；普通属性给取值数组，数值/时间给 `{min,max}` 闭区间；日期只给日期时包含当天。
- `sort` 前缀 `-` 表示倒序；`page>=1`，`size<=200`。
- 行级范围由调用身份决定；没有授权的对象/行不会返回。
- `withFacets` 默认 `true`，MCP 会去掉分面；机器集成通常传 `false`。
- 对象查询 scope：`objects:read`。

### 4.2 指标查询

```http
POST /api/qa/v1/mcp  ->  tools/call  metric_query
```

或直接调用平台评估器（内部接口，推荐用 MCP）：

```text
metric_query(metric="first_detect_km", days=30, period="day")
```

返回：

```json
{
  "id": "first_detect_km",
  "version": "v3",
  "formula": "MIN(EvtDetection.distance_km)",
  "rows": [{"date": "2026-11-02", "value": "29.1"}],
  "dataCutoff": "2026-11-02 20:25",
  "scope": "2026-10-04 至 2026-11-02 · 时间字段 ... · 当前用户可见数据"
}
```

- 普通公式使用单对象聚合。已保存的关系计划支持沿关系明细聚合、贡献身份去重、分组和筛选，组合公式支持固定版本引用和时间窗口。可执行状态以当前能力目录的 `trialReady` 为准。
- `days` 为 1–93。`period` 支持 `day`、`week`、`month`、`none`。MCP 默认日期模式及按日计算，快照模式使用 `snapshot:true` 并省略 `days`，`period` 省略或为 `none`。
- 指标读取要求 `meta:read` 和 `objects:read`。仅有元数据 scope 的机器密钥不能读取指标数值。已有集成应核对 scope 并重新签发具备实际读取授权的密钥。

也可以使用正式的分页 HTTP 入口 `POST /api/qa/v1/metrics/{id}/query`。请求使用 `metricVersion` 固定指标口径，`releaseVersion` 选择本体发布定义，`groupBy` 和 `filters` 使用该口径声明的维度编号，`page` 和 `size` 控制结果分页。HTTP 默认快照模式，与 MCP 保持原有日期模式的默认值不同。

历史口径按保存的执行合同读取当前获授权的数据，不重建业务库过去的状态。缺失旧合同或当前绑定已经变化时明确拒绝。完整页面步骤、关系计划、参数与现有本体适配见[复杂指标说明](26-11-07-complex-metrics.md)，实际业务验证见[复杂指标验收记录](26-11-07-complex-metrics-verification.md)。

语义层导出 `GET /api/ontology/v1/exports/metricflow` 现在保留无时间字段的快照指标，
通过平台内置确定性编译器汇总，指标元数据 `config.meta.rengu.hasTimeField=false`。
此类指标不能请求日期窗口或 `metric_time`。时间查询按所选指标及全部派生分项的
`agg_time_dimension` 校验，同一对象的多个指标不能相互借用时间字段。
已同步、已登记的受控镜像沿现有查询守卫执行，专用远端只读连接仍须先同步为受控镜像。

### 4.3 自然语言问数（MCP `qa_ask`）

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": {
    "name": "qa_ask",
    "arguments": {"question": "当前有哪些平台，蓝方潜艇在哪里？"}
  }
}
```

返回 `kind`（`answer` / `denied` / `clarify`）、`answer` 卡片和 `rowCount`。它只读、不建会话、不执行动作。动作类问题只给建议，`canStage:false`。API Key 没有 `dynamic:read` 时，回答中的告警、规则命中和动态摘要会被自动去掉。

适合：

- 不确定该用哪个对象/指标时做语义定位。
- 需要平台把自然语言转换成受控 SQL/指标查询。
- 需要解释口径、引用业务知识。

不适合：

- 批量、高频、确定字段的取数；这种情况用对象查询或指标查询。
- 任何写操作；写操作走动作执行或事件入站。

#### 按本体关系的受控多来源问数

平台查询技能随代码部署在 `backend/app/modules/qa/skills/`，按本轮授权对象、实际来源类型及字段操作能力加载；无需由外部调用方传技能名。每轮正常会话响应的可选 `querySkills` 仅提供技能 `id/revision`，不含指令正文或凭据，刷新后可恢复。业务口径仍来自当前本体的已发布定义，不在通用技能中固定表名、状态或默认时间。

智能助手可使用内部 `queryPlan`，先发现当前本体可见对象、授权字段及已发布等值关系，再分别读取本地PG、已完整同步并对齐删除的关系型镜像和ES原生索引，由服务端按关联键组合。单条SQL仍只读一个来源，不把跨来源JOIN发给ES，也不全量复制ES文档。外部软件继续调用既有问数入口，无需自行提交模型内部计划JSON或提供查找键。

- 每一步及候选补查均经过现有受控查询网关，保留本体、行级范围、字段明文和用途授权；关系端点不可见、类型不符或字段未授权时拒绝导航。来源配置、定义、关系及权限变化会使旧计划失效；正常连接测试或同步水位变化不使有效续问误失效。
- 中间查询禁止LIMIT/OFFSET/FETCH，超过10000行、导航键或展开明细时明确失败。用户TopN在完整计算后的最终组合中应用；最终展示最多200行，并明确标记truncated与计算后的行数。
- 整轮最多12次实际受控业务读取，主查询与空结果取值候选共用计数；另有180秒整轮时限和最多两次无进展修正。这些是技术故障、完整性及防循环护栏，不是费用预算。
- `latest`取每个实体最大非空时间。仅在用户明确提供真实排序依据时解开同时间记录并列，不默加主键或`_id`；仍并列则明确失败。先取最新再筛选时，状态等条件在最终组合中应用；left关联保留缺少关联记录的主体。
- 1:N展开不允许重复计算主体COUNT/SUM/AVG；主体去重计数须显式选主键。子对象计数不得把left缺失行算成子对象。跨来源没有全局事务快照，结果保留各来源实际读取时间。
- 多来源结果暂不支持固定到问数页面，也不自动叠加工作台已选scope/caliber；需在不限范围的会话中写明完整条件。多轮恢复只提供可信前轮计划与问题，每轮重新读数据，不重放旧行或旧键。

登录用户可通过 `GET /api/qa/v1/turns/{tid}/query-execution`，在显式 `X-Ontology-Id` 下查看本人轮次的对象、查询条件、导航、latest、最终过滤条件及步骤读取信息。此接口只读说明，不重新执行或修改查询，不返回完整SQL、服务器注入的键集合或源凭据；发布/目录权限边界已变化时返回 `QA_CONTEXT_CHANGED`。

多源续问的内部 `context.delta` 只声明本轮替换/取消的步骤字段以及形状、latest、排序和数量变化。服务器从可信旧计划继承未变条件；不能静默改变主体、关联路径或left/inner语义。复杂拓扑变化、部分跨字段OR编辑、需要重命名旧步骤的候选修正会要求澄清或开始新问题。普通HTTP/MCP使用者仍发送自然语言，不必手写delta。

多来源功能复用现有会话及sem_plan，不需要新增平台表迁移；首次启用ES类型仍需先完成ES数据源迁移。目前真实联查已覆盖PG＋ES、MySQL表/视图镜像＋ES及两跳关系；达梦当前连接测试返回-70019，尚未完成DM＋ES现场验收。此结论不包含镜像中断恢复或生产规模并发。详细接口与边界见[多来源问数合同](26-11-06-federated-query-contract.md)、[ES接入说明](26-11-06-elasticsearch-data-source.md)及[第二轮实际验收](26-11-07-es-multisource-verification.md)。

#### 平台智能助手的持久会话

以上MCP `qa_ask`是独立单问。平台工作台的多轮上下文另由 `/api/qa/v1/sessions/{sid}/turns` 与 `/turns:stream`维护，不要把两种调用方式混为一谈。

- 新客户端每次提问显式发送 `expectedHead`：当前已显示的末轮ID，空会话为 `null`。服务端在会话生成锁内核对，不一致返回 `QA_CONTEXT_CONFLICT`；SSE已经开始时通过 `error` 事件返回该错误。省略字段仅为兼容旧客户端。
- 断流、超时或冲突后先停止新提问，调用 `GET /api/qa/v1/sessions/{sid}?settled=true`。它等待同一会话的生成事务结束，再重读真实历史；只做GET恢复，不自动重发原POST。读取失败保持待同步状态并保留新草稿。

工作台服务端使用同次模型生成的结构化意图来理解查询变更、未执行动作参数修订、规则确认卡、澄清来源和任务结束；不要求调用方按固定句式或手写这些内部JSON。软件保留真实本体/会话来源、类型、权限和版本校验，生成建议并不授予执行权限。构建助手同样由模型选择目标和本轮字段补丁，解释不改草稿、撤销补丁显式删除。内部协议及兼容边界见[AI意图合同](26-11-06-ai-intent-contract.md)，指定2K页面结果见[可用性复验](26-11-06-assistant-usability-verification.md)。
- 普通交流、查询约束、未执行动作建议使用各自的可信来源，统一受本体、用户、发布版本、范围/口径及运行时权限/绑定边界约束。称呼与偏好按有界历史恢复，不保证无限永久记忆。历史业务引用不能证明当前数据或动作执行成功。
- 公开助手复用同一合同，但仍须由部署配置明确开放本体；不会因传入本体编号自动开放。其会话指针按本体独立保存。

本轮无需数据库迁移；前后端同步升级并重启API即可。设计及固定2K的真实页面验收见[上下文链路设计](26-11-06-assistant-context-design.md)与[验收记录](26-11-06-assistant-context-verification.md)。

### 4.4 动作执行

先确认动作在能力目录中存在且 `policy.mode` 不是 `suggest`。执行：

```http
POST /api/ontology/v1/machine/actions/ddg_turn:execute
Authorization: Bearer rg_live_...
X-Ontology-Id: 6
Idempotency-Key: erp-20261102-0001
Content-Type: application/json

{
  "objKind": "PltPlatform",
  "objId": "DDG-101",
  "expectedTypeVersion": "v3",
  "params": {"ddg_id": "DDG-101", "heading_deg": 90}
}
```

- `objKind` / `objId` 是目标对象类型和业务编号，不是数据库主键。
- `params` 按 `actions[].params` 的 API 名填写；必填参数缺失会返回 `422`。
- `Idempotency-Key` 必填；同一键重复请求返回同一个执行记录（HTTP 200 而不是 201）。
- 幂等键为 1–80 位字母、数字、下划线或连字符，作用域为本体与绑定主体；同主体密钥轮换后可继续使用原键。重复请求保持原动作、目标、参数和期望版本；内容不同返回 `409 IDEMPOTENCY_CONFLICT`。JSON 对象键重排不视为内容变化，数组顺序及布尔、数值、字符串类型变化仍算冲突。
- `expectedTypeVersion` 从当前能力目录的 `actions[].version` 获取。新执行与锁定的当前定义版本不符时返回 `409 ACTION_DEFINITION_VERSION_MISMATCH`，不会创建运行。已有原键且内容及原版本相符时返回原记录，不重新执行当前提交条件。旧 HTTP 调用可省略此字段以兼容，但不具备调用方期望版本保护。
- 响应：

```json
{
  "ok": true,
  "status": "待确认",
  "runId": "ACT-20261102-0096",
  "policyMode": "confirm",
  "typeVersion": "v3",
  "checks": {"passed": true, "checked": 3},
  "edits": [],
  "humanChecks": [],
  "retryable": false
}
```

状态含义：`待确认`、`审批中`、`执行中`、`成功`、`失败`、`结果未知`、`已撤回`、`已对账`。

动作策略：

| mode | 机器执行行为 |
|---|---|
| `auto` | 在日/阶段等限制内直接执行；超限或需审批转人工确认 |
| `confirm` | 只生成待确认记录；人工在动作中心/问数中确认 |
| `suggest` | 不导出为工具；机器执行会被拒绝 |

机器调用没有“审批”接口。`confirm` 或需审批的动作必须由有权限的人在平台确认。集成端应轮询：

```http
GET /api/ontology/v1/machine/action-runs/{runId}
Authorization: Bearer rg_live_...
X-Ontology-Id: 6
```

直到状态变为 `成功` / `失败` / `结果未知` / `已对账`。`结果未知` 必须人工对账，不要自动重试。

机器查询回执还包含当前权限允许的 `extRef`、`reconcile`、`failReason`、`unknownReason`、`dispatchPhase`、`localEffectsState` 和 `localEffectsError`；以对账结果区分外部成功与未执行，不把“已对账”单独解释为成功。查询仍校验动作类型白名单、本体、对象行及治理权限，不返回原始参数、内部复核快照或日志。

### 4.5 事件入站

```http
POST /internal/v1/events
Authorization: Bearer rg_live_...
X-Ontology-Id: 6
Content-Type: application/json

{
  "eventId": "erp-order-20261102-0001",
  "eventType": "SubmarineDetected",
  "occurredAt": "2026-11-02T20:30:00+08:00",
  "source": "erp",
  "objectType": "EvtDetection",
  "objectId": "DET-20261102203000",
  "payload": {
    "detect_id": "DET-20261102203000",
    "sensor_id": "SMK-N01",
    "detect_type": "PASSIVE",
    "bearing_mdeg": 181700,
    "range_m": 36300,
    "confidence_pct": 60,
    "false_alarm": false,
    "detect_time": "2026-11-02 20:30:00"
  },
  "dedupKey": "DET-20261102203000",
  "traceId": "trace-erp-0001"
}
```

规则：

- `eventId` 全局唯一、最长 64；同一 `eventId` + 同一信封返回 `{"eventId":"...","deduped":true}`；内容变化返回 `409 EVENT_ID_CONFLICT`。
- `eventType` 用事件类型的 code 或 api；必须是**外部来源**、已发布、`ingest.accepting:true`。
- `objectType` 必须匹配事件类型绑定的对象。
- `payload` 按 `events[].payload` 校验类型和必填；数值不能是字符串（`"60"` 不会自动转 `60`）。
- 信封最大 64 KiB。
- 事件按 `dedupKey` 窗口去重；达到订阅方条件后会触发规则/告警/动作。没有订阅方的事件是惰性的，不会算失败。
- 事件投递是“至少一次”，不保证顺序；外部写入必须幂等。
- 事件定义或发布版本变化后，旧快照的投递可能返回 `EVENT_RELEASE_CHANGED_REQUIRES_REVIEW`；重新发布后再继续。
- scope：`events:ingest`；API Key 还可以用 `eventTypes` 白名单限制。

事件不会直接返回规则结果；要看投递和告警，使用平台事件/告警页面或 `/api/ontology/v1/events` 相关接口（人类会话）。机器集成只需要确认入站成功。

### 4.6 函数调用

```http
POST /api/ontology/v1/machine/functions/FN-1030-001:invoke
Authorization: Bearer rg_live_...
X-Ontology-Id: 6
Content-Type: application/json

{
  "input": {
    "bearing_mdeg": 135200,
    "sensor_lon_udeg": 118950000,
    "sensor_lat_udeg": 15080000,
    "range_m": 39300,
    "passive_cep_dm": 700
  }
}
```

- 只允许已发布函数；返回 `output` 和 `ms`。
- 本地函数使用受限纯计算；同步远程函数只调用部署授权的计算服务。外部算法依赖部署在该计算服务内，业务写入走动作合同。
- scope：`functions:invoke`；可用 `functionTypes` 白名单限制。

本地函数机器 HTTP/MCP 调用使用明确的发布快照，严格校验有效入参（包括解释器补齐的默认值）与返回值，不将字符串转换为数值。`inputSchema/outputSchema` 与执行器共用受控类型合同，支持 JSON 基础类型、`Any`、可空联合、`Optional/Union`、数组、字符串键字典和标量 `Literal`（含对应 `typing.*` 拼法）。没有默认值的可空参数仍必填，显式 `null` 不等于省略；未注解按 `Any` 处理。

`version` 传入明确发布号时使用该快照；旧 HTTP 请求不传时选择当前发布号后固定读取，不执行可变代码冒充历史版本。未知业务别名、`Decimal`、非 JSON 类型或缺失发布快照会明确报错；能力目录保留该函数元数据并以 `machine.unavailable` 说明原因，不导出其可调用工具，也不影响其他定义。试跑、规则函数和远程函数保留各自既有类型策略，未全局收紧。

`runtimeMode=remote_job` 使用能力目录导出的 `machine.submit/status/query/cancel`，同步`:invoke`会返回`FUNCTION_ASYNC_REQUIRED`。异步提交为`POST /api/ontology/v1/functions/{code}/jobs`，携带稳定`Idempotency-Key`和`{input,version,kind:"api"}`。先保存返回的jobId，再用`GET /api/ontology/v1/function-jobs/{jobId}`读取状态与成功结果。未知时只查询原任务，取消须等待真实终态。丢失平台提交响应可用`POST /functions/{code}/jobs:lookup`与原`requestKey`恢复。长算法通过自动化函数步骤持久等待，成功后把`步骤.output`绑定给分支和动作。[部署、迁移与完整协议](26-11-07-function-jobs.md)

---

## 5. MCP 集成

### 5.1 端点与协议

- 地址：`POST /api/qa/v1/mcp`（注意是 `qa` 模块，不是 `/api/ontology/v1`）；`DELETE /api/qa/v1/mcp` 返回 `204`（无状态会话终止确认）。
- 协议：MCP Streamable HTTP 的无状态子集，JSON-RPC 2.0；单请求单响应并附带 `MCP-Protocol-Version` 响应头；服务端不发 SSE，`GET /api/qa/v1/mcp` 返回 405。
- 支持方法：`initialize`、`notifications/initialized`（通知无响应）、`ping`、`prompts/list`、`prompts/get`、`tools/list`、`tools/call`。
- 协议版本：`2025-06-18`（兼容 `2025-03-26`、`2024-11-05`）。
- 鉴权：入口要求 `meta:read` scope；每个工具再要求自己的 scope（例如业务读取需 `objects:read`，外部 AI 创建与构建专属本体需 `ontology:build`）。
- 每次请求独立，不使用会话头；所有请求都要带 `Authorization` 和 `X-Ontology-Id`。工作空间创建与本体构建类工具额外支持可选 `ontologyId` 参数，便于在创建新工作空间后无需重启 MCP 客户端即可直接操作新工作空间。

只读发现入口还包括 `GET /api/ontology/v1/workspaces/current`、`/releases/current`、`/link-types`、`/link-types/{id}`、`/functions`、`/functions/{code}` 和 `/functions/{code}/versions`。新签发的 `meta:read` 密钥仅获取安全的当前已发布定义投影，不包含关系质量样本、SQL、函数源码/示例、草稿或调用记录；函数详情与版本仍检查函数白名单。旧密钥的创建时权限快照不会自动扩大，缺页权限时按正常流程重新签发，不能借新路由扩大旧授权。函数执行继续要求 `functions:invoke`，安全元数据不授予执行权。

### 5.2 客户端配置模板

不同 MCP 客户端字段略有差异；下面是通用的 HTTP 服务器配置。示例见 `docs/ai/mcp-client.example.json`。

```json
{
  "mcpServers": {
    "rengu-ontology": {
      "type": "http",
      "url": "http://127.0.0.1:8000/api/qa/v1/mcp",
      "headers": {
        "Authorization": "Bearer rg_live_REPLACE_ME",
        "X-Ontology-Id": "6"
      }
    }
  }
}
```

- 桌面客户端若仅支持 stdio 传输，可直接使用仓库自带零依赖桥接脚本 `docs/ai/mcp_stdio_bridge.py`（通过环境变量 `RENGU_MCP_URL`、`RENGU_API_KEY`、`RENGU_ONTOLOGY_ID` 传入）；在「系统管理 → 开发者集成 → MCP 与 SDK」页签可直接复制 Streamable HTTP / Stdio 配置或一键新建含 `ontology:build` 权限的构建密钥；不要把密钥写进提交到代码仓库的配置。
- 生产使用 HTTPS；密钥放在客户端密钥库/环境变量中。
- 仓库内自带无第三方依赖的冒烟脚本：
  - 验证问数能力：`RENGU_API_KEY=... RENGU_ONTOLOGY_ID=1 python docs/ai/mcp_smoke.py --ask "当前有哪些对象？"`
  - 验证本体构建能力：`RENGU_API_KEY=... RENGU_ONTOLOGY_ID=1 python docs/ai/mcp_smoke.py --check-build`

### 5.3 初始化与工具发现

```http
POST /api/qa/v1/mcp
Authorization: Bearer rg_live_...
X-Ontology-Id: 6
Content-Type: application/json

{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"my-agent","version":"1.0"}}}
```

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "protocolVersion": "2025-06-18",
    "capabilities": {"tools": {"listChanged": false}},
    "serverInfo": {"name": "rengu-qa", "title": "问数", "version": "1.1"}
  }
}
```

然后：

```json
{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}
```

工具清单包括：

1. 问数专属：`qa_ask`、`object_query`、`metric_query`。
2. 平台导出的动作工具：`action_*`，按动作 `api` 或 `id` 生成。
3. 平台导出的事件/函数工具：`event_*`、`fn_*`。
4. 原动作运行查询：`get_action_run`，只读原记录，复用机器 HTTP 查询权限。它不依赖当前动作是否仍可执行；动作改为只建议或下线后，符合当前权限的原运行仍可查。

不要硬编码工具名；以 `tools/list` 为准。动作工具只在调用方有 `actions:execute`、动作在密钥白名单内、动作策略不是 `suggest` 时出现；事件工具只导出可入站的外来源类型。

### 5.4 工具调用

```json
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"object_query","arguments":{"objectType":"PltPlatform","kw":"DDG-101","size":5}}}
```

成功响应：

```json
{
  "jsonrpc": "2.0",
  "id": 3,
  "result": {
    "content": [{"type":"text","text":"{...JSON...}"}],
    "structuredContent": {"objectType":"PltPlatform","items":[...],"total":1},
    "isError": false
  }
}
```

- 问数专属工具同时返回 `content[0].text` 和 `structuredContent`。
- 平台导出工具（动作/事件/函数/回执查询）把目标接口的 JSON 放进 `content[0].text`；成功返回对象时也带 `structuredContent`，调用方可使用结构化结果或解析文本 JSON。
- 业务错误以工具结果 `isError:true` 返回（例如 `DATA_NOT_CONFIGURED`、`ACTION_POLICY_SUGGEST_ONLY`）；协议/权限错误返回 JSON-RPC error（`-32001` 表示 scope 不足）。
- 动作工具支持可选 `idempotencyKey`，格式与机器 HTTP 一致，原样转为请求头。同一业务操作换 JSON-RPC 编号仍须复用原键；相同内容返回原运行，不把参数或版本拼入显式键。省略时保留旧的“调用方 + 工具 + 参数 + JSON-RPC id”算法，仅兼容原调用，不能保证跨新请求编号去重。
- 新动作工具声明要求 `expectedTypeVersion`，从目录版本枚举取值；MCP 保留调用者传入的原版本，不擅自替换为最新版本。旧调用省略时仍兼容，保护边界与机器 HTTP 相同。
- 有 `runId` 时调用 `get_action_run` 查询原回执。结果未知时停止写入；提交响应丢失时可经原 HTTP 动作入口携带原幂等键及原内容恢复，不换键重新执行。动作工具已下线且丢失 `runId` 时，本批未新增 MCP 按键查找工具；需由原 HTTP 入口恢复或人工对账。

### 5.5 用 MCP 完成一次“查 + 办”

```text
1) tools/list
2) tools/call qa_ask {"question":"DDG-101 现在状态如何？"}
3) tools/call object_query {"objectType":"PltPlatform","filters":{"platform_id":["DDG-101"]}}
4) tools/call action_ddgTurn {"objId":"DDG-101","objKind":"PltPlatform","expectedTypeVersion":"<目录版本>","idempotencyKey":"erp-turn-0001","params":{"ddg_id":"DDG-101","heading_deg":90}}
5) 解析返回的 runId；tools/call get_action_run {"runId":"<原runId>"} 查询最终状态，或使用原机器HTTP查询
```

注意：第 4 步的 `action_ddgTurn` 名称只是示例，必须以 `tools/list` 返回的名称为准。`confirm` 策略下它只暂存，必须人工确认。

### 5.5.1 外部系统通过 MCP + AI 创建并构建专属本体（`ontology:build`）

外部系统及外部 AI Agent（Cursor、Claude Code、Claude Desktop、Windsurf、Codex、Antigravity 或自研 Agent）可通过连接 `POST /api/qa/v1/mcp`，为该外部系统创建独立的本体工作空间并完成全链路建模：

#### 密钥签发与最小权限边界

- 在「系统管理 → 开发者集成 → MCP 与 SDK」点击 **新建本体构建密钥**，或在「API 密钥」勾选 `meta:read` + `ontology:build`（可选加 `objects:read` 以便核验数据可读性）。
- `ontology:build` 仅允许绑定**真实用户身份**（且为当前工作空间 `owner` 或 `editor`），禁止授予服务账号；权限快照自动与当前真实角色取交集，且**不包含** `roles` / `api-keys` / `users` 等平台管理权限。
- 未携带 `ontology:build` 的存量密钥在 `tools/list` 中不可见任何构建工具，直接调用返回 `-32001`。

#### 本体创建与构建工具清单

| 工具名 | 所需 Scope | 说明 |
|---|---|---|
| `ontology_workspaces_list` | `meta:read` | 列出当前身份与密钥有权访问的全部本体工作空间 |
| `ontology_workspace_create` | `ontology:build` | 为外部系统创建独立本体工作空间，将当前用户设为 `owner`、初始化平台默认事件，并自动将该工作空间 ID 加入当前 API 密钥的 `ontology_ids` |
| `ontology_build_schema` | `ontology:build` | 获取全部允许维护的资源类型、字段合同、`${步骤key}` 依赖语法与建模规则（支持 `ontologyId`） |
| `ontology_build_search` / `ontology_build_read` / `ontology_build_inspect` | `ontology:build` | 检索已有定义（含草稿）、读取完整定义与版本、诊断对象主键与读写就绪度 |
| `ontology_build_source_search` / `ontology_build_source_read` | `ontology:build` | 检索已接入外部数据源的真实库表与列/主键/外键定义（不读样本数据），供配置 `source_mapping` |
| `ontology_build_plan_create` | `ontology:build` | 校验并持久化按依赖排序的跨资源构建计划（最多 20 步，支持 `${前序步骤key}` 引用） |
| `ontology_build_plan_get` | `ontology:build` | 查看构建计划状态、每步保存回执与失败诊断 |
| `ontology_build_plan_apply` | `ontology:build` | 按依赖顺序逐项保存（`applyAll=true` 默认连续推进；每步以工作副本 `scope=working` 落库，不污染正式发布列表；单步失败时保留已保存步骤并给出字段级 `issues`） |
| `ontology_build_plan_submit` / `ontology_build_job_get` | `ontology:build` | 将大型构建计划幂等提交至平台持久后台队列异步执行并查询进度与事件，避免单次 HTTP 超时 |
| `ontology_build_plan_revise` | `ontology:build` | 修订待执行或失败步骤的 `patch`，不重放已保存步骤 |
| `ontology_build_plan_verify` | `ontology:build` | 独立回读已保存定义、工程就绪度与能力配置（可选 `readData=true` 抽样核验可读性） |
| `ontology_build_definition_save` | `ontology:build` | 单步直接创建或更新单个定义，适合增量补充或微调 |
| `ontology_build_ai_generate` | `ontology:build` | 委托仁谷平台内置构建助手根据自然语言/数据结构描述生成构建计划，传 `autoApply=true` 可直接连续保存 |
| `builder_datasources_list` / `builder_provision_managed_table` / `builder_function_save` | `ontology:build` | 查看数据源与受控绑定、为对象初始化工作空间隔离托管表、直接保存本地/AI 函数（均支持 `ontologyId`） |
| `ontology_release_precheck` / `ontology_release_publish` | `ontology:build` | 正式发布前影响与评测门槛检查、发布正式完整快照版本（`scope=formal`） |
| `ontology_action_execute` / `ontology_action_run_get` | `actions:execute` | 跨工作空间执行能力目录中的动作并查询回执（强制带 `idempotencyKey`，支持 `ontologyId`），新建工作空间后无需重连即可写入业务数据 |

#### 推荐端到端调用链路（亦可通过 `prompts/get` 获取 `create_system_ontology` 模板）

```text
1) tools/call ontology_workspaces_list {}
2) tools/call ontology_workspace_create {"code":"erp-oms","name":"ERP 订单本体","domain":"供应链"}
   -> 返回 {"id": 42, "keyBound": true, ...}
3) tools/call ontology_build_schema {"ontologyId": 42}
4) 方式 A（外部 AI 直接建模，推荐）：
   - tools/call ontology_build_plan_create {"ontologyId": 42, "title": "...", "steps": [
       {"key":"order","target":"object","patch":{...}},
       {"key":"order_tbl","target":"read_binding","dependsOn":["order"],"patch":{"objectType":"${order}","managed":true}},
       {"key":"order_create","target":"action","dependsOn":["order","order_tbl"],"patch":{...}}
     ]}
   - tools/call ontology_build_plan_apply {"ontologyId": 42, "planId": "BUILD-...", "applyAll": true}
   - 若某步失败：按 issues 调用 ontology_build_plan_revise 后再次 apply
   方式 B（委托平台内置 AI）：
   - tools/call ontology_build_ai_generate {"ontologyId": 42, "prompt": "...", "autoApply": true}
5) tools/call ontology_build_plan_verify {"ontologyId": 42, "planId": "BUILD-...", "readData": true}
6) tools/call capabilities_get {"ontologyId": 42}
7) （可选归档正式版本）tools/call ontology_release_precheck {"ontologyId": 42}
   -> 门槛通过后 tools/call ontology_release_publish {"ontologyId": 42, "note": "初始版本"}
```

> `qa_ask`、`object_query`、`metric_query`、`interface_search`、`condition_evaluate`、`condition_facts`、`ontology_action_execute` 与 `ontology_action_run_get` 同样支持可选 `ontologyId` 参数，外部系统创建并建完专属本体后无需重连即可直接写入并查询验证；后续长期对接该本体时，也可直接将客户端请求头 `X-Ontology-Id` 设为新建工作空间的 `id`（例如 `42`）。可在「开发者集成 → API 密钥 → 维护配置」中查看密钥绑定的工作空间名称并按需收窄。

---

### 5.6 平台持久只读核查（S6，真人会话）

工作台使用 5.8 的统一自然语言入口；普通问答保持轻量，多步工作复用原持久任务。固定类型 `relationship-integrity-v1` 继续供既有调用和内部检查使用，按正式发布的直接等值关系，核查两端主键、关联键和悬空引用；此类型的 `goal` 是核查说明，执行范围由所选关系及当前读取模式确定，不解释自由文本过滤或任意目标。支持文本/整数键及 `1 : 1 / 1 : N / N : 1`，复杂谓词、函数、`via`、自关联和多对多明确拒绝。有界 AI 目标类型见 5.7。

任务属于平台持久记录写入，只供真实登录 Cookie、当前本体 owner/editor 且有 `qa-workbench` 权限的成员使用；不导出为 MCP 工具，不向机器密钥开放新 scope。所有请求仍显式带本体，浏览器写入遵守原 Origin 校验。

| 接口 | 合同 |
|---|---|
| `POST /api/qa/v1/tasks` | `Idempotency-Key` 为 1–80 位字母、数字、`_`、`-`；body 为 `{goal,relationId?,readMode:"current"}`。新建 201、原请求恢复 200；目标/输入不同则冲突 |
| `GET /api/qa/v1/tasks` | 本人当前本体列表；`page/size` 分页，`requestKey` 查询原创建请求，不重新 POST |
| `GET /api/qa/v1/tasks/{id}` | 读取原任务、版本、预算、步骤和证据；刷新或断连后使用此接口恢复 |
| `POST /tasks/{id}:input`（同 QA 前缀） | `{expectedVersion,questionId,relationId}` 补充原待答问题；旧版本或旧问题拒绝 |
| `POST /tasks/{id}:resume` | `{expectedVersion}` 继续原失败/阻断任务，重查当前权限及发布合同，不重置预算 |
| `POST /tasks/{id}:cancel` | `{expectedVersion}` 停止后续读取，保留已提交检查点；迟到结果受原领取令牌围栏拒绝 |

返回 `id/version/state/question/steps/budget/conclusion/error/evidenceUnavailable`。状态为 `queued/running/waiting_input/blocked/budget_exhausted/completed/failed/cancelled`。`completed` 表示核查报告已交付；是否发现数据问题看结果 `summary.status`、`findings` 和来源警告，不能直接解释为数据健康或业务目标已达成。

预算固定为最多 8 次逻辑对象读取、每次最多 200 行、首次领取起 15 分钟。一次逻辑读取包括计数和受限明细；预算在发送读取前持久预留，失败、中断及恢复不退还或归零，等待不延长已经启动的期限。超过行数不能截断后冒充完整结果。缺关系输入等待补充；缺绑定、部分镜像、明文/行级权限不足、缺实际来源证明或正式合同变化明确阻断。首批完整性结论要求两端完整可见，不能把不可见目标算作孤儿。

镜像须明确完整发布、删除对齐、无基线待处理，并有真实数据版本与绑定签名。完整但 CDC 重连的捕获数据可以核查，必须保留实时新鲜度未知警告。当前模式不支持 `asOf`；历史读取未实现于该任务类型，不会回退当前值冒充历史。关系检查在一个逻辑读取中重读两端，检查点恢复不复活旧 PG 事务或 ES PIT；独立外部来源仍不是全局原子快照。

需配套增量迁移 `qa_0068_read_tasks`、前后端代码及独立入口 `python -m app.modules.qa.task_worker`。`--once` 为一轮领取，每个任务完成一个完整检查点；正常三检查通常需要三轮。API 不自动启动该 worker，也未新增服务守护或运维监控配置。本体后台暂停时不得新建或继续推进，原记录查看及取消仍可用。部署和真实环境迁移须单独授权；用户已批准的实际实例见后文真实启用记录，不重复迁移。

任务表或当前必需列尚未安装时，各任务入口在真人权限检查后返回 `503 QA_TASK_SCHEMA_NOT_READY`，请管理员审核对应增量迁移；接口不会自动建表或弱化权限。页面“重新检测任务服务”只发 GET，保留原目标与恢复 key，不重发未知创建请求。

### 5.7 有界 AI 目标任务（真人会话，隔离试点已验）

同一任务入口增加 `taskType:"goal-agent-v1"`，`goal` 表示用户目标与约束，`relationId` 可作真实关系线索；不传 `taskType` 继续采用原固定类型。默认 `allowActions:false`。模型仅在当前授权目录和已提交观察中选择受支持的检查、字段读取、询问或结论；服务器拒绝未知工具、自由 SQL/代码、未授权字段、伪造证据和无真实同类型目标读取依据的动作建议。直接问答仍不创建任务。

AI 类型累计最多 12 次模型物理请求、12 次工具/嵌套函数派发、24 次实际对象逻辑读取，每次最多 200 行；首次领取后 15 分钟与原 3 分钟租约保持。JSON 回退、一次有界格式修正、嵌套动作条件读取和恢复均先持久扣预算，不重置；固定关系类型仍限 8 次读取。现只支持当前数据，不把缺失历史回退成当前。

新增接口沿用 `/api/qa/v1/tasks/{id}` 前缀：`:message` 传 `expectedVersion/clientMessageId/text/mode`（普通 `followup` 或绑定当前 `questionId` 的 `supplement`）；`:revise` 传完整新 `goal/allowActions` 及版本、消息编号；`:pause` 传当前版本。重复消息内容不同冲突，普通追问不改变目标或授权；明确修订保留历史，原确认失效。

显式允许建议后，模型也只能先提出待人工确认操作。`:confirm-action` 绑定原 `proposalId/digest/expectedVersion`，保存原运行后才复用既有动作内核；`:action-status` 只查询原运行。每次执行仍核对当前定义、策略、权限、参数与提交条件。状态增加 `paused/waiting_confirmation/waiting_action/unknown`。`UNKNOWN` 停止依赖步骤，仅用原 `runId` 查询或对账，不允许通过独立重提或新任务、新键绕过。

`completed` 表示结论已交付；`report_ready/goal_verified/not_met/unverifiable` 分开表达报告、独立已核验、未达成和无法核验。成功回执不能代替后续受控读取，部分可见不能报告全量完成。输入、模型输出或工具结果出现常见 API Key/Bearer 凭据形态会拒绝持久化和模型传递；调用方仍必须主动去除所有秘密，不能把形态检查当作完整敏感数据识别。

新增迁移 `qa_0069_goal_agent`、`qa_0070_goal_read_budget`，沿用同一独立 worker，未增加新机器 scope 或代理框架。只有合成场景完成受控动作验收，真实业务部署、历史读取、生产动作及实时仿真没有据此通过。完整接口、隔离初始化、模型重复用例、停止和回退见[闭环试点复验说明](26-11-11-ai-workbench-pilot-verification.md)和[交接台账 r6](26-11-10-ai-workbench-handoff.md)。

正常运行使用 `python -m app.modules.qa.task_worker`（或 `make task-worker`），处理所有未暂停本体，支持查证、建议、具体确认后的执行与核验。权限、发布版本、提交条件、幂等和有效确认继续在原业务引擎检查。`--ontology <编号> --read-only` 仅为有意限定的维护/排障模式，不领取已确认的执行步骤，不能把它当作完整工作台的部署方式。此前本体 6 的限定试点记录保留作历史证据，不作为当前产品使用要求。

### 5.8 统一自然语言入口（真人会话）

`POST /api/qa/v1/workbench/dispatch` 接收 `{message,clientMessageId,sessionId?,expectedHead?,taskId?,expectedTaskVersion?,questionId?}`，在一次请求内复用现有直接问答或持久任务，不要求用户先选模式、关系或建议开关。真实模型依据当前消息、会话限制与原任务决定回答、开始查证、澄清、补充、追问、修订、暂停、继续或取消；后端仍独立校验当前权限、目录、证据、原版本与预算。此接口不接受确认或执行指令，不能代替具体操作的授权。

同一 `clientMessageId` 重放必须保持原内容；响应未知只用 `GET /workbench/requests/{clientMessageId}` 查原请求，不能新建会话、换请求号或重置任务预算。`GET /workbench/history` 提供统一分页历史，`GET /workbench/sessions/{sessionId}` 提供原会话、关联任务和当前游标。所有入口仅供真实登录 Cookie 使用，显式本体、Origin、拥有者及页面权限边界不变，不新增机器 scope。

明确的目录候选选择绑定原 `questionId`、任务及版本后直接补充原任务，不再用模型重新猜点击含义；未知/同名候选仍须澄清。复制原目标另建核查仅允许原事项已完成且用户明确重查；未完成、受阻或预算耗尽的事项不能借此重置进度和预算。

新入口使用 `confirm-required` 建议模式：用户直接表达业务需求，无模式或建议开关。明确“这次只查不改”仅约束该事项；独立新事项不继承旧限制。先查再处理时自然语言更新目标并准备具体操作，不要求用户说“解除只读”。“只告诉结果”“简短回答”仅是输出偏好。建议有可用动作且权限允许时，通过具体确认卡绑定 `proposalId/digest/expectedVersion`；动作按原幂等键、原 `runId` 查询并独立核验。旧 Task API 未显式使用新建议模式时，保留 5.7 的原合同。

统一入口不新增表或迁移，依赖已有 0068–0070。配套正常任务 worker 必须运行；只有维护模式 worker 时，界面上的确认不会被其消费，这属于运行配置不完整，应由维护者修复，不能要求用户改变业务提问。实际验证与历史未覆盖项见[统一入口复验记录](26-11-11-unified-workbench-verification.md)。

---

## 6. 外部系统写回与动作

如果软件需要被本体“操作”，需要在平台登记外部系统和动作类型。

### 6.1 新建外部系统

```http
POST /api/data/v1/ext-systems
Content-Type: application/json

{
  "name": "ERP 生产系统",
  "vendor": "SAP",
  "category": "ERP",
  "endpoint": "https://erp.example.com",
  "auth": "OAuth 2.0（客户端凭证）",
  "authDetail": "POST /oauth/token",
  "idempotent": true,
  "idemKey": "Idempotency-Key",
  "timeoutMs": 10000,
  "maxRetry": 0,
  "rateLimit": "10 次/秒",
  "owner": "王敏",
  "env": "生产"
}
```

- `endpoint` 是外部系统根地址；动作接口必须与它同源。
- 不支持幂等时 `idemKey` 存 `-`、`maxRetry` 为 0。
- 测试连通性：`POST /api/data/v1/ext-systems/{sysId}:test`。

### 6.2 登记接口目录

连接器操作通过 `POST /api/data/v1/ext-systems/{sysCode}/operations/{opCode}:execute` 调用，提交 `{"inputs":{...}}`。对于 `action` 和 `emit`，调用者需有外部系统管理权限，同一次业务请求使用固定的 `Idempotency-Key`。平台在发送前持久化 `runId`。相同编号和参数返回原回执，替换参数会返回 `409 IDEMPOTENCY_CONFLICT`。

在原本体、身份和数据用途下，用 `GET /api/data/v1/connector-runs/{runId}` 查询状态。若首次响应丢失，用原请求头调用 `GET /api/data/v1/ext-systems/{sysCode}/operations/{opCode}/receipt` 找回编号。状态包括 `running`、`succeeded`、`failed` 和 `unknown`。执行结果未知时，先核实外部记录，再调用 `POST /api/data/v1/connector-runs/{runId}:reconcile`，提交 `outcome`（`succeeded` 或 `failed`）及 `note`。前端「外部系统 → 操作目录 → 在线调试」提供相同的刷新回执和对账入口。

`PUT /api/data/v1/ext-systems/{sysId}/http-endpoints`，带上当前 `version`：

```json
{
  "version": 13,
  "endpoints": [
    {
      "id": "probe_state",
      "name": "状态探测",
      "purpose": "probe",
      "method": "GET",
      "path": "/health"
    },
    {
      "id": "ddg_turn",
      "name": "驱逐舰转向",
      "purpose": "action",
      "method": "POST",
      "path": "/api/platform/execute",
      "httpMapping": {
        "request": [
          {"value": "ddg_turn", "target": "action"},
          {"source": "params.ddg_id", "target": "ddg_id"},
          {"source": "params.heading_deg", "target": "heading_deg"},
          {"value": "EXT_SERVICE_01", "target": "operator"}
        ],
        "response": {
          "status": "status",
          "success": "SUCCESS",
          "failed": "FAILED",
          "unknown": "UNKNOWN",
          "reason": "reason",
          "code": "code",
          "receiptId": "receiptId"
        }
      }
    }
  ]
}
```

- 探测接口只能有一个、GET、无映射；动作接口支持 POST/PUT/PATCH。
- `httpMapping.request` 只允许 `value` 或 `params.<动作参数>`；不要把密钥、SQL 或任意表达式写进映射。
- 保存后给动作类型选择 `httpEndpointId`，并保存外部系统动作授权（`/action-authorizations`）。

### 6.3 动作类型定义

动作类型通过变更单保存。完整的 CR 流程：

```text
POST /api/ontology/v1/change-requests                 建单
POST /api/ontology/v1/change-requests/{cr}/targets    登记动作目标（kind=action, id=动作编码, isNew=true）
PUT  /api/ontology/v1/change-requests/{cr}/items      写 def / params / config / policy 段
POST /api/ontology/v1/change-requests/{cr}:submit
POST /api/ontology/v1/change-requests/{cr}:approve
POST /api/ontology/v1/releases                         发布已通过的变更单
```

动作常用段：

- `def`：`name`、`api`、`group`、`targetKind`、`owner`、`desc`、`approval`、`runners`。
- `params`：每行 `{api,name,type,required,ruleExpr?}`。
- `config`：`sysId`、`idemKey`、`endpoint`、`httpMapping`、`httpEndpointId`，或声明式写回。
- `policy`：`{mode:"auto"|"confirm"|"suggest", limits:{dailyCount}, overflow:"stage"}`。

如果 AI 只需要“集成运行时”，动作定义可以有人在平台 UI 里完成；AI 通过能力目录拿到 `actions[]` 后执行。

---

## 7. 事件与规则

### 7.1 事件类型定义

事件类型也通过变更单定义：`kind=event`，段 `def` / `payload` / `subs` 等。最少需要：

- `code` / `api` / `name` / `source=external` / `object`（绑定对象）/ 状态 `已发布`。
- `payload`：每个字段 `{api,name,type,required,desc}`；类型使用平台类型名（字符串、整数、金额、百分比、小数、布尔、日期、日期时间、枚举）。
- 去重键和窗口：例如 `detect_id` / `1 小时`。
- 订阅：规则订阅（`rule_code`）或页面订阅；没有订阅方的事件是惰性的。
- 接收快照的订阅列表为空时，事件直接进入“无需投递”的处理终态，不产生永久待投递积压；这不代表外部系统接收成功。有订阅、停用订阅或已有投递记录不能按空订阅处理。
- 历史空订阅积压由真实所有者在事件类型“近期事件→核对无订阅事件”处理，接口 `POST /api/ontology/v1/event-types/{typeId}:settle-inert`；每批最多200条，返回 `settled/hasMore`。只修正从未创建投递记录的真实待投递事件，保留载荷、时间与快照，不发送或重放。此入口不是机器事件写入或UNKNOWN业务重试接口。

事件类型发布后才会出现在 capability 的 `events[]`，`ingest.accepting` 为 true 时才能写入。

### 7.2 事件投递语义

- 入站成功只代表平台持久化成功，不代表规则/动作已经执行。
- 投递是至少一次；订阅顺序通常“不保证”，需要顺序时在事件类型上声明对象有序，并由平台按对象串行。
- 事件快照绑定发布版本；定义变化或发布切换时，旧快照可能被拒绝，需要重新发布/重新入站。
- 重试有上限：预检永久错误第一次就终止；HTTP 投递只对可重试状态重试，默认预算 3 次；未知结果人工处理，不盲目重发。

---

## 8. 权限、安全与多本体

- 每个请求显式传 `X-Ontology-Id`；一个 API Key 只绑定允许的工作空间。
- API Key 不能使用 `X-Demo-As`、`previewAs`、`?full` 等人类预览参数。
- 行级范围由绑定角色决定；`rowAccess` 为 `all` 表示不限，`scoped`/`none` 由角色范围控制。没有授权时返回空集或 `EVENT_OBJECT_FORBIDDEN`，不要尝试绕过。
- 生产使用 HTTPS；密钥放在服务端密钥库，不写入前端、日志、URL 或仓库。
- 为不同软件签发不同 API Key，按需授予 scope 和类型白名单，设置到期时间、IP 白名单、每分钟/每日配额。
- 删除/停用对象、绑定、动作或事件前，先停止对应集成并吊销密钥。
- 外部系统写回只允许登记的同源接口；不要让平台访问任意 URL。

---

## 9. 错误处理速查

平台错误统一为：

```json
{
  "code": "DATA_NOT_CONFIGURED",
  "message": "外部数据源已接入，但还没有可查询的同步结果",
  "details": {"..." : "..."},
  "requestId": "..."
}
```

常见错误：

| code / 状态 | 含义 | 处理 |
|---|---|---|
| `401 UNAUTHORIZED` | 缺少/失效的 Cookie 或 API Key | 检查 Authorization |
| `403 FORBIDDEN` / `NO_PERMISSION` | scope、工作空间或行级权限不足 | 检查 API Key scope/白名单/角色绑定 |
| `403 ReadOnly` / `READ_ONLY_VIEW` | 工作空间只读或 viewer 写操作 | 用 editor/owner |
| `404 NOT_FOUND` | 对象/动作/事件/工作空间不存在 | 重新发现能力目录 |
| `409 VERSION_CONFLICT` | 版本锁已变化 | 重新读取 `releases/current` 后重试 |
| `409 EVENT_ID_CONFLICT` | 同 eventId 信封不同 | 生成新 eventId，或复用原信封 |
| `409 EVENT_RELEASE_CHANGED_REQUIRES_REVIEW` | 事件快照与当前发布不一致 | 等发布完成/重新发布，不要重放旧事件 |
| `409 ACTION_POLICY_SUGGEST_ONLY` | 动作只允许建议 | 不要执行；转人工 |
| `409 ACTION_STILL_QUEUED` | 动作仍在队列 | 轮询 runId |
| `422 SUBMISSION_CRITERIA_FAILED` | 动作提交条件未满足 | 按 details 检查参数/对象状态 |
| `422 DATA_NOT_CONFIGURED` | 对象没有可查询绑定/同步 | 完成 3.3 或等待 CDC 首轮同步 |
| `422 SQL_REJECTED` | 问数生成的 SQL 被守卫拒绝 | 使用能力目录字段；不要拼 SQL |
| `429 RATE_LIMITED` | API Key 配额/速率超限 | 退避，检查配额 |
| `503 EVENT_INGRESS_UNAVAILABLE` | 该工作空间未配置事件令牌 | 用 API Key `events:ingest` 或联系管理员 |
| MCP `-32001` | 该工具 scope 不足 | 补 API Key scope |

`REQUEST_ID`：响应头 `X-Request-ID` 与错误体 `requestId` 可用于服务端排障。异步 worker 的日志请求 ID 可能是 `-`，应按 `runId` / `eventId` 关联。

---

## 10. AI 验收清单

集成完成后，按顺序跑：

1. `GET /api/ontology/v1/workspaces/current` 得到工作空间编号。
2. `GET /api/ontology/v1/meta/capabilities` 成功，目标对象/指标/动作/事件都在目录中。
3. `object_query` 对目标对象返回 `bound:true` 且至少一条真实业务行。
4. `metric_query` 对至少一个 `trialReady:true` 指标返回数值和 `dataCutoff`。
5. `qa_ask` 回答一个已知问题，返回 `answer` 卡片。
6. 动作以 `Idempotency-Key` 提交一次，拿到 `runId`；轮询到 `成功` 或 `已对账`。
7. 事件用 `eventId` 入站一次，重复提交得到 `deduped:true`；在事件页面看到入站记录。
8. MCP `initialize` + `tools/list` + `tools/call` 全部成功；工具名不硬编码。
9. 用错误密钥/缺 scope 的密钥验证 `401/403/-32001`，确认最小权限生效。
10. 记录本次集成的 API Key、工作空间、动作/事件白名单和验收时间。

---

## 11. 参考接口

| 用途 | 方法与路径 | scope |
|---|---|---|
| 能力目录 | `GET /api/ontology/v1/meta/capabilities` | `meta:read` |
| 当前定义血缘 | `GET /api/ontology/v1/ontology/lineage` | `meta:read`，叠加页面与属性权限 |
| 对象查询 | `POST /api/ontology/v1/machine/objects:query` | `objects:read` |
| 函数调用 | `POST /api/ontology/v1/machine/functions/{code}:invoke` | `functions:invoke` |
| 动作执行 | `POST /api/ontology/v1/machine/actions/{id}:execute` | `actions:execute` |
| 动作结果 | `GET /api/ontology/v1/machine/action-runs/{runId}` | `actions:execute` |
| 事件入站 | `POST /internal/v1/events` | `events:ingest` |
| MCP | `POST /api/qa/v1/mcp` | `meta:read` + 工具 scope |
| 数据连接 | `POST /api/data/v1/datasources` | 页面权限 |
| 导入对象 | `POST /api/data/v1/datasources/{dsId}/import-to-cr` | 页面权限 |
| 外部只读绑定 | `PUT /api/data/v1/external-read-bindings/{code}` | owner |
| CDC 计划/安装/启用 | `POST /api/data/v1/external-read-bindings/{code}/cdc/*` | owner |
| 受控绑定 | `PUT /api/data/v1/governed-bindings/{code}` | owner |
| 外部系统 | `POST /api/data/v1/ext-systems` | 页面权限 |
| 接口目录 | `PUT /api/data/v1/ext-systems/{id}/http-endpoints` | 页面权限 |
| API Key | `POST /api/admin/v1/api-keys` | 管理员 |
| 当前发布 | `GET /api/ontology/v1/releases/current` | 页面权限 |
| 正式发布 | `POST /api/ontology/v1/releases:formal` | 本体管理员 |

更深入的数据同步与发布操作见仓库 `docs/` 下的 CDC、事件和发布专题文档。

2026-11-03增量能力及保留数据迁移步骤见[能力迁移](26-11-03-capability-migration.md)、[受控远程函数](26-11-03-remote-functions.md)、[源数据库写回与MySQL CDC](26-11-03-source-channel-verification.md)及[分类、用途、掩码与多跳权限](26-11-03-governance.md)。配置了用途策略时，客户端还须传真实授权的 `X-Data-Purpose`；用途字符串不替代身份、密钥scope、对象或行级授权。
