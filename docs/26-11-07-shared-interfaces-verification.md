# 共享属性与对象接口：业务验收记录

日期：2026-11-07。对应[使用与迁移说明](26-11-07-shared-properties-interfaces.md)。

本次完成共享属性目录、对象接口、显式实现映射、统一数据查询、中央通用规则及智能助手接线。新增入口为 **构建 → 本体 → 共享属性与接口**。以下区分真实页面操作、HTTP 结果核对和源码审查，不将试跑等同于自动执行。

## 环境与数据

- 自有无头 Chrome，固定 **2560×1440**；访问前端 `localhost:5280` 和后端 `127.0.0.1:8000`，使用正常 admin 登录。
- 仅在已有合成验收本体 **10：流程可靠性合成验收** 增加定义，跨本体隔离检查读取本体13；没有直连平台库或业务源库取数。
- 沿用两个 MySQL 镜像对象（各3条）和一个 ES 原生对象（4条）。新增2个共享属性、1个接口、1条保留的通用规则。验证数据类型映射，**不代表分数与温度在真实业务上含义等同**。
- 为筛选正向验证，通过正常定义变更接口开启了这三个合成对象相应属性的 `filterable`。没有修改源记录、重新灌库或复制 ES 文档。
- 开发库已应用 `interfaces_0058_contracts` 增量迁移，仅新增两张合同表及其约束/授权。旧本体无需删对象、重建映射或重同步；部署操作见使用说明。
- 仅正常重启 API 加载代码，未启动事件、动作、CDC worker。本体10始终 `workersPaused=true`。

## 实际通过的流程

| 范围 | 实际操作与结果 | 证据 |
|---|---|---|
| 属性与接口新建 | 页面新建数值/字符串共享属性、接口，指定必须映射的属性；刷新后仍存在 | [01](evidence/shared-interfaces/01-create.json) |
| 不同对象实现 | 页面将两种设备对象的 `score/status` 与 ES 对象的 `temperature/state` 映射至同一合同；统一读取10条 | [02](evidence/shared-interfaces/02-mappings-data.json) |
| 条件与真分页 | 页面读数≥40返回5条，清除恢复10条；HTTP按每页2条连续读取5页，组合身份共10个，无丢失/重复 | [04](evidence/shared-interfaces/04-query-pagination.json) |
| 统一身份 | 两种对象都包含编号1，各自保留；没有按裸编号合并或去重 | [02](evidence/shared-interfaces/02-mappings-data.json)、[14](evidence/shared-interfaces/14-closeout.json) |
| 通用规则创建 | 页面创建一条中央条件，生成3条稳定编号的具体对象规则；普通规则页只能回到中央管理 | [03创建](evidence/shared-interfaces/03-common-rules.json)、[07复验](evidence/shared-interfaces/07-concrete-rule-trials.json) |
| 共用规则求值 | 原规则页分别试跑3种实现：阈值40时命中2、2、1条，均无未知值 | [07](evidence/shared-interfaces/07-concrete-rule-trials.json) |
| 修改传播 | 页面阈值改为45、配置定时Cron；3条规则都更新至v2，仅增加一个工作版本。再次页面试跑均命中1条 | [08](evidence/shared-interfaces/08-shared-rule-update.json)、[09](evidence/shared-interfaces/09-updated-rule-trials.json) |
| 成员维护 | 页面移除视图实现，原规则停用、统一记录降为7；重新加入使用原规则编号，恢复10条，规则至v4 | [12](evidence/shared-interfaces/12-implementation-lifecycle.json) |
| 删除闭环 | 页面创建/编辑/删除无引用临时属性与接口，删除后GET为404；临时规则删除后3条生成规则停用，主规则未被无关操作改版 | [11](evidence/shared-interfaces/11-maintenance-delete.json) |
| 历史与隔离 | v16缺少接口时列表为空、详情404；v19有接口但无实现，按该快照返回；本体13访问本体10接口404 | [06](evidence/shared-interfaces/06-history-isolation.json) |
| 拒绝不合法更改 | 被引用属性删除409、带规则接口删除409、类型不匹配422、遗漏必须映射422、旧锁写入409、历史查询POST403、直接修改托管规则409；失败后原定义不变 | [10](evidence/shared-interfaces/10-contract-guards.json) |
| 最后加载复验 | 最后一次API重启后，ES原生规则v4页面试跑：候选4、命中1、未知0；规则/告警列表均200，告警0 | [14](evidence/shared-interfaces/14-closeout.json) |

统一查询沿用每个具体对象的受控绑定、行级过滤、用途授权和字段治理。以上实际操作使用 admin；新机器密钥生命周期、不同受限角色的全组合没有在本轮重做。

## 同一个会话的智能助手验证

真实会话 **S0031**，通过页面发送问题并核对持久化回答和执行依据；没有用历史表格当数据源。模型返回结构化接口意图，服务端对可信上轮计划合并约束并重新查询。

| 轮次 | 操作 | 实际结果 |
|---|---|---|
| T001 | 查看全部实现 | 10条 |
| T002 | 读数≥40 | 5条，保留符合条件的standby/orphan状态，未擅加状态条件 |
| T003 | 下限改45 | 3条 |
| T004 | “这批有多少条” | 3条 |
| T005 | 取消读数条件 | 10条 |
| T006 | 只看ready状态 | 5条 |
| T007 | 继续增加读数<20 | 2条，保留ready条件 |
| T008 | 刷新页面后改读数≤20 | 3条，仍保留ready条件 |
| T009 | 接口成员变更后，显式开始新问题并清空旧筛选 | 当前版本10条 |
| T010 | 当前合同继续筛选读数≥45 | 3条，引用T009为续问来源 |
| T011 | 解释接口属性合同与实现，不查询业务数据 | 返回当前定义及 `interfaces:ReadableAssetVerify` 来源依据 |

详见[前8轮](evidence/shared-interfaces/05-interface-qa.json)、[最后3轮](evidence/shared-interfaces/13-final-qa.json)。定义说明复用现有表格卡片并附 `definition.ids`；脚本最初误断言为单独的 `definition` 卡型，已按真实响应合同更正，没有为此重复请求模型。

## 页面测试发现并修复的问题

1. **ES原生对象导致规则页500**：旧的运行记录行级范围构造把ES逻辑对象当作PostgreSQL表组成子查询。改为按原生来源判断可见引用，保留原权限保护；有限行权限的原生历史回放明确拒绝。修复前请求保留于[失败证据](evidence/shared-interfaces/rule-page-before-native-fix.json)，后续07/09/14均已复验。
2. **ES规则当前数据试跑复用了PostgreSQL表达式**：补齐原生受控读取，移除该路径不支持的隐式ontology列/CAST子查询；逐条校验可持久化的真实对象身份。最终ES试跑返回真实M999命中记录，没有复制源文档。
3. **共享查询投影被组合刷新扩大**：在组合绑定刷新后重新限制为合同需要的属性，再经过治理授权；不会因无关字段不可读导致合同查询失败，也不扩大读取权限。
4. **页面上下文和刷新边界**：接口、本体、用途或版本切换时清空旧筛选/结果并隔离旧响应；应用筛选只发一次读取，对象编号实际显示。定向前端内存检查覆盖这些分支，真实筛选流程另有04记录。
5. **历史快照混读当前定义**：定义GET统一使用同一版本快照，旧版本缺节返回空，不回填当前；整版还原后校验保留合同与还原对象的兼容性。仅做源码复核并留下回归定义，**未实际执行整版回滚**。

另外，收尾脚本曾将告警列表写成不存在的 `/api/dynamic/v1/alerts`，更正为现有 `/api/ontology/v1/alerts` 后200。这是验收脚本路径错误，没有为兼容错误脚本新增路由。

## 截图

共享数据映射与统一结果：

![统一对象数据](evidence/shared-interfaces/02-mapped-data-2560.jpg)

中央规则与三个实现：

![中央规则](evidence/shared-interfaces/15-final-interface-2560.jpg)

智能助手同会话连续修改：

![接口问数](evidence/shared-interfaces/05-interface-qa-2560.jpg)

ES原生实现最终试跑：

![ES试跑](evidence/shared-interfaces/14-final-native-rule-2560.jpg)

## 最终状态与未验证项

- 工作版本 `v2026.11.34`，未产生正式发布；接口版本13，3个实现、2个共享属性、统一数据10条。
- 保留1个中央规则模板，3条当前生成规则v4；另有3条已停用的临时模板生成记录，保留规则历史而非活动触发。临时接口及共享属性已删除。
- 仅进行了指定前端检查、实际页面操作和平台HTTP业务核对；补写的后端回归定义未运行，没有运行后台全量/集成/迁移测试。
- 最后去除“属性”“实现对象”页签的统计数字后，再次实际打开2K页面核对，见[最终页面检查](evidence/shared-interfaces/15-final-ui.json)。
- **未触发真实定时调度、事件投递或外部动作**。本体后台任务一直暂停，不能把“定时配置保存”“当前数据试跑”写成自动执行验收通过。
- 日期非空阈值规则、通知通道、新建每对象动作绑定表单、接口继承、全局排序/复杂OR/其他聚合仍有明确限制，见使用说明。没有声称具备Palantir完整接口能力。
- 未进行生产规模压测、旧Chrome102实机测试或发布回滚操作。前后端继续运行，未打包、提交或推送。
