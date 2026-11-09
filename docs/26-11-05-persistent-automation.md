# 持久化流程编排：使用与恢复契约

更新日期：2026-11-05。入口是「构建 → 本体 → 规则与自动化」页头的「流程编排」。本文描述代码合同；真实前端业务验收结果另行记录，不把静态检查当成真实执行成功。

## 使用流程

1. 在「流程编排」中新建流程，填写唯一编码、名称、输入字段和类型。流程使用自己的整数版本；保存已有流程必须携带原 `lockVersion`，并发修改返回 `409 VERSION_CONFLICT`。关闭或切换定义前会保护未保存输入。
2. 逐步添加「业务动作」「纯计算函数」或「条件分支」。动作与函数从当前本体的能力目录选择，并固定具体版本。动作目标对象编号必须有明确来源。手动运行使用流程输入；触发上下文只在规则或事件触发时提供。
3. 参数映射选择固定值、流程输入、已完成步骤结果或触发上下文。复杂固定值由对象、数组编辑控件填写，不要求手写 JSON。步骤引用以步骤编码开头，例如 `step_1.output.result`。可在选定结果根下面填写明确的子字段路径。
4. 选择完成后的后续步骤，或明确选择「结束流程」`__end__`。条件分支分别配置满足和不满足时的去向。最多 32 个步骤，只允许前向 DAG；不能形成循环、引用未来结果，或引用某条分支可能跳过的步骤结果。
5. 需要业务撤销时，在原步骤中显式配置补偿动作、固定版本、目标及参数。补偿映射可引用该步骤自己的原始正向结果。补偿调用仍受动作策略、对象权限和提交校验约束。
6. 保存并启用后，可运行当前固定版本。运行输入按定义类型提交，前端发起请求带 `Idempotency-Key`；失败重试相同发起意图时保留该键。运行记录显示每一步实际输入、结果、尝试次数、动作复核清单和原回执。

规则触发方式下的「命中后启动流程」可绑定已启用流程的固定版本。输入只支持固定值或当前对象、规则、告警及所选事件的公开字段；定时触发不提供事件载荷。启用此绑定会关闭该规则的单动作自动暂存，后端也拒绝两者同时启用。绑定随原规则保存生效，不代替事件订阅、CDC 固定事件版本映射或定时调度接线。

## 保存与运行的数据合同

迁移 `automation_0054_persistent_flows` 新增 `automation`、`automation_run`、`automation_step_run`，三表均带本体范围及强制 RLS。已有本体定义、动作、事件、源数据和历史执行记录不重建、不清空。迁移 `functions_0055_invocation` 另增 `fn_invocation` 函数调用证据，保留原函数定义及计数。

运行冻结流程 JSON、流程版本、输入、发起身份、数据用途和本体修订。`phase` 独立记录 `forward` / `compensation`；不能根据运行状态猜测是否处于补偿阶段。每一步持久保存状态、尝试次数、输入、结果及关联原动作。函数步骤结果为 `{output: 原返回值}`，动作结果为 `{status, runId, receiptId, params}`，分支结果为 `{matched: 布尔值}`。

后续推进读取已保存的游标和原记录。动作使用原 `ActionService`、策略、提交校验及真实提交适配器；数据库写回继续使用原 source database adapter，不用模拟成功代替源库回执。函数继续使用固定版本的受限纯计算或获准远程纯计算合同。

## 停止、重试与补偿

| 状态 | 允许的处置 |
|---|---|
| `waiting_confirmation` | 核对该步骤的对象、参数及效果后，确认原动作；需要审批时仍沿原审批流程。 |
| `waiting_action` | 等待原动作回执，刷新状态；不会创建另一个动作替代在途请求。 |
| `blocked_unknown` | 停止后续步骤。只查询原幂等键的回执或人工对账；没有明确结论不能重试或补偿。原动作有终态后再继续。 |
| `blocked_effects` | 外部已成功，但平台本地效果 `pending` / `failed`。只恢复原本地效果，然后继续；不重发外部写入。 |
| `blocked_access` | 当前身份、权限、本体角色或固定版本不再满足要求。核对后显式继续，不把它当作业务明确失败触发补偿。 |
| `failed` | 当前步骤已明确失败。显式重试当前步骤，最多三次；或对已成功的正向步骤执行已声明补偿。 |
| `expired` | 停止发出后续步骤；已发出的动作保留原记录和处置路径，不推定它未执行。 |
| `compensation_incomplete` | 有成功动作没有配置补偿，不能声称已撤销；按原回执人工核对。 |

补偿按已成功步骤逆序推进，只有事先配置的动作会被执行。补偿也可能需要人工确认、等待回执、遇到未知或本地效果失败。流程不会伪造回滚成功。跨本体、跨运行、过期步骤、游标或阶段不匹配的处置请求会拒绝。

运行和派发前重新解析原发起身份，重验当前功能权限、治理策略、对象访问、本体 `owner` / `editor` 角色及原规则版本。用户被停用、失去本体成员资格或降为 `viewer` 后，后台 worker 不能凭旧快照继续写入。动作的自动、确认、审批策略不会被编排绕过。

## HTTP 入口

所有业务请求显式携带 `X-Ontology-Id`。新流程配置及人工处置接口目前仅接受登录会话；不扩大 API Key 权限。机器通过已配置、已保存的事件或定时规则触发流程。

| 入口 | 用途 |
|---|---|
| `GET /api/ontology/v1/automations` | `page` / `size` / `kw` 分页目录。 |
| `GET /api/ontology/v1/automations/meta` | 当前权限下的能力目录。 |
| `POST /api/ontology/v1/automations` | `{code,name,enabled,definition}` 新建。 |
| `GET /api/ontology/v1/automations/{code}` | 读取当前定义、版本及版本锁。 |
| `PUT /api/ontology/v1/automations/{code}` | `{name,enabled,definition,lockVersion}` 保存。 |
| `POST /api/ontology/v1/automations/{code}:start` | `{version,inputs}`，必须带 `Idempotency-Key`。 |
| `GET /api/ontology/v1/automation-runs` | `automationId` 可选过滤，分页读取运行。 |
| `GET /api/ontology/v1/automation-runs/{run}` | 运行及正向、补偿步骤明细。 |
| `POST .../{run}:resume` / `:retry-step` / `:compensate` | 原运行继续、明确失败重试或显式补偿，无额外请求体。 |
| `POST .../{run}:confirm-action` / `:query-action` / `:restore-effects` | `{step,phase}`，只处置匹配当前游标的原动作。 |

## Worker 与部署

前端发起、确认、回执查询和恢复处置后，API 通过 `BackgroundTasks` 即时唤醒该次运行。独立 worker 负责 API 或进程中断后的恢复；每次 driver 有限推进 70 次，不做无限递归。

在 `backend` 目录启动指定本体的独立 worker：

```powershell
uv run python -m app.modules.automation.worker --ontology 8
```

它每两秒查找该本体可推进的持久游标。省略 `--ontology` 时遍历可用本体；只在部署需要处理全部本体时使用。默认 integration worker 另注册每分钟一次的 `automation.resume` 作为兜底。多实例、API 即时唤醒与 worker 并行时，使用原事务级锁和固定游标协调，不重复发送已提交的外部写入。

已有 integration worker 更新代码后需要正常重启才能加载新任务；重启 API 不会更新旧 worker 内存。Windows 后台启动使用 `Start-Process -WindowStyle Hidden`。不要在应用日志、命令行、URL、前端或仓库中暴露 `.env`、API Key、连接密码或内部令牌。

## 验证范围与限制

已有前端纯图校验、映射引用、分支跳过和 SFC 编译检查；后端小回归定义见 `backend/tests/test_automation_plan.py`，本轮按约束没有运行后台测试。不能据此声称真实外部系统、真实 UI 或故障恢复已完成验收。

本文不承诺跨系统数据库事务、循环流程或隐式反向操作。业务对账依靠原动作回执，人工处理不能用删除运行记录或重建表替代。
