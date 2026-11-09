# 持久化函数任务实施合同

本轮在既有同步本地与远程函数之外增加 `remote_job`。长算法和 GPU 计算由部署授权的独立计算服务承载，平台负责固定合同、持久提交、状态查询、取消、恢复与自动化接续。API 进程继续使用既有受限本地计算。旧同步调用返回值形状保持兼容。

## 定义与部署

- `runtimeMode` 增加 `remote_job`。函数保存仍选择 `remote.targetKey` 和 `revision`，输入输出 schema、bindingDigest 随函数版本固定。
- 复用 `RENGU_FUNCTION_TARGETS`，目标新增 `mode`，旧配置默认 `remote_http`。`resourceLabels` 为可选部署标签，默认空列表。异步目标另有 `jobTimeoutS`，1 至 604800，默认3600；`timeoutS` 继续为单次 HTTP 请求上限，1至60。
- 异步目标 `url` 为作业集合地址，例如 `https://compute.example/jobs`。复用现有网络、DNS固定、TLS和令牌规则。派生查询或取消路径必须留在同源、同集合，不能接受响应里的任意URL。
- `timeoutS` 保留为控制请求上限。异步函数保存新增 `jobTimeoutS`，固定进 remote 合同，不能超过目标部署上限。同步函数不配置任务期限。
- CPU/GPU 标签表示配置的目标能力，平台不据标签伪造实际硬件使用。实际结果须来自对应服务。

## 公共 API

所有请求显式带 `X-Ontology-Id`。机器身份使用 Bearer API Key，受 `functions:invoke` 与函数白名单限制。人工身份沿用函数权限及治理 `invoke`。预览或只读身份不能创建和取消任务。

| 方法 | 路径 | 合同 |
| --- | --- | --- |
| POST | `/api/ontology/v1/functions/{code}/jobs` | `{input, version, kind:"test"或"api"}`，必需 `Idempotency-Key`，新任务201、相同请求返回原任务 |
| GET | `/api/ontology/v1/functions/{code}/jobs?page=1&size=10&status=` | 后台真实分页，遵循原调用人范围与函数授权 |
| GET | `/api/ontology/v1/function-jobs/{jobId}` | 读取平台持久状态，不隐式访问远程或重新提交 |
| POST | `/api/ontology/v1/function-jobs/{jobId}:query` | 查询原远程任务/原幂等键，不提交新任务 |
| POST | `/api/ontology/v1/function-jobs/{jobId}:cancel` | 持久取消意图，远程确认前不宣称已取消 |
| POST | `/api/ontology/v1/function-jobs/{jobId}:resume` | 仅服务端证明从未外发的任务可恢复派发；未知提交保持query-only |

详情返回 `id`、`functionId`、`version`、`runtimeMode`、`targetKey`、`revision`、`resourceLabels`、`status`、`remoteJobId`、`invocationId`、`progress`、`result`、`errorCode`、`errorMessage`、`startedAt`、`finishedAt`、`deadlineAt`、`allowedOperations`。时间为年月日时分秒。状态包括 queued、submitting、running、cancel_requested、succeeded、failed、cancelled、unknown。result 只在成功且当前调用有权读取时返回。进度只接受0至100的有限数字，远程错误仅回受控代码及本地固定文案。

## 远程协议 v1

POST 集合提交，带 `Idempotency-Key` 与 `X-Ontology-Id`，请求体精确为以下字段。

```json
{
  "v": 1,
  "requestId": "FJ-...",
  "functionId": "FN-example",
  "version": "v1.0.0",
  "revision": "impl-v1",
  "input": {},
  "deadlineAt": "UTC ISO timestamp"
}
```

查询使用 GET 集合 `?requestId=FJ-...`，取消使用 POST 集合 `/{remoteJobId}/cancel`，同一幂等身份。remoteJobId仅接受1至128位字母、数字、下划线或连字符，不允许路径片段。查询按 requestId 支持在平台没有取得远程编号时找回已受理任务。

响应为 JSON，`v=1`、`requestId`、`revision` 必须与原合同匹配。`status` 为 queued/running/succeeded/failed/cancelled/not_found，另有 `jobId`、`progress`（可选0至100数字）、`output`（仅succeeded）、`errorCode`（仅failed）。查无使用 `status=not_found, jobId=null`，不附output。其他状态jobId必需，终态与输出须一致。未知或坏响应不能被当作成功。输出按固定schema及原64KiB预算校验。

计算服务必须持久化 requestId/幂等键和原请求摘要，同键同体返回原任务，同键异体返回冲突，取消须幂等并由服务真实停止或终止后确认。查无不能单独证明从未执行，因此平台不会自动重发未知提交。

## 持久性与权限

- 新增 `FnJob` 保存冻结定义、加密输入/结果、actor及原机器授权引用、原调用来源、期限、进度、状态、lease token、leaseUntil与下次核对时间。同幂等键比较解密后的规范请求，不存敏感载荷的可枚举裸摘要。
- `FnInvocation` 继续只存形状摘要，保留调用编号用于运行血缘。任务与调用日志在状态变化时一致更新，不用日志表存原载荷。
- HTTP 外发前以短事务 claim 并提交，再发网络请求，按 lease token CAS 保存结果。没有跨整个计算周期的数据库锁。
- 提交阶段崩溃或超时保留原请求身份，恢复只查询该身份。取消与成功竞态按已验证远程终态归并，终态不被迟到响应覆盖。
- 后台首次外发重新核对工作空间、actor、函数治理及原机器密钥有效性、scope与白名单，不能只恢复用户身份而扩大权限。撤权不能触发新的计算或暴露结果。
- 暂停本体阻止新提交，已有任务可进行受控原状态查询和取消。期限到期且确认从未外发可结束；已外发先取消/查询，未确认不伪造终态。
- worker仅处理本类任务，复用既有工作空间范围及部署方式，支持显式 `--ontology`。与API同启或独立部署的接线在实现及文档中说明，不启动既有动作或事件worker。

## 自动化与同步入口

- `AutomationStepRun.function_job_id` 关联持久任务。异步函数步骤首次只创建一个任务，外层状态 `waiting_function`。重复drive、worker重启或用户继续均读取原任务，不应用旧同步函数重试上限重新提交。
- 成功后把 `{output,invocationId,jobId}` 交给后续分支和动作参数映射。失败或确认取消按既有失败策略处理，未知保持等待并给原任务入口。超期不继续发起下游动作。
- 流程恢复和人工重试要检查原任务，未终结任务不能被清空并重新提交；取消流程应持久化对本流程函数任务的取消意图。
- 规则逐行条件、动作计算参数和同步写回映射需要立即值，发布/绑定校验和同步执行入口均明确拒绝 `remote_job`。界面选择自动化函数步骤→使用结果→动作步骤，贯通长计算到行为执行。
- 能力目录和机器/MCP工具区分同步invoke与异步submit/query/cancel，提供幂等声明，不能把job DTO伪装为函数output。

## 文件归属

- 任务内核代理负责 functions 模块、remote配置、models/schemas/router/service/executor/output_paths、0059后增量迁移、必要db模型导入及后台回归定义。不得运行后台测试或导入编译。
- 流程代理负责 automation 模块、contracts/functions、dynamic/rule_functions、integration/action_edits函数绑定分支、static/capabilities及machine/MCP工具、运行血缘接线与回归定义。迁移由任务内核代理统一写。
- 前端代理负责 functions 前端/API、任务面板、automationDrawer/automationPlan状态和函数选择、血缘标签。不能改backend。
- 主会话负责外部受控示例接收端、启动配置、增量应用、2K前端业务验收、跨模块审查与文档。
