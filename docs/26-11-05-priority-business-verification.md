# 六项优先能力：实现与前端业务验收

日期：2026-11-05。记录当前工作树的指定业务验收，不代表生产规模或全部故障分支已验收。正常 admin 登录，固定 2560×1440，通过页面操作及页面请求读取结果；没有直接查业务库、平台库或源库，没有运行后台测试、pytest、全量回归、集成或迁移测试。

## 验收范围

使用本体 8「通用能力合成验收」的本地合成 MySQL、原生镜像、纯计算函数和 HTTPS 模拟工单接口，以及本体 9「办公巡检前端验收」的定义。没有修改真实达梦业务数据；原 `auto_ontology` 库未动。历史 UNKNOWN 不重发。

## 已完成的实际操作

| 场景 | 真实结果与依据 |
| --- | --- |
| 保存多步流程 | 页面新建 `fixture_flow_20261105`：有类型输入 → 固定函数 `FN-001/v1.0.0` → 条件分支 → 固定动作。保存、切换、刷新后定义仍在；不同版本的运行保留各自冻结定义。 |
| 分支不满足 | `FLOW-523d436a952f4c2c921a`：输入 10，函数真实输出 20，分支 `matched=false`，动作 `attempts=0/已跳过`，流程成功。函数回执 `FI-12780e342abe4cdd933a7a41ecfc50dc`。 |
| 保持原动作策略 | 第一版输入 22 得到 44 后，手动入口尝试调用仅允许规则发起的工单动作，被 `CALLER_NOT_ALLOWED` 阻止；`FLOW-46ff4bcfdce340ebb6ab` 保持待核查，没有伪造外部失败或自动补偿。没有为测试放宽策略。 |
| 结果传递与重启接续 | 第二版 `FLOW-3e49dd03223044708bdc`：函数 22→44，分支为真，真实参数传给 `ACT-20261105-0017`。刷新及 API/流程 worker 重启后仍是同一个待确认动作；在流程内确认后成功对账，三步均只尝试一次。FI 为 `FI-41933efe099a4d479e4e60be630b94a5`。 |
| 接续 CDC 和自动动作 | 上述 MySQL 写回产生 `CDC-e359d883833ead50a9cdba25e52fefd1bf830f2d67735e58cc406b29032c`，两条选定订阅均成功。R-002 自动执行 `ACT-20261105-0018`，拿到外部回执 `OFFICE-0b2d87a57dbcb3e84a00`，本体后续处理完成。模拟接收端只接受既定类型、参数、工作空间及签名。 |
| 明确目标与参数 | 在包含「设备3、前1个、小于30」等历史问题的 S0008 中，明确要求只恢复设备2的 score=40。对话内确认页展示 OfficeDevice/2、`{"score":40}`，执行 `ACT-20261105-0020` 对账成功，未沿用旧查询目标或阈值。 |
| 显式业务补偿 | `fixture_comp_20261105` / `FLOW-6cc511995dbc4551ac6d`：先将设备2从40写为42（`ACT-20261105-0019` 成功），随后本地纯函数接收端暂不可用，真实函数调用失败并留下 `FI-8ac5d0a855374365a863d7fba161cb20`；流程仅进入预配置的恢复40动作。确认 `ACT-20261105-0021` 后状态为「已补偿」，原写入及原函数失败证据保留，没有重发42分动作。 |
| 统一函数记录与运行血缘 | 函数页实际列出上述三个成功 FI，并关联 FLOW 编号、固定版本、实际耗时；新增规则调用 FI 也能显示。流程运行图实际读取6节点/7关联，包括函数调用、动作及步骤，未解析0处。图上的关联没有被当成成功证明。 |
| AI 修改已有知识 | 本体9 K-001：请求仅在同义词中追加「巡检通过」并保留「检查通过」，预览只产生 synonyms 差异；勾选保存后工作修订14→15，名称、90分定义、适用对象、生效期和负责人保持。页面立即刷新，整页刷新后值仍在。 |
| AI 编辑对话恢复 | 修复编辑会话按基线版本分裂、保存后指针丢失的问题后，整页刷新能恢复原14版用户意图及建议，明确只读，旧建议不能应用到15版；字段标签显示「同义词」。旧版当时未保存的成功回执不补造。 |
| AI 修改已有对象及回执恢复 | 本体9 UiOfficeDevice请求只改描述，预览只有「说明」一项；勾选保存后工作修订15→16，页面立即展示新描述，id/name/phase三个属性及主键、标题仍在。整页刷新再开助手，原要求、建议及真实保存回执都恢复，旧15版建议只读且不能再次保存；未创建另一个对象。 |
| 两个一对多来源 | OfficeDevice 原生镜像主对象，OfficeDeviceView 分两路按 status 独立 count(id) 与 sum(score)，输出 peer_count / peer_score_total。真实问数仍恰好3行：设备1/2均为2、50，设备3为1、45；「合成设备数」仍为3。配置后主镜像持续同步、读取就绪；原捕获代次未重建。 |
| 同一系统多个写动作 | EXT-N01 原有 update_fixture_score/v2 的 score→score 授权保留，新增 change_fixture_name/v1 的 name→target_name、score→score。保存后显示2个授权；切回旧动作仍是原固定版本及原映射，没有重新填写或输出密码。 |
| 自选字段的真实生命周期 | OfficeDevice 生命周期v5实际选择 name，T1由 change_fixture_name 触发，条件score≥30、结果score=42。ACT-20261105-0024将设备2从fixture-device-2变为fixture-device-2-check，取得源事务成功回执1d4641340c58c3c5ca06dbf2d502f490eea8faf7e9918d42b1289139543272e0；近期状态变化显示同一时刻的MySQL CDC、T1和真实name前后值。没有改用固定status字段。 |
| 对话内反向迁移 | S0010明确要求只恢复设备2，确认页真实参数为target_name=fixture-device-2、score=40。ACT-20261105-0026在当前对话内确认并成功对账，外部回执269bcf4c750aa990600e7bb7f77e44110060af143330298b3c7e7cfb0b587e7c，本体后续处理完成。生命周期历史追加MySQL CDC T2，原T1保留；没有跳到执行记录再执行一次。 |
| 非法状态不写源业务行 | ACT-20261105-0027明确请求fixture-invalid-state及score42，源事务返回失败回执bed7f4b48b3ab72eb3b858b769c324678a975f4bfe7e873cdefffcb1ee0d81d4，原因「当前状态变化没有唯一的已授权迁移」。随后S0010真实查询仍为设备1/ready/10、设备2/fixture-device-2/ready/40、设备3/standby/45；没有因失败部分写入42分。随后补齐镜像预检，重复同问在建议阶段就显示具体非法迁移原因及「请根据校验原因调整目标对象或参数，再重新校验」，确认按钮禁用，不再创建/提交新动作。 |
| 事件发起多步流程最终闭环 | R-003从原CDC事件启动FLOW-67730ee7f64547e7bb88/v3，原FN-001/v1.0.0结果22→44和分支为真均保留、各只尝试一次。修正来源接线后，只重试明确未外发的第三步：ACT-20261105-0025旧失败保留在history，新增ACT-20261105-0028。既有每日自动执行5次额度已满，系统按原策略转待确认；在原流程内确认后得到OFFICE-42156373596045cd1b19、外部成功对账，FLOW成功。未放宽策略，不能把这条额度转人工的复验称为本次全自动免确认。 |
| 事件、规则、函数、动作运行图 | API11重载后，同一FLOW实际图为18节点/21关联、未解析0处。在原CDC、投递、规则、FI、步骤及ACT基础上，能点开真实写入EXEC-67cd9146bf3c42a089accf231eecee8b：POST、HTTP200、115毫秒、attempt1；上游ACT28、下游EXT-N02办公工单模拟系统；独立回执节点读取OFFICE-42156373596045cd1b19。旧标准Unknown只读授权已修，历史排队误发记录保留，不改写或重放，也不把历史Unknown当真实外部调用证据。 |
| 排队不冒充真实未知 | API11下从S0010重新建议update_fixture_score/v2、OfficeDevice/2、唯一参数score数字40。在当前对话确认ACT-20261105-0029后源数据库成功，对账回执9b03754f39c341327c89e1d31f3ce2877a293eb0fa3512ec9b13d635a10b3a65，本体后续处理完成。成功事件新增dynamic:bfa744505998760212bfb34c843795b163851bebd22c2a0d32f8a623；刷新未知事件列表，最新仍为11:31:22的ACT28，没有ACT29未知事件。最后12:12在S0010再查全部设备，仍为设备1/name1/ready/10、设备2/fixture-device-2/ready/40、设备3/name3/standby/45，明确无时间、状态或评分过滤。该同值写入不变更基准40；这不等于真实外部超时补发分支已实测。 |
| 事件详情全局摘要刷新 | 原CDC-a55e5dcba305bd7413e0ea8e2c80035533b23257da1d92018f10cb7ffc9d的订阅列表刷新后，抽屉标题和属性同步更新为已生成告警、成功3/待处理0，数据来自重新读取的完整事件DTO；不从分页中的三行推断全局状态。 |
| 人工正确性用例保存/恢复 | 从「问数调优→评测题库→题目→新增用例」保存EQ-05191b90b3fb40d58e88：change_fixture_name、OfficeDevice/2、target_name文本及score数字40；再保存EQ-fb40718bad2b4190948c：fixture_device_count、时间不限、精确过滤score<数字30、无状态过滤。刷新后逐条配置完整恢复，均明确「未运行」；没有点击运行评测、请求评测模型或执行动作。 |

## 本轮发现并修复的实际问题

1. 流程详情刷新后，左侧同一运行仍显示旧状态。统一更新当前页摘要，并阻止迟到列表响应盖回旧状态。
2. 已有动作 DTO 遮蔽参数时，流程的 inputs/result/history 仍可能重复泄漏同值。当前复用原参数/对象可见性，必要时整体遮蔽流程值、定义和来源上下文；权限错误继续传播。
3. 函数权限/版本错误不能被当作业务失败并自动补偿；失败 FI 和重试前的历史结果必须保留。动作成功后的参数投影优先读取真正执行参数。
4. 准备、远程参数计算或源事务锁等待后，工作流有效期可能已经耗尽。HTTP 真正发送前、源事务真正写入前均重新检查；原已提交回执仍可查询。
5. S0008 的阈值替换失败：基准「评分>20、ready、按评分倒序」→「只看前1个」返回设备2/40；「不限制状态」返回设备3/45正确；再问「改成评分小于30」仍错误返回45。已修复可信投影别名未归一时，新条件被旧阈值覆盖的共享根因。重启后在 S0009 用同样四步实际复验，结果依次为设备2/40、设备2/40、设备3/45、设备1/10，阈值替换正确。
6. 快速点击「新建会话」并立即发送时，请求可能仍发往旧会话，新会话随后为空。已在共享 useQaSession 修复创建/加载期间的发送门禁、草稿保留和选择序号隔离；实际新建S0010后首问落在S0010，返回设备1/10、2/40、3/45，整页刷新仍保留同一会话及结果。人工未注入网络延迟，不把这次实操等同所有竞态矩阵通过。
7. 新增源动作授权会覆盖同系统旧动作授权。共享save现按相同来源/对象/主键/写账号/回执身份合并，修改身份拒绝并保留原配置；同账号凭据轮换仍可维护。新旧动作的独立映射已按上一表实操保存并核对。
8. ACT-20261105-0022首次执行name迁移时在target_lookup出现TypeError，源事务未提交。根因为SQLAlchemy列名集合返回list，set≤list不可比较；已改为issubset并复核同文件比较。第二次ACT-20261105-0023明确被源列UPDATE权限拒绝，事务仍回滚。仅给loopback合成容器rengu_writer追加office_demo.office_device.name列的UPDATE权限后，ACT-20261105-0024同参数真实成功。平台没有自动授予源权限，没有直接查业务行，未对真实源提权。
9. CDC后台刷新绑定版本可能让问数在await后同步读取注册表变成空，引发_sample_lines的office_device KeyError。现将事务内稳定元数据快照与异步新鲜度重载分开；采样/计数读取前重新核对实际受控表、字段和投影，撤销后明确拒绝，不落回物理表。重载后在S0010同类完整字段查询成功，返回设备2/name-check/ready/42及另外两行；随后对话内恢复动作也成功。未把这两次实操扩大为所有并发撤权场景已验收。
10. 多来源对象的事件授权入口没有带入真实订阅身份，组合默认WHERE FALSE，误报EVENT_OBJECT_NOT_SYNCED。已在正常投递和异常列表入口按真实身份编译并校验主/补来源权限；未放宽同步或授权判断。真实事件CDC-a55e5dcba305bd7413e0ea8e2c80035533b23257da1d92018f10cb7ffc9d保留原eventId和快照，正常预检恢复后三条订阅均处理：R-001命中、R-002未命中、R-003命中，各一次实际尝试。没有重造或重放事件。
11. R-003已启动FLOW-67730ee7f64547e7bb88/v3，FN-001真实22→44（FI-b96115fd99364688a5646ba98eb7d2b1）、条件分支为真；第三步ACT-20261105-0025被原单动作规则来源守卫明确拦住。现以真实FLOW/Step外键、冻结计划/参数、原Hit/Alert/Event及当前规则绑定核验来源，保留传统单动作守卫；按上一表仅重试第三步后成功，不重放事件或重跑函数。
12. 普通动作重提可能把FLOW步骤复制成独立动作，绕过原流程期限并与步骤重试重复。现按当前及history保留的真实步骤关联阻止普通重提，页面can也禁用；必须回原流程处置。权限/版本前置拒绝会保持blocked_access，不误判业务失败并自动补偿。
13. 安全过期的FLOW原来没有补偿入口。现仅当全部保留动作都已知终态、没有queued/claimed/unknown/待对账或独立重提，且存在已成功并配置补偿的步骤时，开放显式补偿；保留原期限和历史。仅静态与纯前端门禁检查通过，真实过期补偿未实测。
14. 血缘复核暴露排队阶段误发ActionOutcomeUnknown：旧dynamic提交器对QUEUED也发未知事件，而真正派发后的UNKNOWN反而沿用此前事件。现QUEUED只建派发/对账记录，真实UNKNOWN先保留实际尝试事实及稳定事件身份、原发生时刻、标准事件schema/订阅合同摘要，再由既有outbox接续。补发只发原事件，不重发业务请求；合同变化或缺失转待核查。ACT29已实测不再误发排队Unknown；真实外部超时及事件补发故障新分支仅静态检查，新增后台回归定义未运行，不能称已通过。
15. 投递列表刷新原来不刷新父抽屉事件摘要，导致子项完成而标题仍待投递。现复用同一事件缓存重读完整DTO，并限制本体/事件切换与卸载后的迟到响应；已用上述原事件刷新实测标题和属性同步。

## 受控故障与恢复

在确认既有评分40的 CDC 已两条订阅成功后，只暂停本体8的两条选定事件消费者和 loopback:8769 纯函数接收端，制造上面的纯计算故障。补偿完成后已恢复纯函数接收端和两条消费者，保留原游标边界；未恢复其他本体的消费者，未重放旧 UNKNOWN。

## 升级与未验收边界

开发机已实际应用 `automation_0054_persistent_flows`、`functions_0055_invocation` 和 `data_0056_mirror_composition`，新增运行表及独立组合配置版本，没有清空旧记录。另一台电脑按[保留数据升级说明](26-11-05-priority-upgrade-ai-guide.md)执行自己的增量升级。

多来源组合、生命周期 guard/effect 的不同写入口、十类 AI 修改路径都有实现与静态检查，但不能以以上指定合成链路推断所有组合都已实操。生产规模、真实达梦当前重连、源提交瞬间宕机、所有权限撤销、真实过期补偿及新真实未知事件恢复边界仍需指定场景验证；没有声称后台测试通过。API11仅重载本机API与本体8既有选定流程/事件/动作消费者，未启动其他本体任务，未重放历史事件；前端5280、后台8000及合成接收端保持运行。

## 证据

![重启后原流程接续成功](evidence/priority-upgrade/workflow-resumed-success-2k.png)

![CDC 规则自动工单外部回执](evidence/priority-upgrade/workflow-cdc-auto-ticket-2k.png)

![函数失败后显式业务补偿](evidence/priority-upgrade/workflow-compensated-2k.png)

![AI 已有定义修改及刷新恢复保护](evidence/priority-upgrade/ai-existing-edit-restored-2k.png)

![多轮阈值替换真实复验](evidence/priority-upgrade/qa-threshold-replacement-fixed-2k.png)

![两个一对多来源仍保持三个对象](evidence/priority-upgrade/mirror-two-many-composition-2k.png)

![新增动作后原固定版本及映射仍保留](evidence/priority-upgrade/source-multiple-action-grants-2k.png)

![自选name字段的真实CDC迁移历史](evidence/priority-upgrade/lifecycle-name-cdc-history-2k.png)

![原事件正常恢复三条订阅](evidence/priority-upgrade/three-event-subscriptions-restored-2k.png)

![对话内恢复name状态及评分](evidence/priority-upgrade/qa-inline-name-restored-2k.png)

![AI只改对象描述并恢复真实保存回执](evidence/priority-upgrade/ai-object-description-persisted-2k.png)

![非法迁移在源事务入口明确拒绝](evidence/priority-upgrade/lifecycle-invalid-source-denied-2k.png)

![原事件流程只重试第三步后取得外部成功回执](evidence/priority-upgrade/event-flow-retried-success-2k.png)

![动作目标及完整类型参数刷新保持](evidence/priority-upgrade/evaluation-expected-action-restored-2k.png)

![不限时间及精确数值过滤刷新保持](evidence/priority-upgrade/evaluation-expected-filter-restored-2k.png)

![实际外部调用、安全元数据和上下游依据](evidence/priority-upgrade/runtime-external-call-2k.png)

![对话内同值写回成功且未误发未知](evidence/priority-upgrade/qa-inline-score-no-unknown-2k.png)

![刷新后未知列表没有新排队动作](evidence/priority-upgrade/queue-not-unknown-2k.png)

![投递刷新后完整事件摘要同步](evidence/priority-upgrade/event-summary-refreshed-2k.png)

![最后从问数核对三条设备与原基准](evidence/priority-upgrade/final-device-baseline-2k.png)
