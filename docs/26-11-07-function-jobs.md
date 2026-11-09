# 持久化函数任务部署与使用

平台支持三类函数。长算法由独立计算服务执行，平台保存固定版本、提交身份、任务进度与原回执，再把成功输出交给自动化流程。本文中的工作空间编号 `6`、目标名称和端口均为配置示例，部署时按实际环境替换。函数、动作及参数编码从当前能力目录取得。

## 1. 选择执行模式

| 模式 | 适用计算 | 调用与结果 |
| --- | --- | --- |
| `local` | 短小的纯表达式、判断、JSON结果整理 | 平台受限解释器立即返回 output |
| `remote_http` | 可在单次受控HTTP期限内完成的纯计算 | 获准服务同步返回 output，HTTP请求期限最高60秒 |
| `remote_job` | 长算法、批计算、外部CPU或GPU任务 | 先返回平台jobId，随后查询进度与最终result |

`local` 支持受限语法和JSON数据，带语法、步数、容器及64KiB预算。需要第三方算法库、设备驱动或GPU的实现部署到外部计算服务，通过登记目标调用。`resourceLabels` 展示部署方声明的资源能力，GPU任务需要在实际GPU环境安装算法、依赖和驱动，并提供真实计算服务。

同步 `:invoke`、函数同步测试、规则逐行条件、动作计算参数和同步写回映射都要求立即值。它们遇到 `remote_job` 时会拒绝执行，运行入口返回 `FUNCTION_ASYNC_REQUIRED`。长计算接入自动化函数步骤，待成功后再使用结果。

## 2. 增量升级与原配置

先备份平台库，保留部署配置、原加密密钥与计算服务状态目录，在既有Python环境的 `backend` 目录执行迁移。

```powershell
uv run alembic current
uv run alembic upgrade functions_0060_jobs
```

`functions_0060_jobs` 接在 `data_0059_mirror_read_snapshot` 之后。它新增 `fn_job`、本体行级隔离及索引，并给 `automation_step_run` 增加可空的 `function_job_id`。升级沿用原函数定义、发布版本、调用证据和自动化记录，前置缺失迁移随Alembic版本链应用。该迁移的降级入口拒绝丢弃持久任务证据。

任务输入和结果使用已有的 `RENGU_DS_SECRET_KEY` 加密。API与独立worker使用同一套原密钥，迁移到另一台机器时通过受控渠道同步。轮换采用已有MultiFernet方式，第一把密钥负责新加密，旧密钥继续保留在解密列表中。已有密文需要其原解密密钥。

把目标配置长期保存到部署使用的 `backend/.env` 或服务管理器的持久环境配置中。修改后按原命令正常重启API及独立worker，进程环境变量优先于 `.env`。原配置已有目标时，把新目标合并进现有JSON数组，保留仍被历史任务引用的目标与修订。

## 3. 持久登记计算目标

下面是与第5节CPU接收器配套的完整目标条目，内容可写入 `.env`。示例使用回环地址，凭据由部署方按需独立管理。

```dotenv
RENGU_FUNCTION_TARGETS='[
  {
    "ontologyId": 6,
    "key": "cpu_jobs",
    "label": "持久CPU计算",
    "revision": "cpu-v1",
    "mode": "remote_job",
    "url": "http://127.0.0.1:8898/jobs",
    "pure": true,
    "allowHttpLoopback": true,
    "networks": ["127.0.0.1/32"],
    "timeoutS": 10,
    "jobTimeoutS": 3600,
    "resourceLabels": ["cpu"],
    "inputSchema": {
      "type": "object",
      "properties": {
        "values": {"type": "array", "items": {"type": "number"}},
        "iterations": {"type": "integer"},
        "delayS": {"type": "number"},
        "fail": {"type": "boolean"}
      },
      "required": ["values"],
      "additionalProperties": false
    },
    "outputSchema": {
      "type": "object",
      "properties": {
        "sumSquares": {"type": "number"},
        "iterations": {"type": "integer"}
      },
      "required": ["sumSquares", "iterations"],
      "additionalProperties": false
    }
  }
]'
```

字段约束如下。

| 字段 | 配置含义 |
| --- | --- |
| `ontologyId` | 正整数，目标所属的真实本体编号 |
| `key`、`revision` | 目标标识与固定实现修订，同一本体内组合唯一 |
| `mode` | `remote_http`或`remote_job`，旧目标省略时采用remote_http |
| `url` | 异步服务作业集合地址，示例接收器使用/jobs |
| `pure` | 必须为true，计算服务遵守纯计算合同 |
| `networks` | 授权IP/CIDR集合，DNS解析出的地址逐一校验 |
| `timeoutS` | 单次提交、查询、取消HTTP请求上限，1至60秒 |
| `jobTimeoutS` | 整个异步任务期限上限，1至604800秒，默认3600秒 |
| `resourceLabels` | 最多16个部署标签，每项1至64个字母、数字、空格或`_.-`字符 |
| `inputSchema`、`outputSchema` | 固定输入与输出合同，输入根节点须为object |

正式远程服务使用HTTPS，并填写部署网络允许范围。仅显式开启 `allowHttpLoopback` 的回环IP允许HTTP。目标URL采用无查询串、无片段、无用户名密码的固定地址。查询和取消地址从原集合地址受控派生，平台校验DNS、TLS、修订和响应信封。

schema支持 `string/integer/number/boolean/null/object/array` 及受控的 `properties/required/additionalProperties/items/enum/description`。对象须声明 `additionalProperties:false`，数字保持JSON数字类型。函数输入与输出使用64KiB预算。示例接收器另外校验values长度1至100、iterations为1至1000000的整数、delayS在0至120之间。

需要认证时，由部署密钥管理方式提供目标的 `token`。示例接收器读取进程环境中的 `RENGU_FUNCTION_RECEIVER_TOKEN`，两端凭据须对应，前端只读取不含凭据的公开目标信息。非回环监听要求接收器令牌，并由部署层提供HTTPS入口。

目标列表从 `GET /api/ontology/v1/function-targets` 读取。编辑函数时选择目标及修订，平台把schema、bindingDigest与任务期限固定进函数版本。修改URL、网络、schema或其他绑定内容时登记新修订，继续保留旧任务依赖的原修订。

## 4. 选择一种worker部署方式

### API生命周期内运行

默认 `Settings.function_jobs_enabled=True`，对应持久配置如下。

```dotenv
RENGU_FUNCTION_JOBS_ENABLED=true
```

按常规方式启动API即可。下面命令在 `backend` 目录执行。

```powershell
uv run python run_dev.py --api-only
```

API lifespan自动启动函数任务周期循环，处理到期控制请求并接续已关联函数任务的自动化流程。常规重启后继续读取持久任务及原提交身份，提交中断通过原身份查询。函数周期循环的接续范围限于已关联函数任务的流程。

### 独立worker运行

在API的持久配置中关闭其函数周期扫描，重启API，再用相同部署配置启动专用worker。

```dotenv
RENGU_FUNCTION_JOBS_ENABLED=false
```

```powershell
uv run python -m app.modules.functions.worker --ontology 6
```

`--ontology` 限定真实本体编号，省略时枚举有效工作空间。CLI在导入应用前读取绝对路径的 `backend/.env`，启动目录推荐使用 `backend`。独立worker需要相同平台库配置、加密密钥、目标修订和网络访问权限。部署服务管理器负责进程常驻及正常重启。

本体暂停会阻止新任务外发。已有任务保留受控原状态查询与取消入口，取消终态仍可归并。启用本体后，符合权限与固定版本要求的函数流程可以继续。

## 5. 独立计算接收器与可信算法

仓库提供 `backend/scripts/function_job_receiver.py`。它使用独立SQLite状态文件保存请求、幂等身份及回执，默认在子进程执行真实CPU循环计算，最多同时运行两个计算子进程。状态目录使用持久存储，并按其请求和结果内容配置文件访问权限。

在 `backend` 目录启动示例服务。

```powershell
uv run python scripts/function_job_receiver.py --host 127.0.0.1 --port 8898 --state .local/function-jobs/cpu-jobs.sqlite3 --revision cpu-v1
```

默认计算对values中的数值平方求和，再按iterations累加。下面的输入将返回 `sumSquares=2500` 和 `iterations=100`，delayS用于控制示例执行时长。

```json
{"values":[3,4],"iterations":100,"delayS":5}
```

接入已安装的可信算法包时，通过部署命令指定可导入的入口。

```powershell
uv run python scripts/function_job_receiver.py --host 127.0.0.1 --port 8899 --state .local/function-jobs/algorithm-v2.sqlite3 --revision algorithm-v2 --implementation trusted_package.jobs:calculate
```

`trusted_package.jobs:calculate` 为部署方安装并审查的实际模块入口。调用约定是 `calculate(input, progress, cancelled)`，返回符合固定outputSchema的JSON值。`progress(number)` 报告0至100的有限数字，`cancelled()` 返回取消或截止状态，协作停止可抛出 `InterruptedError`。接收器还会监督子进程并在确认进程停止后记录取消。算法包、驱动、GPU运行环境及模块搜索路径在该计算服务中配置。

接收器重启时沿用原 `--state` 文件和对应修订，保留原requestId及回执用于查询。上面的新算法示例使用独立端口及状态文件，再登记对应的部署目标条目，原任务继续访问其原修订。`--drop-first-submit-response` 是故障验证参数，部署常规启动命令使用上面的正常参数。

远程协议采用以下操作。

| 操作 | 接收器路径与身份 |
| --- | --- |
| 提交 | POST集合/jobs，Idempotency-Key等于平台FJ请求编号 |
| 查询 | GET集合/jobs?requestId=原FJ编号 |
| 取消 | POST集合/jobs/{remoteJobId}/cancel，使用原幂等身份 |

提交信封包含 `v=1`、requestId、functionId、version、revision、input、deadlineAt。响应核对原requestId与revision，成功时才读取output并校验schema。自建计算服务遵循同键同体返回原任务、同键异体冲突、按原requestId找回任务和幂等取消要求。协议明细见实施合同。[持久化函数任务实施合同](26-11-07-function-jobs-contract.md)

## 6. 发布函数并提交任务

在函数页面选择“远程异步任务”，选择目标 `cpu_jobs` 与 `cpu-v1`。例如将单次HTTP期限设为5秒、任务期限设为120秒，均在上述部署上限内。点击保存后定义立即生效，重新读取能力目录和 `releases/current`，取得实际函数编码及固定版本。

机器调用使用Bearer API Key和 `functions:invoke`，函数白名单包含该实际编码。需要发现目录或使用MCP时同时授予 `meta:read`。人工会话沿用函数页面权限和函数治理invoke授权，创建和取消还要求可写工作空间。任务读取遵循原调用人范围及管理员权限，当前授权仍会重新校验。配置用途策略时传入真实授权的 `X-Data-Purpose`。

下列HTTP示例中的占位符由当前目录和密钥管理设施提供。

```http
POST /api/ontology/v1/functions/{functionCode}/jobs
Authorization: Bearer <API_KEY>
X-Ontology-Id: 6
Idempotency-Key: calculation-order-20261107-001
Content-Type: application/json

{
  "version": "<publishedVersion>",
  "kind": "api",
  "input": {"values":[3,4],"iterations":100,"delayS":5}
}
```

新建返回201，同一调用身份下相同幂等请求返回原任务和200，同键内容不同返回冲突。保存返回的jobId及原Idempotency-Key，持续以原任务核对结果。测试任务使用 `kind:"test"`，同样绑定明确的已发布版本。

| 方法 | 平台路径 | 用途 |
| --- | --- | --- |
| GET | /api/ontology/v1/functions/{functionCode}/jobs?page=1&size=10&status=running | 真实后台分页及状态筛选 |
| GET | /api/ontology/v1/function-jobs/{jobId} | 读取平台保存的状态 |
| POST | /api/ontology/v1/function-jobs/{jobId}:query | 主动查询原远程任务 |
| POST | /api/ontology/v1/function-jobs/{jobId}:cancel | 保存取消意图并核对原任务 |
| POST | /api/ontology/v1/function-jobs/{jobId}:resume | 恢复服务端确认从未外发的queued任务 |
| POST | /api/ontology/v1/functions/{functionCode}/jobs:lookup | 按原requestKey找回平台任务，body为`{"requestKey":"原Idempotency-Key"}` |

任务详情包含status、progress、result、原远程编号、invocationId、开始/完成时间、任务期限及allowedOperations。`GET`详情读取已保存状态，主动远程核对使用`:query`。界面按allowedOperations显示可用操作，运行血缘可由jobId关联函数调用和自动化步骤。

MCP先调用tools/list发现实际工具名。异步提交工具要求input、固定version及稳定的idempotencyKey，后续使用导出的status/query/cancel工具和原jobId。跨多次JSON-RPC请求复用同一业务幂等键。

## 7. 自动化接续长计算

在自动化编辑器配置以下顺序，并为函数和动作选择明确发布版本。

| 步骤 | 配置与取值 |
| --- | --- |
| calculate，函数 | 选择上述remote_job函数，绑定values、iterations及可选delayS |
| gate，分支 | 左值选择`calculate.output.sumSquares`，例如与数字1000进行gte比较，不满足时连接流程结束 |
| format，函数 | 选择local格式整理函数，score绑定`calculate.output.sumSquares` |
| confirm，动作 | 选择现有confirm策略动作，目标对象来自明确流程输入，参数按能力目录绑定`format.output.value`等结果 |

本地整理函数可以使用下面的受限代码，函数名按实际定义保存。

```python
def format_result(score: float) -> dict:
    return {"value": score, "label": "长计算结果"}
```

流程发起使用稳定 `Idempotency-Key`。calculate第一次创建任务后进入waiting_function，成功结果保存在该步骤的 `{output, invocationId, jobId}` 中。分支、formatter和动作通过已有步骤取值器引用output，确认动作按真实动作策略进入人工确认，由有权人员核对后执行。

流程有效期需覆盖预期的计算及人工确认时间。过期时平台保留原任务关联并请求取消当前计算，后续业务步骤受有效期门禁限制。函数成功结果消费和动作派发前重新检查原身份、函数授权及机器scope，撤权后保留成功回执并阻止继续消费。

同一规则选择自动化触发后，按规则原事件或计划上下文绑定流程输入。规则条件需要立即函数值时，选择local或remote_http。长计算后的条件放到上述gate步骤。

## 8. 未知、取消与恢复

- `unknown` 表示原提交或控制结果需要核对。保持原jobId及幂等键，使用原任务`:query`，缺少jobId时先按原requestKey调用`:lookup`。远端not_found仍需核查原请求是否实际执行。
- `cancel_requested` 表示取消意图已保存，继续查询原任务。以最终`cancelled`确认取消，以`succeeded`读取真实成功结论，取消与成功竞态按已核验终态归并。
- 首次外发前平台提交持久claim，崩溃后按原请求身份查询。恢复按钮只适用于服务端确认从未外发的queued任务，unknown保留原查询路径。
- 自动化取消使用`POST /api/ontology/v1/automation-runs/{runId}:cancel`。当前函数任务保存取消意图，确认终态后归并流程取消；原业务动作待确认、在途或结果未知时，先处置该原动作。
- 函数明确failed或确认cancelled后，按流程失败策略处理。显式重试核对原任务终态并保留历史，成功业务动作继续使用原动作编号和回执。
- API或worker正常重启后沿用平台库、原加密密钥、部署目标与修订。按任务详情、函数调用编号和流程运行编号核对当前状态。
- 计算服务自身丢失运行进程时，原计算归属需要核实。接收器对归属不明的遗留运行返回503，平台保留unknown；已保存终态继续按原requestId返回。算法自身的检查点和恢复策略由该计算服务提供。

示例接收器的一个状态目录对应一套固定revision与implementation，变更算法使用新目录、新修订并保留原服务。示例计算在一个受控子进程内完成，可信入口须自包含，不自行派生其他进程。例如需要使用PyTorch DataLoader时采用`num_workers=0`。需要分布式子任务、进程树或GPU集群调度的算法，应由对应计算平台实现本协议，并在取消确认前终止其全部相关工作。接收器的任务状态持久化不等同于算法检查点恢复。

已有纯计算输出需要业务写入时，通过已定义动作及其确认、幂等、回执与对账链路执行。函数服务与平台的业务数据访问继续遵守HTTP API/MCP授权边界。[AI集成指南](AI-INTEGRATION.md)
