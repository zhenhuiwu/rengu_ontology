# 操作页交付与前端验收

操作页保存在“使用 → 操作中心 → 页面与模板”。运行地址为 `/use/qa/pages?ontology=<本体编号>&workshop=<页面编号>`。列表分页继续用 `page`，原报表详情继续用 `page_id`。

## 数据与兼容

新增 Alembic 迁移 `qa_0094_workshop`，父版本为 `ontology_0093_purge_workspace`。迁移为 `qa_page` 和 `qa_template` 增加可空的 `workshop` JSONB 列，并创建按本体隔离的 `qa_workshop_batch` 批次回执表。已有页面和模板的空配置表示传统报表。操作页的组件顺序保存在布局配置里。原报表卡继续使用 `QaPageCard`、`CardViz`、原查询合同、刷新和订阅逻辑。已有报表也可从页面设置选择“编排为操作页”，保留已有报表卡。

## HTTP 合同

下列相对路径均属于 `/api/qa/v1`。通过当前用户的登录会话访问，携带 `X-Ontology-Id`，使用数据用途策略时带上当前 `X-Data-Purpose`。

| 方法及路径 | 输入 | 成功返回或效果 |
| --- | --- | --- |
| `GET /workshop/catalog` | 当前本体 | `objects,collections,relations,actions`。对象带可见属性和筛选、排序标志，动作带参数、版本、策略和当前账号的 `canExecute` |
| `POST /pages` | `{name,pageType:"workshop",workshop}` | 创建操作页，返回完整页面 |
| `PUT /pages/{pid}/workshop` | `{lockVersion,workshop}` 或 `{lockVersion,widgets}` | 保存编排或将原报表编排为操作页。只提交 `widgets` 时保留原有查询与挂载配置。过期编辑返回版本冲突 |
| `GET /pages/{pid}` | 原 P3 | 操作页返回 `pageType,workshopWidgets` 和按查看人权限投影的 `workshop` |
| `POST /pages:from-workbench` | `{turnId}` 或 `{taskId}`，二选一 | 使用本人的结构化查询、可识别的来源范围、动作建议或回执生成页面。同一本人来源重复点击返回已生成页面 |
| `POST /pages/{pid}/objects:query` | `{kw?,filters?,sort?,page?,size?,objectId?}` | `{primaryKey,columns,rows,page,size,total}`。筛选与保存的来源范围取交集，`sort` 前缀 `-` 表示降序 |
| `POST /pages/{pid}/relations/{rid}:query` | `{objectId,page?,size?}` | 核对活动行及已配置关系，通过与 `POST /object-sets/evaluate` 共用的 Traverse 执行器读取关联对象，返回相同表格结构 |
| `GET /object-sets/timeline/{objectType}` | 查询参数 `objectId,limit` | 原时间线接口，按当前主键及字段权限返回版本和写回记录 |
| `POST /pages/{pid}/cards:query` | `{}` | 返回 `{cards}`，按查看人重新计算本页报表卡片，供动作后的局部刷新使用 |
| `POST /pages/{pid}/actions/{actionId}:execute` | 请求头 `Idempotency-Key` 与正文 `batchRequestId` 使用相同 UUID。正文另含 `objectType,expectedTypeVersion,objectIds,params,targetParams` | 每个对象独立提交并记录结果。返回 `{batchRequestId,items,complete}`。逐项包含目标、状态，以及可用的 `runId`、原因和对账信息 |
| `GET /pages/{pid}/action-batches/{batchRequestId}` | 原批次编号 | 查询原运行的当前状态。批次 `complete` 表示每个目标已取得提交结果，业务执行终态看每条回执 |
| `POST /pages/{pid}:template`、`POST /pages` | 分别传 `{name}`、`{name,template:{id}}` | 保存及实例化操作页布局与已有报表卡，继续沿用共享、重命名、计划和订阅接口 |

`workshop` 使用当前发布的 `objectType`，可选 `collectionId`、`filters`、`kw`、`objectIds` 或保留来源查询的 `expression`。集合和表达式为两种替代来源。组件顺序由 `widgets` 指定，可选项为 `object_table`、`linked_detail`、`action_bar`、`report_cards`；关联与动作分别用 `relationIds` 与 `actionIds`。参数 `targetParams` 是要逐行填入主键的参数名，其他参数按能力目录声明的类型放在 `params`。单批最多 200 个不同目标。身份、行范围、字段治理与动作版本在执行端重新核对。

对话生成依据已保存的结构化读取或动作目标。新问答优先选取最终答复实际使用的读取，保留可表达的条件与对象编号。旧 SQL 仅在能确定单一对象并完整翻译谓词时转换。有歧义的历史查询会给出原因，不能据此创建扩大范围的操作页。

## 本轮文件清单

路径相对于仓库根目录。部分文件在本轮开始前已有其他工作，本清单仅描述操作页涉及的部分。

| 位置 | 文件 | 用途 |
| --- | --- | --- |
| `backend/migrations/versions/` | 新增 `qa_0094_workshop.py` | 布局、模板及隔离的批次记录 |
| `backend/app/` | `api.py`、`db/models.py` | 注册路由与 ORM |
| `backend/app/modules/qa/` | `models.py`、`schemas.py`、`pages_api.py`、`router.py`、`service.py`、`page_execution.py` | 页面和模板的读写、共享配置投影与报表卡重算 |
| `backend/app/modules/qa/` | 新增 `workshop_config.py`、`workshop_reads.py` | 当前目录与布局校验、主表、关系及局部刷新 |
| `backend/app/modules/qa/` | 新增 `workshop_actions.py`、`workshop_batch.py` | 单行及批量动作、按行回执、重放与对账 |
| `backend/app/modules/qa/` | 新增 `workshop_origin.py`、`workshop_query_source.py`，修改 `discovery_answer.py` | 从轮次或目标提取实际对象范围，记录答复采用的读取 |
| `backend/app/modules/` | `delivery/collections.py`、`qa/explore_api.py`、`qa/goal_reads.py`、`ontology_algebra/compiler.py`、`ontology_algebra/bitemporal.py`、`functions/ontology_sdk.py` | 复用集合、筛选、Traverse 和时间线；主键与字段访问约束 |
| `frontend/src/api/` | `qa.ts`、`qaPages.ts`，新增 `workshopActions.ts` | 页面、工作台与动作回执合同 |
| `frontend/src/pages/qa/` | `MyPages.vue`、`pages/PageDrawer.vue`、`pages/TemplateDrawer.vue`、`pages/UseTemplatePop.vue` | 新建、从报表进入编排、分享和模板实例化 |
| `frontend/src/pages/qa/pages/` | 新增 `WorkshopWorkspace.vue`、`WorkshopEditor.vue`、`WorkshopFilters.vue`、`WorkshopDetail.vue`、`WorkshopActions.vue` | 运行画布、组件编排、筛选、联动详情和批量确认 |
| `frontend/src/pages/qa/components/` | `QaUnifiedWorkbench.vue`、`QaConversation.vue`，新增 `GenerateWorkshop.vue` | 当前任务和问答轮次的生成入口 |
| `backend/tests/` | 新增 `test_workshop_config.py`、`test_qa_workshop_actions.py`、`test_qa_workshop_origin.py` | 配置、范围保留、权限投影与动作回执的回归用例定义 |
| `docs/` | 新增 `26-11-20-workshop-pages.md` | 接口合同、文件清单及待执行的前端验收 |

## 前端验收步骤

前提为验收环境已应用迁移、启用 QA 真实接口，当前用户能创建页面。在已有业务空间选择一套可读取的主对象、至少一条关联关系及可对验收记录执行的动作。下文用订单行和关联流水举例，所有实际名称与字段以该空间的目录为准。

1. **从问答生成。** 在智能助手问“列出跟进状态为待核实的采购订单行，显示主键和订购数量”。记下实际筛选和一条返回主键，点击对应回答下的“生成操作页”。预期直接打开全尺寸主画布。刷新浏览器或从“页面与模板”重新进入，仍是原页面，主表范围仍是原条件。回到原问答再次生成，页面编号相同。
2. **从目标生成。** 另选一个已有明确对象范围且实际推荐或执行过动作的目标，在工作台点击“生成操作页”。核对主对象、范围和动作与原目标一致。打开页面本身不会新建动作运行。
3. **编排与检索。** 点“编排”，选择实际主对象或该类型的已保存集合，添加对象表、关联明细、动作栏，调整组件顺序，保存并打开。使用关键词、类型化筛选、可排序列表头和分页。用一条集合外记录和一条不满足预设筛选的记录作对照，两者均应被排除。勾选可跨页，改变筛选后重新选择。
4. **联动详情。** 点击主表中的目标行。在“属性”“关联对象”“时间线”间切换。核对关联流水的关联键确实指向当前订单行，时间线对应同一主键。连续快速切换两行，前一行的迟到结果不会覆盖后一行。无历史时应为空态。
5. **单行与批量动作。** 从行内快捷动作打开参数框，核对目标主键、必填项、参数类型及枚举。单行确认一次。再勾选两条验收记录，从动作栏执行一次批量操作，逐行记录 `runId` 和终态。未勾选时应无法批量执行。分别使用一个 auto 和一个 confirm 策略动作；若发布策略还有独立审批条件，按原动作中心的真实审批路径完成。
6. **独立回执与局部刷新。** 在已知会触发提交条件失败的记录和可成功记录上执行同一批。确认成功行保留，失败行显示原因。若验收环境已有结果未知的运行，从“去对账”打开原 `runId`，只查询、核对原回执。确认成功或已对账的行在主表、活动详情、时间线和同页已有指标卡上反映变化。对离开原筛选范围的行，核对其从表中移出、勾选不再沿用。断网恢复或刷新后核对原批次，确认没有重复发起相同行。
7. **模板、共享和原报表。** 在页面设置重命名、共享、保存为模板，再从模板库实例化。核对对象、预设筛选、关系、动作和组件顺序，在新页执行只读浏览。切换一个只有读权限的成员，核对行和字段符合其权限、动作禁用。最后打开一张已有报表，检查旧链接、图表、排序、刷新计划、订阅和共享；对已有图表的报表选择“编排为操作页”，把报表卡片与交互组件放在同一画布并保存。

验收记录应保留页面编号、模板编号、原始轮次或目标编号、动作批次及每行的运行编号，按界面区分已提交、待确认、成功、失败与结果未知。

## 2026-11-20 前端实测

在本机采购逾期跟进全流程验收空间，通过 Codex 内置浏览器和真实登录账号完成以下操作。验收开始前，本机从 `ontology_0092_bitemporal_overlay` 迁移到 `qa_0094_workshop`，并重启验收后端。

| 路径 | 前端观察结果 |
| --- | --- |
| 从问答生成 | 分组统计生成 `P001`，显示 5 条订单行。带“跟进状态等于待核实”筛选的问答生成 `P002`，只显示 `PO-202611-005`。同轮再次生成返回 `P002` |
| 从已办结目标生成 | `QT-6eb3cf4325e346c6b84d6923c9ae92d1` 生成 `P004`，主表仅包含目标中的 `PO-202611-002` |
| 编排、搜索、筛选和排序 | 在 `P002` 调整动作栏顺序并保存。在 `P001` 搜索订单行编号和以订购数量等于 80 筛选，均返回一条记录。订购数量升序按 40、50、80、100、200 排列 |
| 关联明细与时间线 | `PO-202611-001` 的关联表返回 4 条属于该行的流水。时间线实见无历史空态，也在状态更新后显示 `ACT-20261120-0003` |
| 批量状态更新 | `PO-202611-002` 和 `PO-202611-004` 同值更新均成功，分别取得 `ACT-20261120-0002`、`ACT-20261120-0003` |
| 动作后刷新、单行执行 | 在 `P002` 将 `PO-202611-005` 暂改为跟进中，`ACT-20261120-0004` 成功后页面自动变为空表。回到 `P001` 用行内快捷动作恢复待核实，`ACT-20261120-0005` 成功；重新进入 `P002` 后该行重新出现 |
| 混合结果与回执恢复 | 批次 `45181809-d1af-46df-a215-20ff78d01709` 使用同一验收备忘编号。第一行成功取得 `ACT-20261120-0006`，第二行因目标身份已存在而失败。刷新仍显示原批次与原运行编号。点击原编号进入动作中心，显示动作执行成功 |
| 模板及旧入口 | `P002` 保存为“Workshop 前端验收模板”，实例化 `P003` 后直接进入画布，仍仅显示 `PO-202611-005`。传统空白报表 `P005` 仍用 `page_id` 打开，手动刷新和仅自己可见的设置均从原界面保存成功 |

本次实际执行使用已发布动作的默认确认策略。独立的 `auto` 策略样本、外部运行结果未知、真实共享成员、跨页勾选，以及带卡存量报表的自动刷新和订阅投递，本次未覆盖。测试记录、模板和一条标记为前端验收的备忘保留供复核。

## 审查修正

- 共享页保留原始查询范围和组件布局。后端读取使用完整落库配置，与查看者权限取交集。配置投影保护受限字段值和固定对象主键。有页面编辑权限的成员可单独保存布局。Workshop 模板实例化后按查看人的权限逐个读取组件。
- 身份预览按被预览人校验共享范围、行权限和字段权限。历史主表和关系优先读取发布时点已捕获的数据。只有写回账本的对象显示已记录行。报表卡可展示同一发布版本、同一权限下留存的快照。每个组件独立显示历史可用性，动作在只读模式禁用。
- “应用”和“保存并打开”会纳入当前填妥的筛选条件。枚举、布尔和对象引用使用类型化选择控件。“我的页面”按启用的操作组件与报表卡计数，主表显示“打开时查询”或“按版本查询”。
- 批量动作逐行保留成功、待确认、失败和结果未知回执。相同目标和参数已有结果未知的运行时，沿用原运行对账，其余目标继续处理。

以上修正尚未在真实前端复验。
