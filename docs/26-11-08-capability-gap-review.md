# 当前能力缺口复核

2026年11月9日接续更新已完成八项指定流程验证。跨模块构建、评测、固定输入指标和交付主体的最新状态见[八项复核与升级](26-11-09-eight-capabilities-verification.md)，本文下方为此前基线，不能据此判定新版仍缺上述主体。

复核日期为2026年11月8日。依据当前未提交工作树、调用链和真实验收记录。先进行只读差距核查，随后按用户指定优先修复下述四项，并在固定2560×1440浏览器中开展业务实操。未运行后台测试或全量回归。

## 本轮四项优先修复

| 范围 | 当前结果 | 实际证据与边界 |
| --- | --- | --- |
| 事件规则指标 | 已接通共享指标绑定、固定版本、事件时间桶、上期值和周环比；legacy业务编码归一到授权真实主键 | 独立本体实际触发20/10/1并送达通知；最终回放9个可求值、2个缺基线。历史读取仍为当前授权来源 |
| AI概念错配 | 多源问数新增独立概念证明和最终字段校验，错误概念不能自动换成近似字段 | 原ES评分题明确澄清；温度、聚合、精确两列投影、三轮续问与刷新已实操。单源query.sql同类守卫尚未扩展 |
| 规则通知 | 新增可配置收件人的真实站内通道、回执、已读和幂等去重，并校验全部实际来源权限 | 事件通知、冷却去重及问数确认手动运行均通过。新R3的3个命中有真实来源血缘；旧R2缺证明的历史命中保守隐藏 |
| 当前版本加载 | 当前工作版本和正式版本各LIMIT 1，元数据查询排除完整快照和凭据列 | 当前版本本机请求17/15/14毫秒，列表、详情及完整快照兼容通过。未做生产历史规模压测 |

修复、使用、增量迁移、实际截图与未覆盖矩阵见[四项优先修复与实际验证](26-11-08-priority-four-fixes.md)。此前“事件指标不能执行、通知通道缺失、ES评分负例未通过、当前版本全量加载正式快照”的结论属于修复前基线。

收尾并行复验捕获的API主池争用也已补修。API内函数控制轮并发降为2，独立worker保留8，真实问数期间6个通知/版本请求全部200；较大积压处理吞吐及生产持续负载仍需验收。

再次收尾复核补修跨月下一版本号，以及历史通知回执与保存投递结果的当前来源可见性。已有旧月本体HTTP编号已复验，正常回执、四轮会话和规则记录恢复通过；属性权限限制样本在既有治理守卫处403，新增细粒度行范围分支仍仅有静态复核和未运行回归定义。详情见上述验收文档的二次收尾记录。

## 尚未满足的功能范围

| 能力 | 当前已具备 | 仍缺少或受限的范围 | 证据 |
| --- | --- | --- | --- |
| 规则通知权限证明 | 定时/事件通知真实通道和来源权限校验 | sourceRead v1缺贡献行及列集证明，部分授权用户的历史聚合保守隐藏；全部限制账号与并发撤权组合未实操 | [本轮通知合同](26-11-08-priority-four-fixes.md) |
| AI跨模块构建 | 十类单模块草稿、已有定义定向编辑及版本核对 | 单次仍为一个target/draft，缺对象→关系→指标→动作的依赖计划、逐步应用和中断恢复，缺生命周期target | [生成输入](../backend/app/modules/auto_ontology/assistant.py#L37)、[草稿合同](../backend/app/modules/auto_ontology/assistant_contracts.py#L7)、[建议应用](../frontend/src/components/BuildAssistant.vue#L365) |
| AI已有定义完整编辑 | 对象、知识、函数等定向字段修改 | 允许编辑的是字段子集。动作参数/执行配置/策略、事件载荷/订阅、函数运行方式/远程合同等尚未形成同等AI编辑闭环 | [字段白名单](../backend/app/modules/auto_ontology/assistant_contracts.py#L75) |
| 可重复的多轮问数评测 | 题目、期望计划、运行记录及单轮评分 | 多轮scenario仅保存并返回不可判定，缺真实多轮执行器。排序及复杂SQL评分仍有限制，缺模型/题集比较和变更质量门槛 | [场景跳过](../backend/app/modules/qa/eval/job.py#L186)、[评分边界](../backend/app/modules/qa/eval/scoring.py#L182)、[正式发布校验](../backend/app/modules/versioning/service.py#L260) |
| 复杂关系指标 | 显式关系明细计划、防扇出计数、分组、窗口和固定定义版本 | ES原生关系JOIN、配置式本地Bound混合远程来源、直接多对多及自关系尚受限 | [来源限制](../backend/app/modules/static/metric_relation.py#L254)、[最新验收边界](26-11-07-complex-metrics-verification.md#L75) |
| 历史业务重放 | 使用旧指标定义和固定执行合同查询 | 执行仍读取当前授权数据，不能还原过去业务数据库状态、任意时点库存或被修改删除的旧行 | [dataMode为current](../backend/app/modules/static/metric_execution_contract.py#L148)、[历史口径合同](26-11-07-complex-metrics.md#L237) |
| 共享属性与对象接口 | CRUD、显式属性映射、跨类型读取和通用规则 | 接口问数以明细/计数及AND条件为主，缺全局排序、复杂OR和其他聚合。日期规则、接口继承及动作绑定仍有范围限制 | [查询合同](../backend/app/modules/qa/interface_intent.py#L22)、[规则阈值](../backend/app/modules/interfaces/rules.py#L114)、[验收边界](26-11-07-shared-interfaces-verification.md#L82) |
| 跨源一致性及规模 | 本地表/镜像共用事务快照，MySQL镜像与ES多步查询 | ES等物理来源提供独立观察，缺统一跨源提交快照。多源完整中间集超过10000行会拒绝 | [一致性声明](../backend/app/modules/data/external_mirror.py#L210)、[中间集上限](../backend/app/modules/qa/federated_query.py#L335) |
| 达梦完整变更捕获 | v2逐变更授权列前后值、升级计划 | LOB、二进制、自定义类型及超出支持精度的字段受限。旧v1不能补造此前完整历史 | [字段类型保护](../backend/app/modules/data/dm_cdc_source.py#L104)、[升级边界](26-11-07-dm-row-image-capture.md#L69) |
| 可复用对象集合 | 对象查询及展示视图 | 缺持久化结构化集合、集合CRUD，以及规则/动作引用同一集合的合同 | [现有视图模型](../backend/app/modules/static/models.py#L257)、[路线图QUERY-01](palantir-gap-development-plan.md#L193) |
| 分支和依赖包交付 | 完整发布快照、历史查看及受限回滚 | 缺隔离分支、任意版本比较、冲突合并，以及依赖闭包包导出/导入、目标绑定预检和非覆盖安装 | [现有版本入口](../backend/app/modules/versioning/router.py#L22)、[回滚限制](../backend/app/modules/versioning/service.py#L294)、[交付计划](palantir-gap-development-plan.md#L199) |
| 类型化SDK与应用平台 | 能力目录、机器API、MCP及独立聊天挂件 | 缺按本体生成的类型化对象/动作/事件客户端，缺通用应用注册和查询/动作组件交付合同。公开挂件目前提供问答、澄清和图表 | [能力目录](../backend/app/modules/static/capabilities.py)、[公开入口](../backend/app/modules/agent/router.py)、[挂件范围](26-11-02-agent-widget.md#L30) |
| 主动运维告警 | 持久心跳、分钟历史、延迟/连接池/队列查看及安全壳恢复 | 未见运维阈值策略、告警订阅和外部监控导出入口。CPU/内存/IO硬隔离仍需部署层配置，原生队列及外部源驱动不在现有SQLAlchemy计时范围 | [观测实现](../backend/app/jobs/observability.py)、[运维入口](../backend/app/modules/admin/operations.py)、[部署口径](26-11-07-operations-isolation.md#L65) |

## 已实现但验收尚未闭合

| 范围 | 已有实际证据 | 仍缺的验证 |
| --- | --- | --- |
| 独立规则与QA页面worker | 两个入口、监控、真实分页、API重启历史和人工恢复0条 | 两个新worker实际并行消费、真实孤儿回收、锁竞争、断连/池耗尽恢复和积压追平。[运维验收](26-11-07-operations-isolation-verification.md) |
| 持久函数任务 | 70秒任务、API重启、取消、原任务恢复和结果接MySQL动作 | 租约/接收器归属等收尾故障分支缺定向运行复验，正式算法服务和GPU任务未验。此后已有API重启记录，不能沿用旧报告断言修补一直未加载。[函数验收](26-11-07-function-jobs-verification.md)、[后续API重启](26-11-07-operations-isolation-verification.md) |
| HTTP生命周期与UNKNOWN | 六条受控接收端动作，另有真实超时后原回执恢复 | 正式第三方原子比较、业务事务、强ETag及持久幂等回执。outbox持久化失败、合同变化及源提交瞬间故障仍缺证据。[生命周期验收](26-11-07-source-lifecycle-verification.md)、[UNKNOWN验收](26-11-06-unknown-and-event-recovery.md#L86) |
| 达梦v2及DM＋ES | 达梦真实连接、五个对象v2计划预览，MySQL镜像→视图→ES已有成功实操 | v2实际安装、源增删改/回滚/连续变更、ACK崩溃恢复及DM＋ES同等实操。较早的连接失败记录已被后续成功连接记录更新。[来源验收](26-11-07-source-lifecycle-verification.md#L92)、[多源验收](26-11-07-es-multisource-verification.md) |
| 治理及血缘 | 一跳范围变化、对象撤权、密钥吊销、历史隐藏、CSV撤权和来源观察 | 四跳、多角色、多用途及在途并发撤权，正式外发与全部CDC水位故障组合。ES历史规则回放在受限行权限下仍受保护性限制。[治理验收](26-11-07-governance-source-read-verification.md#L106)、[规则回放守卫](../backend/app/modules/dynamic/rule_runtime.py#L568) |
| AI构建与公开助手 | 单模块编辑和登录会话87轮记忆已有指定实操 | 十类完整编辑保存矩阵、匿名入口更新后的记忆/治理/隔离真实矩阵。公开助手历史读取已有当前授权投影。[构建进度](palantir-gap-development-plan.md#priority-current)、[公开投影](../backend/app/modules/agent/service.py#L206) |

## 接续顺序

1. 本轮四项已完成指定业务场景验证，先按本轮部署说明升级并复核目标本体。
2. 继续补独立worker受控并行、后台连接预算与故障恢复实操。
3. 扩展单源概念核验及历史来源的贡献行/列集证明。
4. 补多轮评测执行器、复杂结果评分和变更评估入口。
5. 再推进AI跨模块构建及完整定义编辑、接口/指标范围扩展、对象集合、分支/依赖包和类型化客户端。

ERP连接器、Kafka通道和真实预测模型沿用此前后置安排。本轮只新增合成验收记录，已有业务记录保留；本轮专用事件worker已停止，验收本体后台任务已暂停。
