# AI 工作台闭环试点：复验与运行说明

本文件对应交接台账 r6 的 M0–M4。固定关系核查、有界模型决策、隔离合成处置、真实业务验收是四种不同结果；本轮没有部署到实际 8000/5280 服务，没有执行生产动作。最终命令分母与未覆盖项以交接台账 11.13 起的记录为准。

## 已实现的边界

保留直接问答，直接回答不会创建任务。任务入口复用 `/api/qa/v1/tasks` 的原持久任务、步骤、所有者、RLS、租约、检查点和来源读取。新增 `goal-agent-v1`，原 `relationship-integrity-v1` 保持固定检查语义。

模型接收用户目标、当前授权的能力目录及已提交工具观察，每轮只提出一个结构化下一步。当前支持：关系完整性检查、受控对象字段读取、澄清、回答追问、有限结论、动作建议和独立效果核验。服务端校验工具、字段、原生类型、证据引用与当前权限；不提供任意 SQL、代码执行、通用任务插件或仿真。

| 限制 | 固定关系核查 | AI 目标任务 |
|---|---|---|
| 实际对象逻辑读取 | 累计 8 次 | 累计 24 次，包含原动作链内部读取 |
| 模型物理请求 | 不调用 | 累计 12 次，JSON 格式回退和一次受控修正分别计数 |
| 工具/嵌套函数派发 | 固定三检查点 | 累计 12 次 |
| 单次读取 | 最多 200 行 | 最多 200 行，字段及对象编号也有数量限制 |
| 时限 / 租约 | 首次领取后 15 分钟 / 3 分钟 | 相同，补充、暂停、修订及恢复不延长 |

预算在实际发送前由独立短事务持久扣除；崩溃后的消耗不退回。任务同时只有一个有效租约；迟到结果不替换新修订或终态。没有完整来源、仅部分可见或 CDC 新鲜度未知时，不能将结果解释成全量实时健康。

新建时 `allowActions` 默认 false。勾选只允许提出待确认建议；每个操作仍需当前用户确认，执行复用原动作内核。参数、目标修订、定义或权限改变使原确认失效。操作键绑定本体、原任务、原步骤及修订，先提交原 `runId` 和确认授权，再允许内核派发。Task 取消/暂停与未发送操作使用同一事务锁围栏；独立动作页也不能绕过旧任务确认重新提交。

成功回执与目标核验分别显示。`goal_verified` 必须有原运行成功回执和之后的独立受治理读取；不满足为 `not_met`，不可观察为 `unverifiable`。`UNKNOWN` 只查原运行、停止依赖操作，不换键重试。内部本体编辑没有外部编号时，页面显示“未提供外部回执编号”，不据此否定成功回执。

原始 `verificationOutcome.status` 为 `verified/not_met/unobservable`；最终 `conclusion.status` 为 `goal_verified/not_met/unverifiable/report_ready`，两层枚举不能混用。

## 数据模型与 HTTP 增量

依次增量应用 `qa_0068_read_tasks`、`qa_0069_goal_agent`、`qa_0070_goal_read_budget`；已经应用的版本不回写。0069 在原表增加任务类型、目标修订、上下文、模型/工具计数及步骤 operation/params/revision；0070 仅按任务类型区分读取 CHECK，固定类型仍限 8。原 QA 会话和业务对象不重建。

以下请求均显式带 `X-Ontology-Id`，使用真实登录 Cookie 的 owner/editor。机器 API Key 和 viewer 不进入此人类任务入口；机器业务读取继续使用 Bearer 与原 scope。

| 请求 | 用途与关键参数 |
|---|---|
| `POST /api/qa/v1/tasks` | `Idempotency-Key`；`goal`、`taskType`、可选 `relationId`、`allowActions` |
| `GET /api/qa/v1/tasks?requestKey=...` | 只查询原创建请求是否已接受；不换键盲重发 |
| `GET /api/qa/v1/tasks/{id}` | 读取原任务、版本、累计预算、证据、消息、确认、原运行和核验状态 |
| `POST .../{id}:input` | 原 `questionId`、`expectedVersion`，AI 类型另带 `text/clientMessageId`；固定类型仍接受关系编号 |
| `POST .../{id}:message` | `expectedVersion/clientMessageId/text/mode`；`followup` 只回答追问，`supplement` 还必须带当前 `questionId` |
| `POST .../{id}:revise` | 显式 `goal/allowActions/clientMessageId/expectedVersion`，增加修订并使旧确认失效 |
| `POST .../{id}:pause`、`:resume`、`:cancel` | 当前 `expectedVersion`，不撤回已经发出的外部操作 |
| `POST .../{id}:confirm-action` | 原 `proposalId/digest/expectedVersion`，仅接受用户当前看到的建议 |
| `POST .../{id}:action-status` | body 仅 `{expectedVersion}`；服务端从原步骤取绑定的 `runId`，不重新派发业务动作 |

重复消息编号与相同内容返回原接受结果，内容不同返回冲突。普通追问保留原目标，不自动新建任务。页面对结果未知的创建/消息只 GET 核对原 nonce；浏览器不保存凭据或完整任务正文用于自动重放。

## 隔离复验

仅在一次性 PostgreSQL 测试实例执行，主连接和只读连接必须指向同一个 loopback 数据库，名称以 `rengu_test_m0m4` 开头。不要把下面命令指向实际业务库，不向 fixture 复制生产数据。模型密钥使用已有授权配置，不写进命令、证据或文档。

```powershell
# 先由测试环境负责人设置以下两个连接，均指向同一个隔离测试库：
# RENGU_DATABASE_URL、RENGU_QA_READONLY_DATABASE_URL
cd D:\项目\rengu_ontology\backend
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m tests.qa_goal_acceptance --real-model --repetitions 3 --scenarios clean dirty missing action --output ..\docs\evidence\s6-preflight\recheck-goal-model.json
```

该 opt-in 脚本不被 pytest 收集，显式 `--real-model` 后才调用授权模型。启动前检查主/只读 URL 的 host、port、database 一致；合成 fixture 的数据库名及 loopback 断言不可删除。脚本只为验收建立本地受治理表和正式定义，不批量修复旧函数。

三个只读用例使用同一目标：无异常直接报告；有异常补查所有异常样例的 `state`；目录缺 `state` 时提出问题。脚本校验真实返回的全部异常身份覆盖，不仅检查模型是否说“完成”。动作用例每次显式重置隔离设备为 false，模型读取后提出建议，由合成测试所有者确认，原内核写为 true，再独立读取。每次只有一处测试确认，不跳过真实暂存、版本、策略、权限、幂等、来源及效果链。

失败记录保存原状态、预算、路径和错误。模型网络失败可在原任务显式 `:resume`，保留失败消耗；它不是新增任务或免费模型重试。已经出现业务运行时，必须先查原 `runId`，未知状态不得通过新建任务掩盖。

脚本仅对模型 `APIConnectionError` 执行至多一次测试所有者的原任务恢复，记录 `firstAttemptPass/modelTransportRecoveries` 与恢复前预算；不对未知业务回执或工具失败自动重试，也不改变产品恢复策略。完成率须区分首次通过与原任务恢复后通过。

CLI 动作验收会把设备置为 true；bootstrap 幂等保留已有状态，不会重置。因此实页使用另一个全新隔离库（例如 `rengu_test_m0m4_ui_recheck`），重新设置主/只读两个连接并执行 `alembic upgrade head` 和下面的 bootstrap。不要在已有在途任务的库中回写 false 来制造建议。

实页另需启动加载当前代码的隔离 API 与 Vite，原任务 worker 单独运行：

```powershell
# 在上述隔离连接环境中；关闭真实定时/数据源任务的自动生命周期。
$env:RENGU_TEST_IDENTITY_ENABLED='false'
$env:RENGU_FUNCTION_JOBS_ENABLED='false'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --lifespan off --no-access-log
# 另一终端，使用相同隔离连接和模型配置：
.\.venv\Scripts\python.exe -m app.modules.qa.task_worker
```

页面 `http://localhost:5282/use/qa/workbench` 的开发代理指向 8001。先用 `tests.qa_task_action_support.bootstrap_task_actions(engine, admin_password=隔离测试密码)` 初始化合成登录，helper 会拒绝非本地测试库；不要在实际本体调用初始化。浏览器以 localhost 隔离已有 127.0.0.1 登录 Cookie。

首次初始化合成登录的可复验入口（在上述隔离连接环境中，密码只在本次测试进程使用）：

```powershell
$env:RENGU_TEST_ADMIN_PASSWORD=Read-Host '仅本隔离库的测试密码'
@'
import asyncio, os
from app.db.session import get_engine, dispose_engine
from tests.qa_task_action_support import bootstrap_task_actions
async def main():
    await bootstrap_task_actions(get_engine(), admin_password=os.environ['RENGU_TEST_ADMIN_PASSWORD'])
    await dispose_engine()
asyncio.run(main())
'@ | .\.venv\Scripts\python.exe -
Remove-Item Env:RENGU_TEST_ADMIN_PASSWORD
```

已有测试凭据不会被 helper 改写。前端另开终端，使用独立缓存以免干扰已有开发服务：

```powershell
cd D:\项目\rengu_ontology\frontend
$env:VITE_API_PROXY_TARGET='http://127.0.0.1:8001'
@'
import { createServer } from 'vite';
const server = await createServer({
  cacheDir: `${process.env.TEMP}/rengu-m0m4-recheck-vite`,
  server: { host: '127.0.0.1', port: 5282, strictPort: true },
});
await server.listen();
server.printUrls();
'@ | node --input-type=module -
```

完整页面示例：选择“目标任务”，输入“读取合成设备当前 enabled；若 false，提出设为 true 的建议，等我确认；随后查原回执并独立读取，完成条件为布尔 true”，勾选允许建议。核对实际目标、参数、版本、证据和核验条件。可先暂停、停止并重启隔离 worker、刷新，再继续同任务并确认；最后分别检查原运行成功与目标已核验。切回“直接问答”询问对象定义，核对没有新增任务。

原任务恢复页面为 `/use/qa/workbench?ontology=1&qaMode=task&task=<原任务id>`（1 为本合成 fixture 的本体）。普通入口不带 `qaMode=task` 时保持直接问答，不会因旧任务存在自动接管为执行模式。

代表性确定性测试覆盖至少 20 种情形，包括：非法 JSON/工具/SQL/代码、未授权字段、伪造证据、全部异常样例、无进展、缺项/补充、消息重放冲突、普通追问/显式修订、暂停/取消、双 worker、租约失效、模型 JSON 回退前扣预算、一次修正计数、历史原回执权限、旧确认失效、内部嵌套读取、原运行幂等、外部已接受后 UNKNOWN、成功但效果不符/不可观察、原重试链围栏。替身测试与真实模型结果分别统计。

## 停止与回退

停止新派发先暂停相关任务，再停止任务 worker；API 仍可查询原任务和获授权的原运行。暂停/取消不是撤销已经发出的操作，也不退还预算。仅新增 Task worker 负责目标推进；原动作内核继续承担已发请求、回执、对账和本体后续效果的恢复责任。

数据库回退不自动删除任务、证据、修订或动作链接，0069/0070 的 downgrade 明确拒绝。需要应用回退时先正常停 worker、保留追加字段与运行记录，并由维护者评估兼容版本；不能删除业务记录当成撤销。正式升级、服务重启、生产写回与发布仍需另行授权，本轮没有执行。

未覆盖：任意目标可靠自治、全局 prompt 总长度预算、生产规模与跨源原子快照、真实历史不同值、生产动作和真实服务部署。已有真实环境的 MCP `qa_ask` 500 与 CDC 新鲜度限制仍单列，不用合成结果替代。
