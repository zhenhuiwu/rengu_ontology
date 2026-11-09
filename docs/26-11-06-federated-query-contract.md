# 按本体导航的多来源问数实施合同

本轮直接实施，不设置金额或token预算。复用现有模型客户端、受控SQL网关和ES原生适配器，不复制ES全量文档。保留查询超时、数据量完整性检查及防循环机制，防止请求挂死或将截断结果冒充完整结果。

## 文件归属

- catalog：`qa/federated_catalog.py`，C1（es_connector）；只读目录、属性映射、关系、来源签名。
- executor：`qa/federated_query.py`、必要的`data/elasticsearch_native.py`扩展，C2（es_mirror）；执行、关联、最新记录和精确计算。
- planner：`qa/federated_agent.py`、`qa/chain.py`最少接线，C3（es_frontend）；模型规划/补查/修正、SSE和结果合同。
- root：上下文持久化/恢复、前端来源与步骤呈现、真实业务验收、文档。其他文件先发root协调。
- 各自可新增同名定向test定义；不运行任何后台测试、导入、编译或全量检查。

## 目录合同

`await federated_catalog.build_catalog(session, user, request=None)`返回：

```text
{version:1, fingerprint, objects:{code:{id,name,table,kind,source,fields:{physicalColumn:{api,name,type,pk,title}}}},
 relations:{code:{id,name,from,to,fromField,toField,cardinality,nullable}}, paths:[...]}
```

字段字典键为受控物理列（含ES稳定编码），api另存，避免SQL投影别名造成关联歧义。只纳入当前本体可见、公开且授权的属性；只纳入已发布、两端可用、关联键允许明文读取/过滤的直接等值关系。导航键限两端声明一致的文本、枚举或整数；数组、变换字段、任意SQL关系、via及歧义不作为导航依据。路径当前可为空，不猜关联，也不依赖会跳过ES端点的旧SQL关系路径。

source只含类型、对象名称、对象/连接/索引标识和同步信息，不含主机、账号或凭据。fingerprint包括稳定连接身份、来源绑定、关系/属性和权限运行时信息；连接测试、正常同步水位及健康状态不改变稳定指纹。镜像状态另批量重读，缺失状态或未完整同步、未对齐删除时拒绝完整联查，不能沿用旧的“完整”标记。

## 单轮执行器

`Executor(session, conn, user, catalog, on_status=None)`，实例只在一个HTTP请求内存在。

- `await query(command)` -> 摘要，原始行只存在服务端实例。
- `await validate_catalog()` -> 重新验证目录和权限，更新动态来源状态；已读镜像变为不完整时拒绝继续组合。
- `finish(command)` -> `{keys, rows, dataSources, execution, plan}`，或明确不可完整计算。
- `summaries()` -> 已执行步骤、列、真实行数、是否完整、来源，少量安全样例，供模型决定补查；不得把样例当完整结果。

query command：

```json
{"id":"base","object":"Device","sql":"SELECT device_id, name FROM device WHERE region = 'A区'",
 "navigation":null,"latest":null}
```

`navigation:{fromStep,relationId}`可选；服务端从前序完整真实结果沿关系方向提取键，向当前单源查询注入IN。模型不得填写查找键、来源地址或join表达式。每步只读一个已登记对象：本地PG或已完整同步的关系型受控镜像走SQL网关，ES走原生适配器；服务端只组合本轮所需结果，不全量复制ES。实际关联键必须保持声明的文本/整数类型，不自动把数字和字符串互转。

投影只允许有唯一名称的真实授权列，不允许本步骤聚合/JOIN/CTE/子查询、星号投影或源端LIMIT/OFFSET/FETCH；聚合与用户TopN由finish对完整中间结果执行。where与排序走现有SQL guard，保留逐源行级范围、用途及字段明文权限。SQL出现未知列/表失败，不擅自扩大范围。

`latest:{key,time}`可选，必须从真实字段选择。每个key取最大非空time的记录。只有用户明确给出同时间排序依据时，模型才可在read SQL的ORDER BY中加入该真实字段；服务端先按time降序，再按这些依据选择。没有依据或依据仍并列时返回歧义失败，不默加主键、`_id`或其他字段。ES下推composite分组与top_hits（每组取前2检测并列），且必须先按导航键限定，不下载全部历史；PG在确认完整的有界明细内计算。过滤先于latest；需要“最新状态再筛选”应在finish过滤。

同一规范查询（含导航实际键、版本）只执行一次；重复命令只在本轮复用已有结果，复用前仍验证目录。一次源读取、导航键集或展开后的关联明细超过10000时明确失败，不截断后继续聚合。用户TopN仅放在finish.limit，不能以源端限制代替完整结果。

finish command：

```json
{"baseStep":"base","attachments":[{"step":"situation","relationId":"L-001","kind":"left"}],
 "fields":[{"step":"base","field":"name","label":"设备名称"},{"step":"situation","field":"state","label":"最新态势"}],
 "filters":[],"groupBy":[],"aggregates":[],"order":[],"limit":null}
```

attachments仅从已纳入的步骤沿目录中的关系加入新步骤，字段由关系解析，不猜键。kind为left/inner；left保留缺少关联记录的主体，以NULL表示缺失。1:N展开为明细，基数违约或重复身份拒绝；COUNT/SUM/AVG不能因关联展开而重复计算主体，主体去重计数须明确countDistinct主键。没有附件可直接输出单步。

field引用均为`{step,field}`；filters比较符eq/ne/gt/ge/lt/le/in/notIn/isNull/notNull；groupBy为带label的field引用；aggregates为`{op:count|countDistinct|sum|avg|min|max,step,field,label}`。count(*)使用field:null且仅用于baseStep；子对象计数必须指定真实主键或countDistinct，不能把left缺失行计为子对象。order为`{label,direction:asc|desc}`，limit为用户明确数量。

服务端先在完整中间结果上计算，再应用最终TopN，最后最多展示200行，返回truncated与完整计算后的行数，不将展示上限冒充总量。数值使用Decimal，按实际有效位/指数动态设置运算精度，超出可安全计算范围明确失败；不允许模型提交自算结果。

## 模型编排

主模型可输出唯一意图`{"queryPlan":{"steps":[queryCommand...],"finish":finishCommand|null,"context":{"mode":"new|continue","sourceTurnId":null|string}}}`。

仅在需求跨原生来源/索引、需逐步导航时使用。初始生成包含明确计划；每次补查必须说明缺少什么，沿目录真实关系选择下一步。已有摘要/查询签名作为已完成事项，禁止重复。计划可以一次包含多个依赖步骤，按依赖顺序执行；执行器不并发共享AsyncSession。

需要补查时，复用现有模型客户端的可选`generate_json(messages)`及JSON响应模式（供应商无关，支持Ollama），返回新增steps和finish；未提供此方法的客户端兼容原`generate_sql`。客户端保证格式指令完整，仅在供应商明确拒绝JSON响应参数时降级；普通400、鉴权、限流或网络错误不被吞掉。没有新增信息的同一查询/修正不再重试；未知关系/字段给具体澄清。整轮最多12次实际受控读取，主查询与空结果候选探测共用此计数；另有最多2次无进展修正和180秒整轮超时。这些是技术故障、完整性与防循环护栏，不是金额或token费用预算。

成功但0行的读取可触发最多两个原SQL文本等值字段的受控候选查询。候选仅来自当前角色/用途可见的同一对象域，按字面量ILIKE读取至多51个分组值、提供前50个及complete标记；它不是已满足其余业务条件或导航范围的事实。代码不自动将“A”改为“A区”，模型须核对用户原文与真实证据，保留其余条件后用新步骤重读；无可靠对应则澄清，不反复扩大范围。

结果使用已有table卡，`canPin:false`；`queryExecution`保存规范计划、目录fingerprint、步骤来源/行数/耗时和最终组合，不保存可在未来复用的旧键集合。每轮重新读数据；跨源没有全局事务快照，返回各来源读取时间。可部分失败时整项明确失败，不显示半截结果当完整成功。

本轮不支持把工作台已选择的scope/caliber自动叠加到多来源计划；用户须在不限范围的会话中明确写出完整条件。多来源结果暂不支持固定到问数页面。

## 续问

多步骤计划不伪装单条SQL。保存于sem_plan独立queryExecution，使用现有会话/用户/本体/发布/运行时边界。恢复给模型的只是先前计划、原问题和sourceTurnId，不是旧结果行。continue必须引用可信前轮，并按用户本轮明确变化返回完整计划；保留其他条件。新计划执行前重新验证目录fingerprint；变化时要求重新规划，不能重放旧键。

可信多源任务不能通过裸SQL、无上下文的metric或普通continue-query绕过来源声明；明确声明new且sourceTurnId:null的完整单源query仍可开始新任务。补查澄清保留已验证的new/continue，继续任务绑定原可信source，新任务不借用旧source。pending仅保存原问题、选项、受信来源及稳定目录签名；同签名的镜像正常换扫描不会丢失待澄清问题，但所有身份/会话/版本/范围/任务重置边界继续有效，旧SQL的runtime恢复路径不放宽。

`GET /api/qa/v1/turns/{tid}/query-execution`提供本人轮次的只读执行说明：对象、真实查询条件、导航关系、latest、最终过滤条件和步骤读取信息。它不重新执行、不修改计划、不公开完整SQL、服务器注入的键集合或连接凭据；请求须显式携带 `X-Ontology-Id`，当前本体、归属用户、发布版本或目录签名不符时拒绝读取旧说明。

本功能复用现有sem_plan等存储，无需新增平台表迁移；首次启用ES类型的部署仍须先完成ES数据源原有迁移。

## 验收

当前已通过真实PG+ES路径的前端/平台HTTP联查，包含基础信息与ES最新记录的服务端left组合。DM/MySQL受控镜像复用同一路径完成静态接线，尚未单独进行真实跨源验收；不据此声称所有关系型引擎或全项目已经验收。

已按真实2K前端、同一会话验收SQL基础信息→ES详情按键联查→每对象最新记录→双侧条件→关联缺失→统计防重复→条件续问→刷新恢复；合成ES修改后查询反映新结果，零行候选补查与两类澄清续接也已实测。逐项记录、截图、修复前失败及未实测边界见 [实际验收](26-11-06-federated-query-verification.md)。未知关系/越权字段、重复身份和超量截断保护仍以代码复核为主，不声称所有故障场景均已实操。验收通过普通HTTP API/MCP和浏览器，不直查业务/平台/源数据库，不执行未知动作，不跑后台测试，不新增生产可用任意建表/灌数后门。
