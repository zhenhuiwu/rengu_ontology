# 人工评测期望 v2

入口：本体构建 → 问数调优 → 评测题库 → 题目。可新增人工用例，或在既有行点“配置期望”。
新增与保存只写题目/期望，最近结果为“未运行”；不会入队、调用模型、执行动作或开启每日评测。
分类沿用当前表的既有六类，可留空；题目沿用原表，门槛配置新增 qa_eval_gate，由 gap_0064 增量迁移创建。

## HTTP 合同

真人会话、当前本体 `X-Ontology-Id` 与原 qa-tuning 权限；全局只读守卫、工作空间守卫不变。
本体范围由 session RLS 和记录查询条件限制，不扩大机器 API Key 的路由权限。

- `GET /api/qa/v1/tuning/eval/expectations?page=1&size=15&last=不可判定`：原分页形状；last 支持通过、失败、不可判定、未运行。
- `GET .../expectations/meta`：当前能力目录的指标/动作、维度及既有分类；不使用演示编码。
- `POST .../questions`：`{question, group:null, expectedPlan}`；平台分配 `EQ-...`，同本体同题去重 409。
- `GET .../questions/{code}/expectation`：`{id,question,group,expectedPlan,baseDigest,evaluation}`。
- `PUT .../questions/{code}/expectation`：`{expectedPlan,baseDigest}`；基准过期 409，保留客户端内容，须重新读取核对。
  评测正在排队/运行时拒绝修改。工作任务读取每题时加行锁，防止执行期间替换其期望。

`expectedPlan` 写入原 `qa_eval_question.expect` JSON，无新表。示例编码必须以当前能力目录实际值替换：

```json
{
  "schemaVersion": 2,
  "metric": "<目录指标key或code>",
  "dims": [],
  "timeRange": {"start":"2026-11-01", "end":"2026-12-01"},
  "filters": [
    {"field":"<指标层维度引用或SQL列>","op":"!=","value":"cancelled"},
    {"field":"<数值字段>","op":">","value":42}
  ],
  "filterMode":"exact",
  "scenario":[]
}
```

指标 `metricApi` 由保存 API 从当前权限能力目录绑定，客户端不能将代码 A 绑定成 API B。
指标题必须显式传 `timeRange`（null=不限）与 `filters`（[]=无）；没有这两项不是“默认校验通过”。
时间固定左闭右开；支持 ISO 日期或时间，可单边有界。日期与当日零点等价，带时区时间统一为 UTC 比较；
`timeRange:{}` 在验证时规范为 null（明确不限），只有 field 时表示核对该 SQL 字段未限定时间。
不把有时区和无时区值悄悄视为相同。相对“昨天”等须由人工给出本次评测的明确有效边界，未实现冻结时钟重放。

过滤 `op`：`= != > >= < <= in not in is null is not null`。每值保留 JSON 类型；42 与 "42" 不同，true 与 1 不同。
IN/NOT IN 使用非空标量数组，比较时集合顺序无关；普通数组参数则顺序敏感。
`exact` 要求无多余条件，可发现取消状态过滤后仍残留旧过滤；`contains` 只要求包含已声明条件。

动作示例：

```json
{"schemaVersion":2,"action":"<动作code>","target":{"objKind":"<目录目标类型>","objId":"<真实对象ID>"},"params":{"<参数API>":42},"scenario":[]}
```

保存时复用 `structured_params/param_valid`，拒绝目录外参数、错误类型与缺失必填参数。
动作题夹带非空指标时间/维度/过滤或指标 API 会 422；指标题夹带动作目标/参数也拒绝。
评分核对卡片 type、stage.typeId、stage.objKind/objId 与完整 params 字典（包括额外/缺失项及嵌套类型）。
评分只检查建议合同，不暂存、不确认、不执行动作；dry-run 条件与真实外部执行成功不属于本合同的证明。

## 证据、不可判定和统计

优先使用执行器产出的 `answer.metricQuery`：严格核指标 API、维度集合、有效时间边界、过滤类型与操作符。
自然语言回答、SQL 非空、图表存在、列标题一致不能独自证明通过。

SQL 仅分析单层 SELECT 的字面量 AND 谓词及简单 NOT 反转、IN/NOT IN、NULL。
须在 timeRange.field 声明精确时间列才能比较 >= start / < end。
子查询、CTE、JOIN、OR、HAVING、复杂时间表达式/CAST/条件聚合等不作猜测，标不可判定。
即使可证明的 SQL 时间/过滤一致，也只能记录这些 checks 通过；指标公式身份未证明时整体仍不可判定。
SQL 错误谓词可明确记失败；不将 RLS/本体控制条件猜作可忽略项。无对应证据的情况保守返回不可判定。

旧 expect 原样可读，旧 time/filter 展示文字保留。未人工转换的普通旧题为不可判定，运行时直接记录，
不为不完整期望浪费一次模型调用。明确的旧拒答/追问合同继续精确检查。旧排序合同尚不能证明，返回不可判定。
历史运行不回写为新分数，界面显示“旧评分”。0 行不再推断为过滤缺失，返回不可判定。

`scenario` 最多10条续问，每条为 `{question,expectedPlan}`。题目及顶层期望为首轮，每条续问声明自己的完整期望。
执行器为每题创建一个持久隔离会话，逐轮复用生产 `_ask_once`，包括真实上下文、澄清、查询/动作建议续问及省略处理。
每个实际轮次与评分进度一起提交。中断或取消后的恢复保留原会话及已提交轮次，环境快照变化则拒绝恢复。
旧字符串场景仍可读取，但缺少逐轮期望，记 `SCENARIO_EXPECTATION_MISSING`、不可判定。

结果期望 `result` 包含完整类型化 `rows`、`mode=ordered|set`、绝对/相对数值容差和多字段 `order`。
字段键采用实际返回列键，例如 `c0`。集合比较保留重复次数，数字、字符串和布尔不混同，聚合值按单行结果声明。
达到展示上限或明确截断时保守记不可判定。复杂查询可同时配置 `expectedSql` 和 `result`，只将固定 SQL AST 与实际已执行 SQL 比较，期望 SQL 不执行。
没有精确 SQL 合同的复杂谓词继续使用上面的保守评分边界。

门槛接口位于 `/api/qa/v1/tuning/eval`。

- `GET/PUT /gate` 读取及配置启用状态、固定 `questionIds`、`minPassRate` 和 `maxAgeHours`。保存带 `baseDigest` 乐观锁。
- `POST /gate/run` 由配置身份和相同授权用途启动固定题集，进入原持久队列。
- `POST /gate/run` 带 `{selectedOnly:true}` 时，同一入队事务将原任务路由到按本体和任务号命名的私有队列，返回 `queueJobId`。界面“限定运行”及详情复制命令对应此模式。
- `POST /runs/{code}/cancel` 取消后续执行，保留已提交轮次。正在请求的只读模型调用结束后再次核验取消状态。
- `POST /runs/{code}/resume` 在确认原执行器退出且快照一致后，恢复原运行。
- `GET /runs/{code}/turns` 返回逐轮评分、隔离会话号和当前权限投影后的真实回答。

运行入队前固定题集、公开模型配置、定义/函数版本、权限及用途快照，各有独立摘要。
正式发布调用 `quality.check_release_quality`，启用门槛后，缺失题集、未知/未运行、通过率不足、过期或定义/模型/权限变化均阻断。
旧本体门槛默认为关闭，首次使用由管理员明确配置。产品评测由用户启动，不自动请求模型。

限定运行在已配置的后端环境使用以下入口，参数均来自该次真实响应。

```sh
python -m app.modules.qa.eval.worker --ontology-id <本体ID> --run-code <原运行号> --queue-job-id <原队列任务号>
```

此模式仅登记选定执行任务，不登记每日评测或自动出题。预检核对原run仍待运行、job仍todo、task/args/全局锁/排队锁及工作空间归属，持同一连接会话锁跨越隔离和消费，使用官方worker完成原job回执，退出还原原队列名。
本体暂停时拒绝执行。队列已doing时拒绝重新领取，保留原状态供核对。进程在todo阶段退出后，可用相同参数识别确定性私有队列继续；失败/取消运行先从正常页面恢复，复制新的任务号。
上线时核对旧worker监听队列。旧通配队列消费者也会监听私有队列，须先按部署流程正常退出旧消费者。

三态持久化不改数据库枚举：通过/失败沿原 last_result；不可判定使用 last_result=NULL，
并在 q.meta.evaluation 保存 status、runId、expectedDigest、checkedAt、reasons[{code,message,dimension}]、checks。
未运行没有 evaluation 或 status=unrun，与 unknown 分开筛选。编辑期望重置为 unrun。
本轮 `run.execution_context.evaluationSummary` 保存 passed/failed/unknown/unrun；通过率仍是 passed/total，
`evaluationResults` 另按题目编号冻结 expectedPlan、expectedDigest、期望文字、status、reasons/checks，
后续编辑不改变旧运行失败明细的期望；详情失败行返回该次 expectedDigest。
未知不算通过，且界面单列失败/未知数量。未通过明细复用原表，未知 actual 前缀 `[不可判定]`，API 和 UI 展示独立原因。

触点：eval/contracts.py、scoring.py、job.py、独立 router.py，api.py 仅注册路由；qa/schemas.py、service.py 只增加评测输出。
前端 QaTuning 的 EvalTab、期望配置、门槛面板、逐轮结果与 qaEvaluation API。复用现有 chain、sql_guard、query_context。

2026-11-09 已通过真实UI及限定任务执行器完成同会话三轮指标编译器评测、取消与恢复、门槛通过；独立干净本体还验证了未运行题集阻断正式发布、关闭门槛后成功。工作空间状态与门槛配置均已恢复。记录见 `docs/26-11-09-eight-capabilities-verification.md`。
新增定向回归定义保留，按用户要求未执行后台测试套件。
