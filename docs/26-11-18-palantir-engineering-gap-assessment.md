# 仁谷与 Palantir 的工程化差距

2026-11-18 · 面向平台负责人 · 基于当前工作树、仓库历史验收记录及 Palantir 公开产品文档。仓库基线为 `main@4ac6c42`，包含当时已有的未提交实现。本轮只做静态调研。

## 判断

**仁谷已经有支撑 AI 办事的本体内核。下一笔工程投入，建议用于证明这套内核能在新的业务系统上重复交付。** 11 月 15 日的维修验收走过建单、指派、人工退回、同单返修、关闭和独立核验。另一次异步任务在消费者重启后沿原作业完成，接收方计数为一次提交、一次计算。这些记录比功能清单更能说明工程基础。维修原始记录也写明，关单调用的是办公专用工具 `office_operation`。11 月 17 日切换到按已发布定义发现能力的新通用合同后，还需要一条同等强度的跨业务证据。[维修原始记录](evidence/ontology-closeout-20261115/two-account-goal-complete.json) · [异步执行计数](evidence/ontology-closeout-20261115/async-receiver-counters.json) · [历史验收范围](26-11-15-capability-goal-loop-closeout.md) · [通用合同改造记录](26-11-17-generic-ontology-boundary.md)

Palantir 值得借鉴的地方，可以用三个问题衡量。工程师改完来源后，能否预览它对函数和业务对象的实际影响？模型换版后，能否指出哪件具体业务退步了？另一支团队拿到同一套成果后，能否替换现场输入并运行？AI FDE、AIP Evals 和 Marketplace 分别有对应机制。仁谷可以保留现有所有者模式，沿用工作空间隔离、机器凭据范围和具体动作授权，把研发预算优先给这三个问题。[AI FDE](https://www.palantir.com/docs/foundry/ai-fde/overview) · [AIP Evals 运行比较](https://www.palantir.com/docs/foundry/aip-evals/run-suite) · [Marketplace 安装](https://www.palantir.com/docs/foundry/marketplace/install-product) · [仁谷所有者模型](26-11-17-owner-default-access.md)

## 六项差距及完成条件

| 优先级 | 对照与本地证据 | 建议交付及验收口径 |
| --- | --- | --- |
| P0 · 同一对象在同步后是否还是正确的 | Foundry 明确规定用户编辑与来源更新冲突时何者生效。仁谷已有对象主键、来源基数、属性冲突策略、同步状态与水位。具体风险在可编辑镜像：全量扫描会识别用户覆盖字段，达梦和 MySQL 的增量处理则有直接替换整行的路径。若同一对象启用“用户编辑优先”和增量同步，来源更新可能盖掉已确认的编辑。此为代码推断，现场发生情况未知。[Foundry 编辑合并规则](https://www.palantir.com/docs/foundry/object-edits/how-edits-applied) · [本地编辑](../backend/app/modules/integration/action_edits.py) · [全量镜像](../backend/app/modules/data/external_mirror.py) · [增量处理](../backend/app/modules/data/external_cdc.py) | 先对齐同一策略在全量、增量和重建后的结果。验收用同一主键，人工改状态、源系统改另一字段，核对两项都正确，再核对同字段冲突、删除及恢复后的可见性。业务目标沿用已有完整性和新鲜度判定，记录能证明结果的来源及时间。[组合来源](../backend/app/modules/data/object_composition.py) · [绑定健康](../backend/app/modules/data/binding_health.py) · [目标验收](../backend/app/modules/qa/goal_acceptance.py) |
| P0 · 构建完成后能否答回原问题 | AI FDE 可预览转换和函数，并根据反馈继续工作。仁谷已保存原问题、所需字段和任务编号。构建验证重新读定义，显式读数时按主键抽一条；对象检查调用未带入交接记录里原问题要求的字段。前端“返回原问题”跳到会话或任务，没有在该操作中重算原题。[AI FDE 验证能力](https://www.palantir.com/docs/foundry/ai-fde/overview) · [交接记录](../backend/app/modules/auto_ontology/handoff.py) · [构建验证](../backend/app/modules/auto_ontology/build_plans.py) · [返回入口](../frontend/src/components/BuildAssistant.vue) | 复用已有交接、关系读取、指标和目标验收服务。缺少“应到日期”时，补齐后用原时间、字段和对象范围重算“逾期未收货”；给出名单、合法空结果或仍缺的证据。验收时切走页面再返回，用户应能看到原问题的结果，已有动作继续用原回执。 |
| P0 · 模型换版能否识别业务退步 | AIP Evals 支持固定用例、多次运行、逐例比较。仁谷已有多轮问数评测、类型化动作参数、版本快照和正式发布门槛。现有动作评分核对建议卡片及其参数，目标运行时则另有独立业务验收。这两处的证据可以接起来。[AIP Evals](https://www.palantir.com/docs/foundry/aip-evals/run-suite) · [仁谷评测合同](../backend/app/modules/qa/eval/README.md) · [门槛与跨空间历史验收](26-11-09-eight-capabilities-verification.md) · [业务验收器](../backend/app/modules/qa/goal_acceptance.py) | 将已知输入、预期对象、允许的操作、预期终态或应停止的原因放进同一组用例。在隔离业务环境覆盖正确执行、缺字段、空集、过期数据、重复消息和外部回执未知。按例比较新旧版本的结果、误报达成数、重复写入数及模型调用数。未知时停止并对账也可以是一项正确结果。 |
| P1 · 两个系统的数据能否整理成可信的业务对象 | Foundry 的 Pipeline Builder 将上游转换、输出预览和质量检查接在一起。仁谷的导入能检查主键、提示文本日期等问题，组合来源能约束关联基数；对需要清洗的跨系统原始数据，现有方案也依赖上游准备好的受控数据。缺口会在两系统编码不同、单位不同或有冲销记录时显现。[Pipeline Builder](https://www.palantir.com/docs/foundry/pipeline-builder) · [输出数据质量要求](https://www.palantir.com/docs/foundry/pipeline-builder/dataexpectations-overview) · [仁谷导入](../backend/app/modules/data/ontology_import.py) · [组合来源合同](26-11-05-object-composition.md) | 先支持试点需要的一条转换。比如用业务确认的映射把收货流水归到订单行，记录单位换算、冲销及无法匹配的记录。可以复用现场已有转换作业或受控视图，在本体保存来源、版本和异常数。用两笔部分收货、一笔冲销和一笔未匹配记录核对总量，再决定是否需要自建管道编辑器。 |
| P1 · 一个业务方案能否搬到第二个现场 | Marketplace 安装任务显式列出目标环境必填输入、依赖及输出。仁谷的通用定义包已有依赖提取、预检、重映射和中断续装，HTTP 动作与远程函数跨空间映射已有历史验收。当前通用导出目录列出对象、关系、指标、维度、知识、动作、事件、函数、规则九类；业务条件、自动化流程和评测题集未列为该目录的导出项。办公模板安装与通用导出走不同入口。[Marketplace 安装](https://www.palantir.com/docs/foundry/marketplace/install-product) · [交付目录及预检实现](../backend/app/modules/delivery/service.py) · [依赖与外部输入](../backend/app/modules/delivery/contracts.py) · [跨空间验收](26-11-09-eight-capabilities-verification.md) | 先把试点用到的条件、流程及验收用例纳入现有包的依赖和缺项提示。交给另一名实施者，在第二空间重新绑定当地源及动作端点，用同一批验收问题办理。记录用时、手配项，以及任何必须修改平台源码的地方。凭据由目标环境提供。 |
| P1 · 上线后能否定位故障、给出容量承诺 | Foundry 分开观测源数据新鲜度、同步新鲜度和构建状态。仁谷已经有绑定诊断、消费者心跳、运行回执和来源警告。同快照查询有 PostgreSQL 下推，异构接口查询有内存 SQLite 路径。仓库的百万行、百个活动目标属于设计基线，当前可复核的记录尚未给出相应业务容量。[Foundry 健康检查](https://www.palantir.com/docs/foundry/maintaining-pipelines/recommended-health-checks) · [消费状态](../backend/app/modules/qa/task_health.py) · [接口查询执行路径](../backend/app/modules/qa/interface_results.py) · [容量基线](26-11-16-large-ontology-adaptation.md) | 按试点实际数据量和峰值，分别记录排队、读数、模型、外部系统耗时及业务完成时间。覆盖来源滞后、消费者重启、外部回执延迟三个情形。实施者能从一条目标记录定位等待的系统、最后可靠水位及原回执；之后再按实测瓶颈决定索引、算力或架构投入。 |

## 第一个可交付的业务

建议选择有真实负责人、已有两个可接入数据来源、最终结果能由权威系统读回的流程。**采购逾期跟进**适合作为第二业务的候选，下列口径是试点建议，实际字段和时效由业务方确认。

1. **先固定一句需求。** “找出截至昨天已过承诺到货日、仍有未收数量的订单行；为选定异常建立跟进单，告诉我哪些已受理。”由采购负责人给几笔已知正例和反例，约定部分收货、取消行、时区及同一异常重开规则。
2. **先查准，后办理。** 订单行和收货流水来自已绑定来源，用稳定业务主键关联。有多笔收货时先按订单行归集，核对未收数量与业务人员核定的清单。源缺失或超出约定新鲜度，就保留缺口。AI 负责理解问题、选择已发布能力和解释结果，数量口径及状态判断落在版本化指标或业务条件里。
3. **把业务成功定义到能观测的那一步。** 初次使用现有审批模式，已批准范围内用已发布动作创建跟进单。用原幂等键提交、原 `runId` 查状态，再从工单来源独立读回订单行关联和受理状态。回执不明确时停在原任务对账。“跟进已受理”与“货已到齐”各有自己的证据，后一个目标需要新的收货事实。[机器调用与动作合同](AI-INTEGRATION.md) · [Palantir 动作与外部副作用的保证范围](https://www.palantir.com/docs/foundry/action-types/consistency-guarantees)
4. **拿出平台化和业务价值的两组数字。** 实施侧记录从空白空间接到首个可信结果的人时、手工补映射数、领域专用代码改动。业务侧与人工处理同批异常的基线对照，记录漏报与误报、从发现到受理的时长、重复工单、错误宣告完成、每件异常人工接手次数。重复建单和错误宣告完成建议作为停止扩大自动执行的条件。其余目标值用现场基线商定。

**投入顺序**以试点需要为准。先处理试点实际经过的来源一致性问题，打通原题回验，同时留下可重复的业务样本。第一条链路稳定后交给第二名实施者跨空间安装，再按实测瓶颈扩容量。更细的成员权限、完整低代码应用编辑器和新一轮 SDK 扩面，等出现具体交付障碍再排期。当前工作树已可见托管表、本体函数上下文、Python SDK 和动态 OpenAPI，继续增加入口的边际收益低于证明现有入口能交付完整任务。[托管存储](../backend/app/modules/data/managed_storage.py) · [本体函数接口](../backend/app/modules/functions/ontology_sdk.py) · [SDK 与 OpenAPI 出口](../backend/app/modules/delivery/router.py)

## 证据边界

11 月 17 日历史报告记录了 117 条定向回归通过，续查还记录了前端类型检查和此前失败的 42 项检查通过；后端全量在该次续查中未重跑。另一份同日实操记录验证了选定空间的对象、绑定及若干页面操作。两份记录的覆盖范围不同，均早于本次工作树中的部分改动。本轮未运行测试、访问业务 API、连接数据库或办理业务，未测得新的容量、生产成功率或节省人时。Palantir 一侧采用官方公开文档，未进行租户实操或同条件性能比较。[历史测试报告及续查](26-11-17-complete-test-report.md) · [逐步操作记录](26-11-17-full-operation-record.md) · [当前集成指南](AI-INTEGRATION.md)
