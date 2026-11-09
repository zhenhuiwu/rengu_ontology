# 同步、构建助手与执行可靠性：真实前端复验

本记录是 2026-11-06 在开发机通过正常登录和真实 HTTP 后台完成的定向业务验收。主验收视口固定为 2560×1440，辅助页也核对并调整为同一尺寸。没有运行后台测试、pytest、集成/迁移测试、全量回归或模型评测。

## 1. 本轮闭环结果

| 范围 | 实际操作与结果 | 证据 |
| --- | --- | --- |
| 后台可用性 | 原 8000 未监听；通过已有虚拟环境和 `run_dev.py --api-only` 恢复，`/healthz`、`/readyz` 正常，随后登录成功。加载本轮修复后再次正常重启 API | 正常登录后的下列业务页面；最终 readyz 为 ok/db ok |
| 同步服务端分页 | 本体8 DS-001 两个对象，临时设 `syncSize=1` 进入第二页，实际请求 `sync-status?page=2&size=1`。刷新仍为第二页；前进/后退恢复页码和条数。之后恢复自动模式 | [第二页恢复](evidence/source-sync-followup/server-page2-restored-2k.png) |
| 内层保存与外层草稿 | 外层取消勾选 name 尚不保存，内层组合保存成功后，外层选择仍保留；取消外层后重开，原授权仍为四列全选 | [父草稿保留](evidence/source-sync-followup/composition-saved-keeps-parent-draft-2k.png) |
| 真实并发版本冲突 | 两个页面编辑同一视图组合。另一页先保存后，本页提交真实返回409。关联源、主键、字段和 coalesce 策略完整保留；继续编辑不丢草稿，放弃修改后读取新版本，之后可保存 | [真实409](evidence/source-sync-followup/real-version-conflict-keeps-mapping-2k.png) |
| 助手多轮与选择性保存 | OfficeDeviceView 两轮只修改说明，保留对象编码、名称、来源、主键/标题及四个属性。第二轮只替换说明中的目标短语，差异只有说明字段 | [多轮差异](evidence/source-sync-followup/assistant-multiturn-selected-description-2k.png) |
| 助手迟到成功与恢复 | 勾选说明并保存，响应完成前切到维度页。返回原对象后恢复工作修订 v2026.11.30→31 的成功回执；整页刷新仍恢复，旧建议只读且不能重应用。维度页独立草稿保留；切本体9无本体8历史 | [原会话回执](evidence/source-sync-followup/assistant-late-ack-restored-readonly-2k.png)、[跨本体隔离](evidence/source-sync-followup/assistant-workspace-isolation-2k.png) |
| 待确认动作自动到期 | 新本体10的30秒流程先进入等待人工确认，随后自动过期；原动作撤回，尝试次数1，没有外部请求/回执。处置历史以年月日时分秒记录 | [处置记录](evidence/source-sync-followup/workflow-pending-expired-withdrawn-2k.png) |
| 过期页面自动更新 | 第一条运行发现等待确认时前端停止轮询，后台撤回后页面仍显示旧状态。补上等待确认状态的轮询后，新运行自动显示已过期，无手动刷新 | [自动更新终态](evidence/source-sync-followup/workflow-expiry-auto-refresh-2k.png) |
| 问数取消与原记录复用 | 对明确对象2发起动作，创建 ACT-20261106-0003。取消弹窗仍为同一待确认记录；重新打开后确认执行，原记录直接在对话中显示成功，本体后续处理完成 | [取消保留](evidence/source-sync-followup/qa-cancel-keeps-same-staged-run-2k.png)、[刷新后成功](evidence/source-sync-followup/qa-inline-success-restored-2k.png) |
| 无重复动作/事件 | 动作中心恰好三条：两条流程撤回、一条问数成功；成功动作来源为 S0001。标准 ActionExecuted 近期恰好一条，未因取消或再次打开弹窗生成新执行 | [三条动作](evidence/source-sync-followup/action-three-records-no-duplicate-2k.png)、[一次成功事件](evidence/source-sync-followup/one-action-one-success-event-2k.png) |
| 工作空间暂停/恢复 | 新本体10实际完成暂停→启用→再暂停。暂停后流程运行/确认/继续受前后端约束，定义可编辑；不阻止查询原回执及恢复已经确认的本地效果 | [流程执行门禁](evidence/source-sync-followup/new-workspace-pause-execution-gate-2k.png) |
| 旧页面不能启动暂停空间的镜像 | 页面A加载启用状态，页面B暂停本体，A不刷新而提交更新镜像。后台真实返回409，提示本体后台任务已暂停；没有创建扫描或改写原镜像 | [旧页面409](evidence/source-sync-followup/stale-tab-mirror-paused-rejected-2k.png) |
| 暂停不阻止读取 | 最后刷新页面显示“本体同步已暂停”、更新按钮禁用；完整主镜像仍为3行，读取检查真实返回“读取成功” | [暂停后读取](evidence/source-sync-followup/paused-workspace-mirror-query-success-2k.png) |
| 问数展示字段与枚举过滤 | 新本体真实查询“显示编号id、名称name、状态status和评分score，不限制时间，不过滤状态”起初误反问状态值。修复通用枚举启发式后，同一句原问题返回全部3行，ready/standby都在，未加时间限制 | [新本体真实查询](evidence/source-sync-followup/new-ontology-real-query-all-three-2k.png) |
| 五轮普通追问及刷新 | S0004：评分>20并倒序→设备3/45、2/40；只看ready/其他不变→设备2/40；不限制状态/其他不变→3/45、2/40；整页刷新后改为评分<30→设备1/10；只显示编号和名称/保留其他条件→仍仅设备1且只有两列 | [取消状态保留阈值](evidence/source-sync-followup/qa-status-removal-keeps-score-order-2k.png)、[刷新后替换阈值](evidence/source-sync-followup/qa-refresh-threshold-replaced-2k.png)、[五轮结束](evidence/source-sync-followup/qa-five-turn-filter-projection-2k.png) |
| 真正无效值仍澄清 | 独立S0005问Status为“火星”，仍要求从ready/standby中澄清；没有执行不存在取值的查询，也不显示全局演示截止时间 | [值澄清边界](evidence/source-sync-followup/qa-real-invalid-value-clarification-no-fake-cutoff-2k.png) |
| 视图读取也完成 | 补齐同次导入视图的唯一非空id声明及四列读取授权，平台完成身份校验和3行镜像；读取检查真实成功，视图未伪装成binlog CDC | [视图读取](evidence/source-sync-followup/view-mirror-three-rows-read-success-2k.png) |

## 2. 新建验收本体及执行标识

全部由前端页面创建，不直连数据库建模或灌数据：

- 工作空间：`10 / flow-reliability-20261106 / 流程可靠性合成验收`。
- 数据连接：该空间的 `DS-001`，复用已有本机合成 MySQL `127.0.0.1:13316 / office_demo`，只读用户；密码通过本机既有合成配置填写，没有进入本记录。
- 主对象：`ReliabilityDevice`，映射 `office_device`，主键id，四列 id/name/status/score。只读授权保存后建立真实3行镜像。
- 同次导入的视图：`ReliabilityDeviceView / office_device_view`。开始时未授权，如实显示未就绪；收尾已通过唯一非空id声明、四列授权、真实3行镜像和读取检查，最终同样读取就绪。未安装CDC。
- 动作：`verify_pending_expiry / 合成待确认处置 / v3`，对象为 ReliabilityDevice，空参数，明确“确认后执行”，仅配置本体内部成功事件，没有数据库写回或 HTTP 外部系统。
- 流程：`pending_expiry_check / 待确认到期撤回验收 / v1`，有效期30秒，单个动作步骤，输入 objectId=2。
- 第一条运行：`FLOW-9ac7d62a933c4b96803f`，到期 `2026-11-06 02:28:18`，自动撤回 ACT-20261106-0001，处置历史 `02:28:20`。
- 自动刷新复验：`FLOW-d6d4239f821146e4b998`，到期 `2026-11-06 02:34:03`，自动撤回 ACT-20261106-0002。
- 对话内成功：S0001 → ACT-20261106-0003，取消后保留，确认后成功，刷新后仍成功。
- 查询：S0002保留最初错误澄清；S0003保留字段误判修复后的三行查询和普通续问旧缺陷；S0004为最终五轮通过；S0005为正确的不存在值澄清。这些历史没有被改写为成功。

本体10的任务最终留为**暂停**。本轮仅临时启动过 `app.modules.automation.worker --ontology 10` 处理上述两条流程，到期后已停止该进程及其子进程。前端5280和API8000保持运行。未改动其他现有worker，未启用本体8/9或重放旧UNKNOWN。

本体8的 OfficeDeviceView 说明保留为“合成办公设备视图，用于多轮修改与配置恢复验收。”；冲突实验中的未保存组合草稿已放弃，原读取授权保留。没有修改任何合成源行或生产业务数据。

视图建立镜像时临时启用的仍仅为本体10，完成后再次暂停。此后读取授权/源合同发生变化会使旧查询约束证明失效，后续新问应重新确认当前可见定义；不会为延续旧会话而绕过该保护。

## 3. 现场发现并补齐的执行合同

### 暂停的本体不能创建新的后台工作

原有暂停标志被worker识别，但流程发起与镜像/CDC启动入口未完整识别，可能出现先创建运行记录、worker无法执行的情况。

- 流程发起、继续、重试、补偿和确认执行前校验暂停状态；原幂等请求查询仍返回已有记录。
- 查询原回执与恢复已确认的平台效果保留入口；暂停期间不因此唤醒正向流程。
- 镜像启动/继续及 CDC 启用、恢复、重建基线、推进当前对象在后台校验；暂停、停止、诊断、读取和配置能力保留。
- 镜像前端与诊断抽屉统一禁用启动按钮，CDC前端统一禁用执行入口。不同页面的旧缓存由后台409兜底，用户可刷新读取最新工作空间状态。
- 复用工作空间生命周期共享锁与原worker状态校验，不能绕过正在进行的任务强行暂停。

### 暂停必须可逆

新增 `POST /api/ontology/v1/workspaces/{id}:pause-workers`，与原 `:resume-workers` 共用所有者校验、生命周期排他锁、行锁和审计。不扩大到服务账号或预览身份。工作空间管理页提供成对操作。存在占用时返回 `WORKSPACE_BUSY`，不覆盖在途任务。

### 等待确认也是活动状态

流程详情在 `waiting_confirmation` 时继续有界地轮询当前选中运行；到期终态停止轮询。未新增全列表轮询或后台扫描接口。

### 显示字段与普通续问

枚举取值前置规则原先将“状态status”中的中文说明当成状态值；现在识别展示字段列表及明确取消过滤的语法，仍保留“Status为不存在的值”等真实值澄清。另发现“只看……，其他不变”不匹配续问识别，未将已成功查询交给约束继承；已补上普通筛选/投影续问与“其他/其余不变”表达。此处仍只沿用同本体、同身份、同版本与权限指纹下的真实成功SQL，不从结果行或旧动作猜测约束。

澄清回答尚未执行查询，不再用全局演示截止时间冒充该本体的数据截至时间。历史快照不回写篡改。

本轮无新增表结构/迁移，无依赖变更，无需重建本体、清空数据或重做源库授权。部署时更新前后端，并按原部署方式重启API与相应worker加载代码；本体8/9等既有暂停状态不会被自动改成启用。

## 4. 定向前端检查

本轮改动后执行并通过：

- `node scripts/check-automation-plan.mjs`：暂停禁止新执行，原回执可查询；待确认继续观察、终态停止；保留原选择/上下文隔离检查。
- `node scripts/check-source-sync.mjs`：本体暂停阻止镜像入队，诊断抽屉同一门禁；保留原分页/轮询/乱序/取消检查。
- `node scripts/check-data-connection-state.mjs`：暂停下四种CDC执行操作均不调用API；原同步模式、Cron、遗留值及owner门禁继续通过。
- `npm run typecheck`：最终退出0。

枚举/续问两项新增回归案例写入既有 `test_qa_value_index.py` 和 `test_qa_structured_context.py`，按用户要求**没有执行**；实际效果以本节对应UI复验为准。

上一轮绑定、助手成功回执等内存检查未在无新代码时反复重跑；本轮补的是实际页面与真实后台交互证据。没有把代码审查或模型生成成功等同于全部业务能力通过。

## 5. 仍未覆盖的矩阵

- 源事务提交瞬间宕机、崩溃窗口中的 waiting_action/running 超期、锁竞争、调用在途、UNKNOWN、成功动作的全部保护组合，仍需受控故障验收。
- 新增 CDC 暂停门禁有源码/定向前端检查，本轮没有在本体10安装CDC或重复验收真实日志捕获；旧本体的源捕获、游标与未知记录未触碰。
- 新空间动作是本体内部事件，不替代正式第三方系统、远程算法、生产规模、任意复杂多表/组织权限验收。
- 构建助手本轮是两轮对象修改与跨页面/本体/刷新恢复，不代表无限长对话或十类模块全部组合已实测。
- S0004首次“只看ready”曾发生一次 `QA_LLM_FAILED / APIConnectionError`，原问题保留在输入框；同一句只读问题重试后成功，之后四轮及刷新也成功。连接失败的底层原因本轮没有足够证据定论，不能记为模型网络稳定性全部通过。
- 全项目其余未完成项继续按 `palantir-gap-development-plan.md` 的逐项条件推进；不以本次定向闭环将22项路线图全部标完成。

当前成果保留于本地工作树，未提交、推送或打包。

最终完整2K页面：[表与视图读取就绪、同步暂停](evidence/source-sync-followup/final-table-view-ready-paused-2k.png)。五轮查询会话S0004已保留在浏览器，数据与历史均未改写。
