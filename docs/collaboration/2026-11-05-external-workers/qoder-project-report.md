# Q1 后端第一批报告：数据接入合同与执行链阻断定位

| 项目 | 内容 |
| --- | --- |
| 会话 | Q1 / Qoder「了解这个项目」，DeepSeek-Flash-1017 最大 |
| 审计范围 | 数据源同步方式与 CDC/达梦权限合同；自动化流程、事件、外部动作的真实调用链 |
| 报告时间 | 2026-11-05 |
| 审计性质 | **仅静态审计；所有复现步骤均未执行；待 Codex 审阅** |
| 源码基线 | 当前未提交工作树（行号以本次读取时为准；未改任何源码） |

已按任务书先读：`AGENTS.md`、`docs/AI-INTEGRATION.md`、同目录 `README.md` / `communication.md` / `two-worker-plan.md`、`docs/palantir-gap-development-plan.md` 的 `priority-current` 与第 10 节历史基线、`docs/26-11-05-priority-business-verification.md`、`docs/26-11-05-assistant-memory-time-verification.md`、`docs/26-11-05-persistent-automation.md` 及相关执行链源码。

本轮边界：未访问业务 HTTP/MCP/数据库/源库；未读 `.env`、凭据、令牌或连接串；未运行 pytest、前端脚本、构建、类型检查、lint、迁移或依赖同步；未启动/停止/重启 API、worker、容器或同步任务；未执行动作、规则、事件或重放 UNKNOWN；未提交、推送、暂存或切换分支。当前 303 项未提交/未跟踪成果保留原状，本轮唯一写入为本报告。

## 一、结论摘要

| 编号 | 结论 | 分类 | 是否执行阻断 |
| --- | --- | --- | --- |
| P1-A | 数据连接页隐藏 `sync_mode` 后，历史非 CDC 连接无法从页面切换为 CDC；且保存遗留的 `定时增量` 会被后端 `422 MIRROR_SCHEDULE_INVALID` 拒绝，已有连接甚至无法正常改名称/负责人/密码 | **真实源码缺陷** | 是（数据接入配置链） |
| P1-B | 非达梦（当前可达的是 MySQL）镜像定时配置允许非 owner 保存，但调度执行与 CDC 入口均要求 owner；保存成功后的计划必然失败 | **真实源码缺陷（权限入口不一致）** | 是（保存后运行链） |
| P2-1 | 流程停在 `waiting_confirmation` 且已过 `expiresAt` 时，没有自动/可用的终态转换：确认被 409 拒绝且事务回滚，`resume` 又回到原状态，`expire` 补偿入口因状态不是 `expired` 不可用 | **真实源码缺陷** | 是（流程恢复/期限） |
| P2-2 | 事件 `eventId` 精确重放返回 `deduped:false`，与 `docs/AI-INTEGRATION.md` 承诺的 `deduped:true` 相反；测试把当前语义固定为 false | **真实合同缺陷（文档 vs 实现/测试）** | 否（集成语义误判，不直接阻断执行） |

未发现其他同时满足“用户可遇到、当前源码可证明、不是旧清单已修问题”的执行链缺陷。机器动作 `stage()` 的“先校验后查幂等重放”列为待验证假设，见第四节，不计入上述可靠问题。

## 二、P1 数据接入合同（Codex 可直接定案）

### 2.1 当前代码实际合同

#### 2.1.1 数据源创建/修改

入口：[backend/app/modules/data/router.py:138](backend/app/modules/data/router.py#L138)、[backend/app/modules/data/router.py:151](backend/app/modules/data/router.py#L151)

| 项目 | 当前事实 |
| --- | --- |
| 方法/路径 | `POST /api/data/v1/datasources`；`PUT /api/data/v1/datasources/{ds_id}` |
| 权限 | `connections:manage`（[router.py:35-36](backend/app/modules/data/router.py#L35)） |
| 达梦 owner 边界 | 达梦且 `mode != 手动` 时，非 `owner` 返回 `403 FORBIDDEN`“只有工作空间所有者可启用镜像定时同步”（[router.py:144-145](backend/app/modules/data/router.py#L144)、[router.py:153-154](backend/app/modules/data/router.py#L153)）。该条件覆盖 `定时全量` 与 `实时（CDC）`，不只是定时任务 |
| 非达梦 owner 边界 | 当前 create/update **没有**同样的 owner 校验；MySQL `定时全量` 也可由具备 `connections:manage` 的非 owner 保存 |
| 字段 | `name`、`type`、`host`、`port`、`database`、`user`、`password?`、`compat_mode`、`database_mode`、`erp_system`、`app_id`、`ssl`、`owner`、`mode`、`cron`；修改时密码留空 = 不修改；改主机/端口/用户名且不填密码 → `422 DS_PASSWORD_REQUIRED` |
| `mode` 枚举 | `定时增量` / `定时全量` / `实时（CDC）` / `手动`（[models.py:44-48](backend/app/modules/data/models.py#L44)） |
| `mode` 默认值 | API 模型默认 `定时增量`（[schemas.py:117](backend/app/modules/data/schemas.py#L117)）；前端新建表单 `blank()` 默认 `实时（CDC）`（[Connections.vue:370](frontend/src/pages/data/Connections.vue#L370)） |
| 达梦/MySQL 的 `mode` 实际可保存值 | `手动`、`定时全量`、`实时（CDC）`。`定时增量` 会在 `next_slot()` 抛 `422 MIRROR_SCHEDULE_INVALID`（[mirror_scheduler.py:28-36](backend/app/modules/data/mirror_scheduler.py#L28)），create/update 都会调用（[service.py:164-166](backend/app/modules/data/service.py#L164)、[service.py:241-243](backend/app/modules/data/service.py#L241)） |
| `cron` | 仅 `定时全量` 需要有效五段 Cron；`手动`/`实时（CDC）` 不校验 Cron。`定时全量` 的 Cron 无效同样返回 `422 MIRROR_SCHEDULE_INVALID` |
| 保存副作用 | 达梦/MySQL 保存时按 `mode` 计算 `sync_next_run` 与 `mirror_schedule_actor`；`手动`/`实时（CDC）` 为 `None`。把 `mode` 从 CDC 改为非 CDC 会自动暂停该源所有 CDC 订阅，保留游标并发布元数据（[service.py:253-257](backend/app/modules/data/service.py#L253)）。保存不会自动安装或启用 CDC |
| 返回 | `DatasourceOut.sync` 包含 `mode`、`cron`、`cronText`、`window`、`cursorField`、`nextRun`、`mirrorScheduleEnabled`（[schemas.py:36-43](backend/app/modules/data/schemas.py#L36)、[service.py:94-102](backend/app/modules/data/service.py#L94)） |

**直接 API 的额外陷阱**：`POST /datasources` 对达梦/MySQL 不传 `mode` 时使用默认 `定时增量`。非 owner 达梦先返回 403；owner 达梦和 MySQL 会进入 `next_slot()` 并返回 422。也就是说，API 默认值本身不是达梦/MySQL 可保存值。

#### 2.1.2 受控只读绑定与 CDC

入口：[backend/app/modules/data/governed_router.py:43](backend/app/modules/data/governed_router.py#L43)、[backend/app/modules/data/cdc_router.py:172](backend/app/modules/data/cdc_router.py#L172)

| 项目 | 当前事实 |
| --- | --- |
| 权限（绑定/CDC） | `connections:manage` + `object-types:manage` + `ontology_role == owner`（[governed_router.py:36-40](backend/app/modules/data/governed_router.py#L36)） |
| 绑定保存 | `PUT /external-read-bindings/{code}`，`version` 必填；读取列必须来自已发布对象的公开映射、包含真实主键；同来源/同字段/同唯一键原样保存返回 `changed:false`，不提升绑定版本、不使 CDC 失效（同文件后半段的幂等判断） |
| 实际绑定变化 | 必须该对象 CDC 处于暂停/未启用（`require_paused`，[external_cdc.py:66-70](backend/app/modules/data/external_cdc.py#L66)）；保存后绑定版本变化，CDC 需要重新计划并重建基线 |
| CDC 状态版本 | `GET /external-read-bindings/{code}/cdc` 返回的 `version` 是**绑定 `lock_version`**，不是 CDC 订阅版本；另有 `subscriptionVersion`、`restartRequired`、`recoveryAction`、`sourceGeneration`、`bootstrapFenced`（[cdc_router.py:144-168](backend/app/modules/data/cdc_router.py#L144)） |
| 计划/安装 | `POST .../cdc/plan`、`.../cdc/install` 必须先 `require_paused`；`plan` 生成/保留 `generation`，绑定或结构变化则产生新代次并保留 `retiredCaptures`；`install` 必须带与当前计划一致的 64 位 `planDigest`，否则 `409 CDC_PLAN_REQUIRED` / `CDC_PLAN_CHANGED`（[cdc_router.py:197-271](backend/app/modules/data/cdc_router.py#L197)） |
| 启用/恢复 | `enable`/`resume` 要求已安装、触发器模式已具备 `bootstrapFenced`、绑定版本匹配；并硬性要求 `source.sync_mode == 实时（CDC）`，否则 `409 CDC_MODE_REQUIRED`（[cdc_router.py:279-286](backend/app/modules/data/cdc_router.py#L279)） |
| 其他错误 | `CDC_INSTALL_REQUIRED`、`CDC_BOOTSTRAP_REQUIRED`、`CDC_ACTIVE`、`CDC_REINITIALIZE_REQUIRED`、`MIRROR_BUSY`、`CDC_UPGRADE_REQUIRED`、`CDC_BINDING_CHANGED`、`CDC_STRUCTURE_CHANGED`、`CDC_PRIMARY_UNSUPPORTED`、`CDC_SOURCE_UNSUPPORTED`；版本不一致统一 `409 VERSION_CONFLICT` |
| 源授权 | 仅达梦/MySQL 可建外部只读绑定；达梦 TLS 当前被拒；视图只能声明唯一键后镜像同步，不能订阅 binlog；绑定列必须来自公开对象映射且包含主键；`context()` 每次重读源结构与绑定签名（[external_cdc.py:80-104](backend/app/modules/data/external_cdc.py#L80)） |
| 必须保留的保护 | 达梦 owner 边界；绑定版本/签名；CDC 暂停后才能改绑定或全量；`generation`、`retiredCaptures`、源捕获游标、`bootstrapFenced`、`restartRequired`；不得通过去掉权限、自动重建基线或自动 enable 来“修复”入口 |

#### 2.1.3 推荐前端恢复方案（供 C1/Codex 定案）

1. **表单恢复 `sync.mode`**：仅在类型为 `达梦 DM8` 或 `MySQL` 时显示“同步方式”；选项只给 `手动`、`定时全量`、`实时（CDC）`。不要提供 `定时增量` 作为新可选项。
2. **遗留 `定时增量` 处理**：编辑已有连接时，如果 `selected.sync.mode === '定时增量'`，表单显示只读警示“历史同步方式，已不受后端支持，请改选手动/定时全量/实时（CDC）后保存”，并禁止以该值提交。这样避免当前“只改名称也 422”的死路。
3. **`cron` 联动**：`定时全量` 显示五段 Cron 输入并做前端五段校验；`手动`/`实时（CDC）` 隐藏或禁用 Cron。保存仍发送 `mode` 与 `cron` 两个字段（`writeBody()` 已经发送，[Connections.vue:415-419](frontend/src/pages/data/Connections.vue#L415)）。
4. **owner 边界**：`达梦 DM8` 且当前用户不是 owner 时，`定时全量`/`实时（CDC）` 选项禁用，并提示“只有工作空间所有者可启用镜像定时同步或 CDC”；`手动` 保留。不要移除后端 `router.py:144/153` 的校验。
5. **MySQL 权限对齐**：Codex 先裁决 P1-B；若采用“所有镜像源非手动模式均需 owner”，则前端对 MySQL 也禁用这两个选项；若保留现状，则至少不要把 MySQL 定时计划显示为“已配置可用”。
6. **CDC 流程**：保存 `实时（CDC）` 只改变数据源设置，不自动安装/启用。保存后仍走“检测 CDC 能力 → 预览 → 安装 → 启用”；现有按钮的 `selected.sync.mode !== '实时（CDC）'` 门禁应保留（[Connections.vue:637](frontend/src/pages/data/Connections.vue#L637)、[Connections.vue:640-641](frontend/src/pages/data/Connections.vue#L640)）。CDC 弹窗第 620 行的提示应改为指向恢复后的模式控件，而不是让用户找一个不存在的入口。
7. **错误呈现**：对 `403 FORBIDDEN`、`422 MIRROR_SCHEDULE_INVALID`、`409 CDC_MODE_REQUIRED` 分别显示可操作原因；不要吞掉后端错误或自动改用其他模式。

### 2.2 P1-A：隐藏 `sync_mode` 导致历史非 CDC 连接无法切换，且保存会被 422 拒绝

**分类：真实源码缺陷。** 影响程度：高（数据接入配置链）。已由 C3 #1 独立确认“主要是既有非 CDC 连接无法从现页切模式”；本节补全了后端实际合同。

**现场证据**

- 前端表单模型含 `mode`，编辑时从 `d.sync.mode` 回填，提交时 `writeBody()` 发送 `mode`（[Connections.vue:369](frontend/src/pages/data/Connections.vue#L369)、[Connections.vue:381](frontend/src/pages/data/Connections.vue#L381)、[Connections.vue:415-419](frontend/src/pages/data/Connections.vue#L415)）。
- 但模板抽屉里**没有同步方式控件**，并明确写着“连接页不再要求配置同步方式或频率”（[Connections.vue:677-710](frontend/src/pages/data/Connections.vue#L677)，特别是 [Connections.vue:709](frontend/src/pages/data/Connections.vue#L709)）。
- 保存链路：`saveReal()` → `updateDatasource(id, writeBody())`；后端 `DatasourceService.update()` 对达梦/MySQL 调用 `next_slot(body.mode, body.cron)`（[service.py:241-243](backend/app/modules/data/service.py#L241)）。`next_slot()` 只接受 `手动`、`定时全量`，`实时（CDC）` 返回 None；`定时增量` 直接 `422 MIRROR_SCHEDULE_INVALID`（[mirror_scheduler.py:28-36](backend/app/modules/data/mirror_scheduler.py#L28)）。
- CDC 启用要求 `source.sync_mode == 实时（CDC）`（[cdc_router.py:284-286](backend/app/modules/data/cdc_router.py#L284)）；前端对应按钮在模式不是 CDC 时禁用（[Connections.vue:637](frontend/src/pages/data/Connections.vue#L637)、[Connections.vue:640-641](frontend/src/pages/data/Connections.vue#L640)）。
- CDC 弹窗提示“请先编辑数据源，将同步方式保存为实时（CDC）”（[Connections.vue:620](frontend/src/pages/data/Connections.vue#L620)），但编辑表单没有可改该值的控件。

**触发条件与未执行复现步骤**

1. 选择一个已存在的达梦或 MySQL 连接，其 `sync.mode` 为历史 `定时增量`（种子/历史数据中存在；`backend/seeds/json/system/DATASOURCES.json` 可定位此类记录）。
2. 打开“编辑”，只修改负责人、名称或密码，点击保存。
   - owner + 达梦：后端进入 `next_slot(定时增量)` → `422 MIRROR_SCHEDULE_INVALID`；
   - 非 owner + 达梦：先被 `router.py:153` 挡住 → `403 FORBIDDEN`；
   - 任意有 `connections:manage` 的 MySQL 用户：进入 `next_slot` → `422 MIRROR_SCHEDULE_INVALID`。
3. 或选择一个非 CDC 连接下的对象，打开“同步计划 → 配置 CDC”：提示先改数据源模式，但页面没有该控件；`启用 CDC`/`恢复消费`/`重新初始化` 始终禁用。

以上步骤均**未执行**，仅按当前源码推演。

**实际行为 vs 应有行为**

- 实际：用户无法从页面把既有非 CDC 连接改为 CDC；遗留 `定时增量` 连接改任何字段都可能 422；CDC 弹窗给出不可完成的指令。
- 应有：页面提供明确的同步方式选择；历史 `定时增量` 被引导迁移到后端支持的值；非 owner 的达梦选项被禁用并解释原因；CDC 启用前不允许静默绕过模式校验。

**影响**

- 既有连接无法正常维护（名称、负责人、密码等），错误信息也不会告诉用户该改 `mode`。
- 无法从 UI 启用 CDC；已有绑定/CDC 能力在页面上不可达。
- 不造成数据损坏或重复外发；后端权限与版本保护仍然有效。

**最小完整修复建议**

- 前端：按 2.1.3 恢复 `sync.mode`/`cron` 控件、遗留值拦截、owner 禁用与错误提示。候选文件：`frontend/src/pages/data/Connections.vue`（C1）。
- 后端：可选地在 `DatasourceService.update()`/`next_slot()` 的错误中给出 `details.field = "mode"` 与允许值，便于前端定位；不改权限、不改枚举、不自动改历史记录。候选文件：`backend/app/modules/data/service.py`、`backend/app/modules/data/mirror_scheduler.py`（Q1，待 Codex 分配）。
- 不需要迁移；不清理/重灌历史连接。

**已核对的相关记录与仍存在原因**

已核对 `docs/26-11-05-priority-business-verification.md` 第 4、13 条与 `docs/palantir-gap-development-plan.md` 的 `priority-current`：第 4 条只覆盖“派发前重新检查期限”，第 13 条只覆盖“流程已进入 expired 后的补偿入口”；均不涉及本项数据连接模式入口。当前树中 `Connections.vue` 仍无模式控件，`service.py` 仍会拒绝 `定时增量`，所以问题仍在。

### 2.3 P1-B：MySQL 镜像定时配置可由非 owner 保存，但调度执行要求 owner

**分类：真实源码缺陷（权限入口不一致）。** 当前 UI 因 P1-A 无法直接改模式，所以是**潜伏缺陷**；一旦恢复模式控件就会成为用户可操作路径。

**现场证据**

- create/update 的 owner 校验只针对 `达梦 DM8`（[router.py:144-145](backend/app/modules/data/router.py#L144)、[router.py:153-154](backend/app/modules/data/router.py#L153)）。
- MySQL 的 create/update 同样会计算 `sync_next_run` 并写入 `mirror_schedule_actor = actor`（[service.py:164-166](backend/app/modules/data/service.py#L164)、[service.py:241-243](backend/app/modules/data/service.py#L241)）。
- 调度执行时调用 `authorize(user)`，其要求 `ontology_role == owner`（[mirror_scheduler.py:58-67](backend/app/modules/data/mirror_scheduler.py#L58)、[governed_router.py:36-40](backend/app/modules/data/governed_router.py#L36)）；失败时把运行标记为 failed“同步已暂停或调度身份权限失效”（[mirror_scheduler.py:96-104](backend/app/modules/data/mirror_scheduler.py#L96)）。
- `docs/AI-INTEGRATION.md:231` 明确写“达梦以外的数据源如果启用了镜像定时同步，只有工作空间 owner 能操作”，与当前 create/update 校验不一致。

**触发条件与未执行复现步骤**

1. 非 owner 用户具备 `connections:manage`，且目标 MySQL 连接已有 owner 配置的只读绑定/对象。
2. 通过恢复后的模式控件（或直接 API）把该连接保存为 `定时全量` 并填写 Cron。
3. 保存成功；列表/详情可能显示定时计划已配置；调度周期到达后，`_scheduled_object_locked()` 以该非 owner 身份执行 `authorize()` 失败，运行记录失败；对象数据不会同步。

以上步骤均**未执行**。

**影响**

- 配置状态与实际可运行性不一致；非 owner 以为已启用定时同步，实际每轮失败。
- 不造成越权数据读取或写入：调度入口的 owner 校验仍然拦截；影响是误导和重复失败记录。

**最小完整修复建议（Codex 先定权限合同）**

- 推荐：create/update 对**所有可启用镜像定时的数据源**（至少达梦、MySQL）统一要求 `mode != 手动` 时 `owner`，错误码仍为 `403 FORBIDDEN`，文案区分“镜像定时同步 / CDC”。前端同步禁用非 owner 选项。
- 备选：保留服务端现状，但前端必须明确显示“该配置仅 owner 可执行”，且不允许非 owner 把它保存成可用状态；不推荐让调度器以任意非 owner 身份运行。
- 候选文件：`backend/app/modules/data/router.py`、`backend/app/modules/data/service.py`（Q1）；`frontend/src/pages/data/Connections.vue`（C1）。无迁移。
- 必须保留：owner 边界、达梦既有保护、源授权与绑定校验；不能靠去掉调度 `authorize()` 来“修复”。

**已核对记录与仍存在原因**

`docs/AI-INTEGRATION.md:231` 与 `backend/README.md` 的部署说明均表达 owner-only，但当前 `router.py` 只对达梦执行；当前树没有 MySQL owner 校验，也没有把该限制前移到保存阶段。旧报告未列出该项。

## 三、P2 自动化/事件/外部动作执行链

### 3.1 P2-1：流程停在 `waiting_confirmation` 超过有效期后没有终态转换

**分类：真实源码缺陷。** 影响程度：中高（流程恢复与期限）。

**真实调用链**

1. `AutomationService.start()` 在创建运行时写入 `expires_at = started_at + validitySeconds`（[service.py:146-152](backend/app/modules/automation/service.py#L146)）。
2. 当前步骤是动作时，`advance()` 进入 `if step.action_run_id:` 分支（[runner.py:243](backend/app/modules/automation/runner.py#L243)）。动作状态为 `staged` 时，`action_result()` 返回 `"confirmation"`，`advance()` 只把运行设为 `waiting_confirmation` 并返回（[runner.py:294-296](backend/app/modules/automation/runner.py#L294)）。
3. `advance()` 的流程期限检查在 `if step.action_run_id:` 分支**之后**（[runner.py:311-318](backend/app/modules/automation/runner.py#L311)），只对“还没有动作记录”的下一步执行；因此等待确认的动作不会在这里转为 `expired`。
4. 自动恢复 worker 的 `ready` 条件要求当前动作不在 `staged`/`approving`/`unknown`，否则不选中该运行（[worker.py:31-38](backend/app/modules/automation/worker.py#L31)），所以没有周期扫描会把 `waiting_confirmation` 超期运行改成 `expired`。
5. 用户在流程内确认时，`svc.confirm()` → `_submit()` → `preflight()` → `preflight_action()` 最后执行 `check_flow_deadline(run.expires_at)`（[execution.py:540-547](backend/app/modules/integration/execution.py#L540)）；超期抛 `409 AUTOMATION_EXPIRED`。由于 `SessionDep` 只有正常返回才提交、异常回滚（[session.py:84-96](backend/app/db/session.py#L84)），动作仍保持 `staged`，流程仍是 `waiting_confirmation`。
6. `resume` 接口允许 `waiting_confirmation`（属于 `ACTIVE`）并把状态设为 `running`（[router.py:189-196](backend/app/modules/automation/router.py#L189)）；下一次 `drive` 又走第 2 步，回到 `waiting_confirmation`，没有期限检查。
7. `compensate` 接口只允许 `failed` 或 `expired`（[router.py:224-228](backend/app/modules/automation/router.py#L224)）；`expired_compensation` 也要求 `run.state == "expired"`（[router.py:126-132](backend/app/modules/automation/router.py#L126)）。因此流程既不能进入 `expired`，也不能使用过期补偿。
8. 前端 `canResume` 不含 `waiting_confirmation`（[AutomationDrawer.vue:187-195](frontend/src/pages/ontology/parts/AutomationDrawer.vue#L187)），模板中“继续流程”按钮对该状态实际禁用；“确认执行此动作”会触发第 5 步的 409。

**触发条件与未执行复现步骤**

1. 创建/启用一个 `validitySeconds > 0` 的流程，步骤为动作且执行策略需要人工确认。
2. 发起运行并到达 `waiting_confirmation`，在页面保持该动作不确认，等待超过 `expiresAt`。
3. 在流程详情点击“确认执行此动作”。
   - 预期观察：接口返回 `409 AUTOMATION_EXPIRED`；页面刷新后运行仍为 `waiting_confirmation`；动作仍为“待确认”；`expiredCompensation` 不出现；“执行补偿”不可用。
4. 也可尝试点击 `:resume`（若前端门禁被绕过）：运行短暂变为 `running`，下一次 `drive` 又回到 `waiting_confirmation`。

以上步骤均**未执行**，仅按源码推演。实际错误文案可能由前端统一错误组件呈现。

**实际行为 vs 应有行为**

- 实际：超期后流程停在非终态；确认被拒绝且不改变状态；`resume` 无效；过期补偿入口不可用；只有先在动作中心撤回该待确认动作，worker 才会把它当作失败/补偿路径处理（且要求用户具备动作中心管理权限）。
- 应有：正向流程超过有效期后应进入明确的终态（`expired`），停止后续外发；对尚未发送的待确认动作应显式关闭/撤回并保留记录；已成功且配置补偿的步骤仍可按安全条件进入过期补偿。不能把“未发送”当成“未知”，也不能自动重发。

**影响**

- 流程进入操作死区：用户看到“等待人工确认”但无法确认，也无法使用文档中的过期补偿入口；跨权限（规则管理 vs 动作中心管理）时可能无人能推进。
- 不会自动发出外部请求，也不会误标成功；数据风险低，但恢复链不完整，属于可复现的流程阻断。

**最小完整修复建议**

- 在 `advance()` 处理 `step.action_run_id` **之前**增加“正向期限已到”的分支，或在 worker 增加超期扫描；仅当当前动作没有外部调用痕迹（无 `WritebackCall` 的 `QUEUED`/`CLAIMED`、无 `attempt>0`、无 UNKNOWN）时：
  1. 将待确认动作以明确原因显式撤回/关闭（保留原动作记录、幂等键、日志；不调用外部）；
  2. 将当前步骤与流程置为 `expired`，保留 `expires_at`、历史和其他步骤；
  3. 使 `expired_compensation` 可识别“已撤回且从未发送”的动作，或将其视为已结算后再判断补偿；
  4. 若动作已 queued/claimed/executing/unknown/succeeded，则不能自动过期，保持等待/未知并按原对账路径处理。
- 不要用“删除动作/流程记录”或“强制重发”实现；不要延长原期限；不要改变 `compensation` 的显式配置要求。
- 候选文件：`backend/app/modules/automation/runner.py`、`backend/app/modules/automation/worker.py`、`backend/app/modules/automation/router.py`；可能涉及 `backend/app/modules/dynamic/service.py` 的撤回/状态服务与对应测试。无迁移。
- 需要补充的定向验证（未来）：真实等待确认超期、确认 409、`resume` 循环、过期补偿、动作带并发排队/未知时的拒绝路径。

**已核对记录与仍存在原因**

`docs/26-11-05-priority-business-verification.md` 第 4 条只修复“准备/远程函数/源锁等待后、HTTP 或源事务真正发送前重新检查期限”；第 13 条只实现“流程已经是 expired 后的安全补偿入口”。两者都假设超期状态已产生，没有覆盖 `waiting_confirmation` 的终态转换。`docs/26-11-05-persistent-automation.md` 的状态表列出 `expired`，但未说明如何从 `waiting_confirmation` 自动/显式到达。当前源码仍无该转换。

### 3.2 P2-2：事件 `eventId` 精确重放的 `deduped` 返回值与集成合同相反

**分类：真实合同缺陷（文档 vs 实现/测试），非执行阻断。** 影响程度：中（外部集成语义）。

**真实调用链**

- `receive()` 先锁定 `event.ingress.id:{eventId}`，计算信封哈希；若同 `eventId` 已存在且信封一致，返回 `{"eventId": previous.code, "deduped": previous.outcome == EventOutcome.deduped}`（[ingress.py:118-124](backend/app/modules/event/ingress.py#L118)）。
- 因此：
  - 第一次正常入站（事件实际 `pending/partial/...`）：响应 `deduped:false`；
  - 用完全相同的 `eventId` + 相同信封重放：仍返回 `deduped:false`（没有第二次事件，确实幂等）；
  - 只有“新 eventId + 相同 dedupKey 命中窗口”被平台判为 `EventOutcome.deduped` 时，才返回 `deduped:true`（去重键路径见 [ingress.py:154-173](backend/app/modules/event/ingress.py#L154)）。
- 测试明确固定了当前语义：[test_event_ingress.py:96](backend/tests/test_event_ingress.py#L96) 断言首次 false；[test_event_ingress.py:118](backend/tests/test_event_ingress.py#L118) 断言精确重放仍 false；[test_event_ingress.py:128-129](backend/tests/test_event_ingress.py#L128) 断言新 eventId 命中 dedupKey 时为 true。
- 但 `docs/AI-INTEGRATION.md:557` 写“同一 `eventId` + 同一信封返回 `{\"eventId\":\"...\",\"deduped\":true}`”，`:887` 的 AI 验收清单也要求“重复提交得到 `deduped:true`”。

**触发条件与未执行复现步骤**

1. 用合法 API Key/事件令牌入站一次事件，记录 `eventId` 和完整信封。
2. 原样再次 `POST /internal/v1/events`。
3. 当前实现返回 HTTP 200、事件不重复，但 `deduped:false`；文档承诺 `deduped:true`。
4. 对照组：换一个新的 `eventId`、保留相同 `dedupKey`，第二次才会返回 `deduped:true`。

以上步骤均**未执行**。

**影响**

- 按文档实现的 AI/自动化客户端可能把精确重放当作“未被去重”，从而生成新 `eventId` 重试；若事件类型没有 dedupKey 或去重窗口已过，就可能产生第二次业务处理。
- 平台对精确 `eventId` 不会产生第二条事件，因此不是平台内数据一致的直接阻断；风险主要在外部集成方的幂等判断和指标/审计语义。
- 这不是本轮新发现的执行代码错误，而是**必须由 Codex 定案的合同语义**：当前测试与文档互相矛盾。

**最小完整修复建议（二选一，由 Codex 定案）**

- 方案 A（文档优先）：同 `eventId` + 同信封也返回 `deduped:true`；为区分“eventId 重放”与“dedupKey 命中”，增加 `replayed:true` 或 `dedupedBy:"eventId"|"dedupKey"` 字段；同步更新测试与 AI-INTEGRATION。
- 方案 B（实现优先）：保留 `deduped:false`，在文档明确“精确 eventId 重放不会产生新事件，但 `deduped` 只表示 dedupKey 窗口命中”，并新增 `replayed` 字段；同步修正 AI-INTEGRATION 的两处承诺与验收清单。
- 无论哪种，不要删除原事件或改变 `EVENT_ID_CONFLICT`（同 ID 不同信封必须继续 409）。
- 候选文件：`backend/app/modules/event/ingress.py`、`backend/tests/test_event_ingress.py`、`docs/AI-INTEGRATION.md`。无迁移。

**已核对记录与仍存在原因**

最近业务记录没有涉及 `deduped` 字段语义；旧清单第 14 条是“排队阶段误发 ActionOutcomeUnknown”，与本项无关。当前测试仍断言精确重放为 false，文档仍写 true，所以合同不一致仍在。

## 四、已核对但未列为可靠问题的路径

以下均为本轮读取源码/文档后未升级为问题的项，避免重复旧清单已修内容：

| 路径 | 核对结论 |
| --- | --- |
| 排队 vs 未知 | `dispatch_phase()` 只在 `ActionStatus.unknown` 且存在 `QUEUED`/`CLAIMED` 派发记录时返回 waiting；`ACT29` 证据已说明排队不再误发 `ActionOutcomeUnknown`（[execution.py:495-507](backend/app/modules/integration/execution.py#L495)）。本轮未发现新的源码缺口 |
| Flow 派发期限 | HTTP 真正发送前、源数据库写入入口均再次 `check_dispatch_deadlines`（[execution.py:549-603](backend/app/modules/integration/execution.py#L549)、[source_database.py:625-693](backend/app/modules/integration/source_database.py#L625)）；属于已修内容，未重复报告 |
| 流程动作独立重提 | `_automation_retry_reason` 阻止从动作中心独立重提流程步骤（[service.py:573-580](backend/app/modules/dynamic/service.py#L573)）；属于已修内容 |
| 未知结果事件恢复 | `retain_unknown_notice` / `apply_unknown_notice` 保留原事件合同、不重发业务写入（[execution.py:63-173](backend/app/modules/integration/execution.py#L63)）；未发现新的可靠缺口 |
| 规则动作来源复核 | `validate_rule_dispatch()` 校验冻结规则、命中、告警、事件/定时来源及期限（[rule_dispatch_guard.py:26-101](backend/app/modules/dynamic/rule_dispatch_guard.py#L26)）；未发现新的可靠缺口 |
| 事件投递重试/顺序 | 自动重试预算、人工处置、对象顺序前驱检查已有实现（[delivery.py:216-275](backend/app/modules/event/delivery.py#L216)、[delivery.py:683-730](backend/app/modules/event/delivery.py#L683)）；本次除 P2-2 外未发现新的代码证据问题 |
| 事件订阅人工处置 | `:dispose` 支持 retry/supplement/received/skipped，并保留原传输证据（[exceptions.py:370-430](backend/app/modules/event/exceptions.py#L370)）；不作为缺陷 |
| 机器动作同键重放 | **待验证假设，未列入可靠问题**：`ActionService.stage()` 对 `source.type == 手动` 先 `validate_launch()`，之后才查幂等重放（[service.py:970-1009](backend/app/modules/dynamic/service.py#L970)）。若首次动作成功后目标对象被删除/当前提交条件不再满足，同 `Idempotency-Key` 重放可能先被校验拒绝，而不是返回原记录。当前看不出是否是有意的安全前置；未执行验证，故不列为缺陷，交 Codex 决定是否需要专项复核 |

## 五、已实现但未验收 / 本轮未验证

- **全部复现步骤未执行**：包括同步方式保存、达梦 owner/非 owner、MySQL 定时计划、CDC 检测/预览/安装/启用/暂停/恢复、流程超期确认/继续/补偿、事件同 `eventId` 重放。报告中的“实际行为”均为当前源码静态推演，不是业务实测。
- 未验证前端实际控件/错误提示/禁用状态的渲染；未验证 `SessionDep` 回滚在真实页面的用户可见结果（源码合同见 `backend/app/db/session.py`）。
- 未验证真实达梦/MySQL 源、真实 CDC 游标、真实外部接收端、真实 worker 重启恢复、真实并发与权限撤销。
- 未运行任何后台测试、前端构建、类型检查、lint、迁移或依赖同步；未查看 `.env` 或任何凭据。
- 本轮只写本报告；当前工作树的大量未提交成果（包括数据接入、自动化、事件相关改动）保持原状。

## 六、候选修改文件（仅供 Codex 分配，不是修改授权）

| 问题 | 后端候选（Q1） | 前端候选（C1） | Codex 需先定的合同 |
| --- | --- | --- | --- |
| P1-A | `backend/app/modules/data/service.py`、`backend/app/modules/data/mirror_scheduler.py`（错误 details/默认值，若需要） | `frontend/src/pages/data/Connections.vue`（恢复模式/Cron、遗留值、owner 禁用、CDC 提示） | `mode` 默认值、遗留 `定时增量` 的迁移/提示、错误文案与 `details` 字段 |
| P1-B | `backend/app/modules/data/router.py`、`backend/app/modules/data/service.py`（owner 校验/文案） | `frontend/src/pages/data/Connections.vue`（非 owner 选项禁用） | 是否把 owner 限制扩展到 MySQL；不得移除调度/CDC 的 owner 校验 |
| P2-1 | `backend/app/modules/automation/runner.py`、`backend/app/modules/automation/worker.py`、`backend/app/modules/automation/router.py`（必要时 `dynamic/service.py`） | `frontend/src/pages/ontology/parts/AutomationDrawer.vue`（状态/按钮/过期提示） | 超期时待确认动作的关闭语义；是否允许过期补偿；不得重发或删除证据 |
| P2-2 | `backend/app/modules/event/ingress.py`、`backend/tests/test_event_ingress.py` | — | `deduped` 的权威语义及新增字段；同步修改 `docs/AI-INTEGRATION.md` |

本报告不构成源码修改、迁移、测试或业务调用授权。等待 Codex 审阅并分配实施文件。

---

# 七、第一批修复交付（2026-11-05）

依据：`docs/collaboration/2026-11-05-external-workers/qoder-project-fix1.md` 与 `data-sync-contract.md`。严格按定案实施，**未运行任何后台测试或运行检查**（未执行 pytest、模块导入/编译、ruff、构建、类型检查、迁移、业务 HTTP/MCP、数据库、源连接、CDC、服务/worker 操作，未读凭据，未提交/推送）。

## 7.1 精确改动

| 文件 | 改动 |
| --- | --- |
| `backend/app/modules/data/router.py` | 导入 `DsSyncMode`；create/update 的非手动 owner 校验由只判断达梦改为达梦/MySQL 统一判断（[router.py:144-145](backend/app/modules/data/router.py#L144)、[router.py:153-154](backend/app/modules/data/router.py#L153)）。保留 `MANAGE`（`connections:manage`）依赖、`FORBIDDEN` 错误码与 403 状态；错误文案改为“只有工作空间所有者可启用镜像定时同步或实时（CDC）”。未删除调度/绑定/CDC 执行端 owner 检查 |
| `backend/app/modules/data/schemas.py` | 仅在 `DatasourceCreate` 增加 after validator：达梦/MySQL 且 `mode` 未显式提供时设为 `手动`（[schemas.py:141-146](backend/app/modules/data/schemas.py#L141)）。未修改 `_DsWriteBase` 默认值或 `DatasourceUpdate`；其他数据源类型默认值保持原样 |
| `backend/app/modules/data/mirror_scheduler.py` | 仅修改无效模式文案为“数据同步方式仅支持手动、定时全量或实时（CDC）”（[mirror_scheduler.py:32](backend/app/modules/data/mirror_scheduler.py#L32)）；`MIRROR_SCHEDULE_INVALID`、Cron 校验、时区算法与 `next_slot()` 行为未变 |
| `backend/app/modules/event/ingress.py` | `receive()` 的既有 eventId 精确重放分支直接返回 `deduped: true`（[ingress.py:124](backend/app/modules/event/ingress.py#L124)）。未改变事件持久化、`EventOutcome`、去重窗口、订阅、信封哈希、锁顺序、本体隔离或 `EVENT_ID_CONFLICT` |
| `backend/tests/test_event_ingress.py` | 仅修正受合同影响的既有断言：同 eventId 精确重放 `deduped:true`（[:118](backend/tests/test_event_ingress.py#L118)、[:144](backend/tests/test_event_ingress.py#L144)）；并发重放/同 dedupKey 新 eventId 均为 true（[:226](backend/tests/test_event_ingress.py#L226)）。首次入站、窗口过期、永久去重及失败场景断言未改 |

调用者核对：`receive()` 的直接调用者为 `backend/app/modules/data/cdc_events.py`、`backend/app/modules/integration/action_effects.py`、`backend/app/modules/integration/emitter.py`，均忽略返回的 `deduped` 字段，不使用它改写持久化或投递；无其他调用者受影响。`DatasourceCreate` 的既有测试构造均为 `PostgreSQL` 或显式 `mode=手动`，本次 POST 默认值修改未改变这些输入；`DatasourceUpdate` 未改。

## 7.2 兼容性说明

- **POST 新建**：达梦/MySQL 未传 `mode` 时保存为 `手动`，不自动启动定时/CDC；其他类型仍使用原默认值。
- **显式旧值**：显式传 `定时增量` 不会被转换；owner 会在保存时收到 `422 MIRROR_SCHEDULE_INVALID`，非 owner 按合同在入口收到 `403 FORBIDDEN`。
- **PUT**：保持整表单提交合同；未改变旧连接的模式，也不会因为本批修改而自动暂停旧 CDC 源。旧 `定时增量` 仍需用户显式改选合法值后保存。
- **权限**：手动连接保持既有 `connections:manage` 页面权限；达梦/MySQL 的非手动模式统一前移到 create/update 入口 owner 校验。调度、受控绑定、CDC 的执行端 owner 校验保留，未改为其他 actor 或提升权限。
- **CDC 保护**：保存模式仍不等于安装/启用；`CDC_MODE_REQUIRED`、计划摘要、暂停、绑定版本、代次、水位与 bootstrap fencing 均未改动。
- **事件响应**：首次正常入站仍 `deduped:false`；同 eventId + 同信封精确重放返回 `true` 且原事件状态不变；新 eventId 命中 dedupKey 窗口仍 `true`；同 eventId 不同信封仍 `409 EVENT_ID_CONFLICT`；未新增响应字段。
- **未改范围**：未修改自动化期限/流程 `waiting_confirmation` 分支、dynamic 模块、迁移、表结构、前端或其他 backend 文件。

## 7.3 未验证边界

- 未运行任何后台测试或运行检查；上述断言修改未经实际执行验证。
- 未实际调用 HTTP/MCP、数据库或源库，未验证达梦/MySQL 非 owner 的真实 403、POST 省略 mode 的真实持久化、旧值 422 文案、事件重放响应与并发行为。
- 未验证真实 CDC 安装/启用、事件投递、外部动作、流程恢复或前端控件；不含前端改动。
- 未执行编译、导入、lint 或格式检查；仅做源码/diff 静态核对。

本轮仅修改上述五个 backend 文件并追加本报告；未提交、未推送、未清理工作树。等待 Codex 复核；不自动接下一任务。

---

# 八、第二批修复交付：等待确认流程超期持久退出（2026-11-05）

依据：`docs/collaboration/2026-11-05-external-workers/qoder-project-fix2.md`。本批只改 `backend/app/modules/automation/runner.py`、`backend/app/modules/automation/worker.py` 并追加本报告；未改 automation 以外源码、dynamic/service、router、前端、模型/迁移或测试。**未运行任何后台测试/pytest、模块导入/编译/检查/ruff、全量回归、集成/迁移、HTTP/MCP、数据库/源库、真实动作/事件/CDC、模型、依赖同步；未读凭据、未控制服务/worker、未清理/重置/提交/推送。** 当前工作树中 automation 模块两文件为未跟踪成果（`git status` 显示 `??`），本批直接编辑，未暂存。

## 8.1 精确改动

### runner.py

- 新增 `_expired_forward()`：仅正向且 `expires_at` 非空并已到当前执行时钟（[runner.py:29-30](backend/app/modules/automation/runner.py#L29)）。
- 新增 `_linked_action()`：要求动作 `review_snapshot.automation` 与当前 `run/step/phase/version` 完全一致；不满足时不能自动撤回（[runner.py:33-37](backend/app/modules/automation/runner.py#L33)）。
- 新增 `_pending_action_trace()`：动作行锁后检查 `deleted_at`、`ext_ref`、`result_code`、`unknown_reason`、`fail_reason`、`elapsed_ms`、`retry_count`、`finished_at`、`withdraw_reason`、`reconcile_*`、`retried/retry_of`、`review_snapshot` 的 `unknownEvent`/`localEffects`，以及任意 `WritebackCall`（write/query）和 `ReconcileTask`。只有全部为空才返回 None（[runner.py:40-72](backend/app/modules/automation/runner.py#L40)）。
- 新增 `_withdraw_expired_pending()`：仅用于证据空白的 staged/approving；将 ActionRun 置 `withdrawn`，写 `withdraw_reason`、`finished_at`，用 `ActionRunRepo.add_log` 追加系统期限日志；步骤/流程置 `expired`，错误码 `AUTOMATION_EXPIRED`，步骤/流程均有完成时间，步骤 history 追加 `expiredWithdrawal` 记录（[runner.py:75-103](backend/app/modules/automation/runner.py#L75)）。未调用任何外部适配器或 `ActionService.confirm`，未修改 ACTION_TRANSITIONS。
- 新增 `_block_expired_pending()`：保留原动作与全部证据不变，仅把流程/步骤置 `blocked_access`，错误码 `AUTOMATION_EXPIRY_EVIDENCE_CONFLICT`，错误文案明确“不能按期限自动撤回，请人工核查；不会重发或自动补偿”（[runner.py:106-114](backend/app/modules/automation/runner.py#L106)）。
- 修改 `advance()` 的 `step.action_run_id` 分支：先按动作行锁重读 `ActionRun`（`with_for_update` + `populate_existing`），再检查期限、状态与关联；满足条件才走撤回/阻断，否则继续原有 `action_result`/`dispatch_phase` 分类（[runner.py:323-348](backend/app/modules/automation/runner.py#L323)）。原有 `executing`、queued/claimed、unknown、succeeded、failed、本体效果待恢复等分支未改写。

### worker.py

- 新增 `expired_confirmation` 候选条件：`AutomationRun.state == "waiting_confirmation"`、`phase == "forward"`、`expires_at` 非空且已到期、当前 `ActionRun.status in (staged, approving)`（[worker.py:31-37](backend/app/modules/automation/worker.py#L31)）。
- 将该条件并入现有 `ready` 的当前动作分支（[worker.py:38-45](backend/app/modules/automation/worker.py#L38)）。未改变每运行非阻塞 `locked_run`、工作空间范围、`Semaphore(4)` 并发上限、现有 queued/manual 候选和 `drive()` 调用。

## 8.2 锁与事务顺序

1. worker 先在只读会话中筛出到期候选，不持有 flow/action 事务锁。
2. `drive()` → `advance()` → `locked_run(blocking=False)`：先尝试获取既有 `automation.run.{code}` advisory 锁并锁 `AutomationRun` 行；拿不到即返回，由下一轮扫描重试。
3. 在流程锁内读取 `step_rows`，再按 `step.action_run_id` 对 `ActionRun` 行执行 `FOR UPDATE` 重读；顺序为**流程锁 → 动作行锁**，与流程确认入口一致，不反序。
4. 动作行锁后重新检查状态、`review_snapshot.automation` 关联、当前游标/阶段与到期时间；再查询写调用/查询调用、对账任务和结果痕迹。
5. 证据空白：设置 ActionRun `withdrawn`、`withdraw_reason`、`finished_at`，通过 `ActionRunRepo.add_log` 在同一事务追加动作日志；设置步骤/流程 `expired`、`AUTOMATION_EXPIRED`、完成时间与步骤 history。`drive()`/worker 的事务统一提交。
6. 存在任何矛盾或派发痕迹：动作状态与证据原样保留，仅流程/步骤进入 `blocked_access` 阻断；不写 ActionRun 日志、不触发补偿、不重发。
7. 动作行锁后若状态已改变（例如并发确认已转为 executing/unknown/succeeded/failed），不进入超期分支，继续原有 `action_result`/`dispatch_phase` 分类；不覆盖在途、未知或成功结果。

## 8.3 状态与安全边界

| 场景 | 处理 |
| --- | --- |
| 正向、已到期、当前步骤动作 staged/approving、关联匹配、无任何写/查询/结果/未知/效果/对账痕迹 | 系统撤回 ActionRun（保留 id、runId、幂等键、输入、确认/来源与历史），步骤/流程 `expired`，错误码 `AUTOMATION_EXPIRED`，有完成时间；不调用外部 |
| 同上但存在任意 WritebackCall/ReconcileTask、回执、结果码、耗时/重试、终结/对账字段、unknownEvent/localEffects 或关联不匹配 | `blocked_access` + `AUTOMATION_EXPIRY_EVIDENCE_CONFLICT`；原动作与证据不动；不重发、不自动补偿；worker 不再自动选中 |
| 动作已 executing/unknown/succeeded/failed/withdrawn/reconciled | 不进入超期分支，按原 `action_result`/`dispatch_phase` 处理；不覆盖原结论 |
| 补偿阶段 | 不应用正向期限分支；补偿仍按原显式配置与预检处理 |
| 前序已成功且配置显式补偿 | 当前撤回动作经既有 `action_result` 视为 failed；`expiredCompensation` 仍按原有“所有动作/在途证据”核查后给人工入口；期限不延长、不自动补偿 |
| API 确认恰好先遇期限 | 保持原 409/事务回滚；标准 worker 随后可持久落 `expired`；未在异常路径偷偷 commit，未把 GET 改为执行入口 |
| 没有运行 worker | API 不会独立自动扫描；到期候选只能由标准 worker 或人工 resume 触发持久推进，部署依赖如实保留 |

## 8.4 未验证边界与未来业务复验（均未执行）

以下步骤仅作为未来真实验收清单，**本轮全部未执行**：

1. 无确认等待超期：构造正向流程、staged 动作、期限已到；启动标准 worker，核对动作 `withdrawn`、动作日志、步骤/流程 `expired`、完成时间与 history。
2. 并发确认：API 确认与 worker 同时到达；核对行锁顺序、最终状态不双写、不重复外发；若已 executing/unknown/succeeded，流程不被超期覆盖。
3. 已有派发痕迹：为 staged/approving 动作预置 WritebackCall/回执/未知/本地效果或对账任务；核对 worker 只进入 `blocked_access` + `AUTOMATION_EXPIRY_EVIDENCE_CONFLICT`，动作与证据保持、不补偿、不重发，且下一轮扫描不再反复选中。
4. 原 UNKNOWN 不动：已有 unknown 动作及排队/对账任务不被本分支撤回或改写。
5. 安全补偿：前序成功步骤配置显式补偿，当前步骤超期撤回后，核对 `expiredCompensation` 可用且补偿仍受原动作/在途证据门禁；原期限不变，不自动补偿。
6. worker 停止/重启：到期候选在 worker 重启后被重新选中并推进；每个运行仍受非阻塞 flow 锁、工作空间范围与并发上限约束。
7. 无 worker 部署：API 确认仍按原 409/回滚，不声称 API 可独立自动扫描。

本批未改动自动化测试文件；未运行任何后台检查/测试，不能将上述推演写成实测通过。等待 Codex 复核；不自动接下一任务。

## 8.5 fix2 复核补丁：ACTIVE 到期候选与秒级展示

依据 `qoder-project-fix2-review.md`，只补两个已确认问题，保留 8.1–8.4 的持锁、证据检查与状态边界。

1. **到期候选扩展到外层 ACTIVE**：删除 `expired_confirmation` 中固定 `AutomationRun.state == "waiting_confirmation"` 的条件，改为在既有外层 `AutomationRun.state.in_(ACTIVE)` 范围内匹配：正向、`expires_at` 已到、当前步骤关联 `ActionRun.status in (staged, approving)`（[worker.py:31-36](backend/app/modules/automation/worker.py#L31)）。因此可恢复以下持久中断窗口：
   - `advance` 首次创建 staged 动作后已提交 `waiting_action`，尚未进入下一轮 `waiting_confirmation`；
   - API `resume` 已提交 `running`，BackgroundTasks drive 尚未执行或中断。
   仍不扫描 blocked_access/blocked_unknown/终态运行，不纳入 UNKNOWN/成功/失败动作；不改变每运行非阻塞 flow 锁、工作空间范围、并发上限或 runner 的动作行锁与证据检查。
2. **秒级展示**：`_withdraw_expired_pending` 的人类可见 `withdraw_reason`、ActionRun 日志文本中的期限、`step.history.at`、`step.history.expiresAt` 改用 `app.core.schema._fmt_dt_seconds`（项目时区、年月日时分秒，[runner.py:75-104](backend/app/modules/automation/runner.py#L75)）。`run.expires_at`、`run.finished_at`、`step.finished_at`、`record.finished_at` 等数据库 datetime 与所有期限比较保持原值/原算法；没有做全局 ISO 替换，也没有改其他旧 history。

未验证边界新增（均为未来业务复验，**本轮全部未执行**）：

- `waiting_action + staged` 中断后，标准 worker 能选中并落 `expired`；
- `running + staged`（resume 中断）同上；
- 已有派发痕迹的 `blocked_access` 运行不会被本候选反复扫描；
- 动作日志/withdraw_reason/history 的时间显示为年月日时分秒，数据库字段仍为 datetime。

本轮只改 `runner.py`、`worker.py` 并追加报告；未运行任何后台测试/检查、未做业务/DB/凭据/服务操作、未提交推送。
