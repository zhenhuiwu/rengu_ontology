# 给另一台电脑 AI 的保留数据增量升级说明

日期：2026-11-05。目标是在现有仁谷本体平台上接入本轮代码及新增迁移，保留既有本体、定义、源数据、连接配置和历史执行记录。先读仓库 [AGENTS.md](../AGENTS.md) 与 [AI-INTEGRATION.md](AI-INTEGRATION.md)。流程功能与处置合同见 [持久化流程编排](26-11-05-persistent-automation.md)。

平台升级完成后，每个已有本体如何判断哪些保留、哪些补充、如何调整生命周期／多表／动作与流程，以及当前标准未知事件回填阻断，按[已有本体适配指南（给维护AI执行）](26-11-05-existing-ontology-adaptation-ai-guide.md)逐项处理；不要把平台迁移与逐本体配置调整混为重建本体。

## 已知状态与边界

开发机已对现有 `rengu_ontology` 数据库成功执行过 `automation_0054_persistent_flows`、`functions_0055_invocation`、`data_0056_mirror_composition` 增量升级。另一台电脑必须以自己的 Alembic 当前版本为准；此记录不是那台电脑已升级或业务验收通过的证据。

AI-02 人工评测用例与结构化 `expectedPlan` 评分本次无新增迁移，复用原评测题/运行 JSON 存储；同步相应评测代码及前端后沿既有方式加载服务即可，不重灌题库。入口与时间/过滤/动作目标及完整类型参数、不可判定、旧题兼容合同见[评测增量说明](26-11-05-qa-evaluation-contract.md)。本机两条用例已实际保存并刷新恢复，均为“未运行”；不将配置落库当作评分通过，也不因升级自动启动付费模型评测。

- 不 `drop` 旧表，不删库、建新库替代升级，不跑清空脚本，不重新灌演示数据或源数据，不修改既有 `.env` 的连接与密钥。
- `auto_ontology` 原有数据与定义保持原位，不重新初始化、清库或导入种子。AI 修改功能的代码更新不等于重建原本体。
- 运行时读取、验证与业务处置只通过 UI、HTTP API 或 MCP；不直连平台库、业务库或源库查询业务数据。
- 不输出、复制到工单或提交 `.env`、API Key、连接密码、内部事件令牌。不把另一台电脑的秘密配置覆盖成本机配置。
- 本轮不运行后台 pytest、全量回归、集成测试或迁移测试。真实增量升级是部署操作；不要把反复升级、降级、清库称为测试。

## 先核对代码与进程

在目标仓库先记录 `git status --short`；保留已有未提交改动，不执行 `reset --hard`、强制检出或覆盖整个工作区。通过现有交付方式同步本轮改动，遇到冲突逐文件合并，尤其保留目标机的部署配置。不要为同步代码打包或提交秘密文件。

核对以下新增模块和入口均已到位：

- `backend/app/modules/automation/` 的定义、计划校验、执行器、路由、worker 和规则绑定。
- `backend/app/db/models.py` 登记自动化模型；`backend/app/api.py` 挂载本体 API。
- `backend/app/modules/integration/worker.py` 登记 `automation.resume`；原事件和定时规则接线保留。
- 前端 `api/automations.ts`、`AutomationDrawer.vue`、规则触发方式的流程绑定编辑器。
- 新迁移文件及其真实 revision ID，如下一节。不要手工建同名表绕过 Alembic。

部署前沿用目标机既有备份与维护流程，正常停止会消费任务或发出外部写入的旧 API/worker 进程，记录启动方式。不要根据模糊进程名批量终止无关服务；不要重建达梦/MySQL CDC、重新镜像全表或重置已有外部事件映射。

## 执行新增迁移

在目标机仓库 `backend` 目录，复用现有 Python 3.12 / uv 环境及原数据库配置：

```powershell
uv run --no-sync alembic current
uv run --no-sync alembic heads
```

本轮线性链尾为：

```text
admin_0053_governance_policy
  -> automation_0054_persistent_flows
  -> functions_0055_invocation
  -> data_0056_mirror_composition
```

确认代码没有额外未知分支后执行一次：

```powershell
uv run --no-sync alembic upgrade data_0056_mirror_composition
uv run --no-sync alembic current
```

若目标机版本早于 0053，以上命令也会顺序运行前置迁移；先阅读这些尚未执行的迁移，不能假定只会执行这三份新增文件。若目标机已有更高版本或出现多个 head，先对照实际版本链处理，不能用 `stamp head` 冒充执行完成。

0054 只新增 `automation`、`automation_run`、`automation_step_run` 及本体范围、索引、强制 RLS 和作用域角色授权。0055 只新增 `fn_invocation` 及对应约束、索引、RLS 和授权；原函数定义及计数保留。0056 仅给 `external_read_binding` 追加可空 `supplementary` 和独立 `composition_version`，不会修改原生绑定版本、源结构签名或 CDC 代次/游标。三份迁移的 `downgrade()` 均拒绝自动丢弃证据或配置；出错时保留错误和现状，不自动降级、删表或重跑种子。

镜像主对象的多来源配置沿用当前读取授权，不重新镜像、不解除绑定、不改源表。组合配置通过自己的 CAS 版本更新；保存页面会检测组合配置变化，旧语义不能静默重放。派生属性只读，已有源写回授权列不能被补充映射覆盖，见[对象组合说明](26-11-05-object-composition.md)。

运行中的环境不要用会自动同步依赖的检查命令。优先直接执行既有虚拟环境程序，或使用 `uv run --no-sync`；依赖安装按锁文件在维护窗口单独处理。本轮开发机曾误触同步损坏 SQLAlchemy，已从缓存只恢复锁定的 2.0.55 单包并完成导入检查；此记录不要求其他机器重新安装依赖。

如果同名表已由人工提前创建导致迁移冲突，停止并核对该表来源与现有数据，不删除它“重来”，也不直接改 Alembic 版本标记。

## 更新前端并恢复服务

使用目标机已有依赖和前端部署方式；先在 `frontend` 目录运行轻量检查：

```powershell
npm run typecheck
node scripts/check-automation-plan.mjs
```

发布环境再沿现有流程生成并部署前端产物；开发环境使用既有 Vite 启动方式。正常启动 API 后，重启原 integration worker 以加载每分钟兜底任务。若需要指定本体的两秒恢复 worker，在 `backend` 目录启动：

```powershell
uv run --no-sync python -m app.modules.automation.worker --ontology 8
```

`8` 只是命令示例，必须替换为目标机 UI/API 已确认的真实本体数字 ID。不要猜编号。省略参数会遍历本体，不应在仅获准处理单一本体时使用。Windows 后台服务进程用 `Start-Process -WindowStyle Hidden`，保留原日志与服务管理方式。

更新 worker 可能继续已有可推进游标；不要通过批量点击运行、确认或重试来验证服务启动。已有结果未知的动作只查询原回执和人工对账，不能盲目重发。

本轮另修正动作未知事件：QUEUED不再生成ActionOutcomeUnknown；真实外部尝试后UNKNOWN才在原收据事务保留unknownEvent与既有outbox的`action.outcome_unknown`任务。这项无新增迁移，使用既有integration worker的action.dispatch恢复未尝试通知；通知失败从原动作“恢复本体后续处理”显式恢复，不重发业务请求。通知固定原事件身份、发生时间及标准事件/订阅合同摘要，合同缺失或变化时停止待核查；不要删除历史事件、重放旧快照或手工把FAILED改SUCCESS。历史误发排队Unknown保持历史证据，不能视为真实外部未知。

## 通过真实入口验收

先用 UI 或 HTTP 检查健康、当前工作空间、能力目录和当前修订。所有业务请求显式带 `X-Ontology-Id`；人用原登录会话，机器用现有权限范围内的 Bearer Key，不用 `X-Demo-As` 或身份预览参数。

在「规则与自动化 → 流程编排」确认目录、分页、现有定义与版本锁可读；检查动作与函数候选确实来自当前本体。构建助手应在当前页面读取可信原定义，展示可勾选 diff；版本变化返回 409，保留要求并重新读取，不能强制覆盖。

只有在目标环境已授权的业务范围内，才发起一条明确的流程或采用定义修改。核对运行编号、固定版本、每步结果和最终状态。保存定义或发布变化后重新读取能力目录与 `releases/current`；CDC、外部事件与旧快照不自动重放。

验收至少分别记录待确认、明确失败、未知、外部成功但本地效果待恢复等实际遇到的状态；未出现的故障不能写成已验证。截图和 HTTP 结果应移除秘密信息。无需真实写入的环境只记录只读检查，明确标注未实测执行与恢复，不制造假成功。

## 交付记录

向接手人报告实际代码版本、升级前后 Alembic revision、重启的具体服务、真实本体 ID、已做的静态/只读检查、实际运行编号及未验证边界。保留目标机原有未提交改动；不要自动推送、打包、清理数据或改变源库连接。
