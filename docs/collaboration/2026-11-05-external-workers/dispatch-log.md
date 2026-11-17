# 双助手实际派发与审阅记录

日期：2026-11-05，北京时间。只保留Cursor agent1前端与Qoder「了解这个项目」后端；不操作其他四会话。

| 任务 | 已发送内容 | 实际观察 | 尚未证明 |
| --- | --- | --- | --- |
| C1 前端修复批次1 | [cursor-agent1-fix1.md](cursor-agent1-fix1.md)：失败不覆盖新草稿；公开会话临时失败保留恢复指针。仅四个明确frontend文件及本人报告 | 已收本人 completed 及真实 Cursor stop completed；Codex 已核当前共享状态代码及调用者，并各执行一次指定的两个内存检查，均通过 | 真实页面和网络故障业务复验未执行；不能说整项助手验收通过 |
| C1 前端修复批次2 | [cursor-agent1-fix2.md](cursor-agent1-fix2.md)：运行切换、关闭确认不撤回、规则事件筛选与迟到响应。仅三个源码及两个定向检查 | 已交付并独立核源码、重跑两个指定检查退出0；运行选择和关闭卡符合合同，规则执行门禁发现遗漏 | 整批未通过复核；真实页面未验收 |
| C1 第二批复核补充 | [cursor-agent1-fix2-review.md](cursor-agent1-fix2-review.md)：执行中搜索不能解除确认门禁。仅QaConversation及一个定向检查 | 已交付；Codex核对独立列表/执行状态及控件门禁，并仅重跑check-qa-inline-action退出0 | 仅源码/内存检查通过；真实页面未验收 |
| C1 前端修复批次3 | [cursor-agent1-fix3.md](cursor-agent1-fix3.md)：达梦/MySQL同步方式、Cron、旧值和owner门禁 | 已交付；Codex核代码并重跑唯一检查退出0，同步方式/旧值/owner及异步门禁符合合同；Cron额外限制需补齐 | 整批待Cron兼容补丁复核，真实页面未验收 |
| C1 第三批复核补充 | [cursor-agent1-fix3-review.md](cursor-agent1-fix3-review.md)：只做五段格式检查，完整语法由现有后端校验 | 已交付，Codex核删除自写解析且名称语法原样提交，受控422保留输入；仅重跑该项检查退出0 | 仅源码/内存检查通过；真实页面未验收 |
| Q1 后端合同核查批次1 | [qoder-project-backend1.md](qoder-project-backend1.md)：同步模式、CDC和DM owner合同，以及最多两个有源码证据的执行阻断；先只写本人报告 | completed及报告已收到；Codex独立核对数据保存/调度/CDC、流程期限、事件入站调用链 | 仅源码合同审计，未实测；不能说功能已经修复 |
| Q1 后端修复批次1 | [qoder-project-fix1.md](qoder-project-fix1.md)，按[data-sync-contract.md](data-sync-contract.md)修改同步权限、POST默认方式、模式错误说明、事件重放响应及受影响旧断言 | 已交付；Codex逐文件对照修改前快照及调用者，符合定案 | 未运行任何后台检查/测试/真实调用，不能说运行通过 |
| Q1 后端修复批次2 | [qoder-project-fix2.md](qoder-project-fix2.md)：无派发痕迹的待确认流程到期退出 | 已交付并对照快照核源码；持锁重读/证据保护符合合同，但扫描候选漏崩溃窗口，已退回补齐 | 整批尚未通过静态复核；无后台运行验证 |
| Q1 第二批复核补充 | [qoder-project-fix2-review.md](qoder-project-fix2-review.md)：ACTIVE中的到期待确认恢复候选及新增时间展示 | 已交付；Codex独立核候选外层ACTIVE范围及秒级展示，主保护保持；静态复核通过，当前无后续派发 | 未运行后台检查/真实业务验证；不得称自动恢复运行通过 |

各项均明确要求完成后通过本地`notify`发送本人任务号，不自动开始下一批。Codex通过消息箱接收，避免反复查看窗口。原生文件观察的三份历史报告与本次真实 Cursor Stop 回调分开记录。

## 本轮实际接收与复核（北京时间 22:32 后）

- C1 人工通知事件 `54f955c46c1624464db28fb4ce5d331ee88fed8697cdfb23b316094fc5601eab`：2026-11-05T14:31:13.916Z，completed。
- 同批真实 Cursor stop 事件 `fa9607ecdcb9075d48471771af9f021c05bdb8e6774bcf1ac7f6f03f2f307549`：2026-11-05T14:31:22.886Z，generation=`8a414206-91d2-4422-8e24-755cebb36840`。最终报告摘要 `9d3ff422a60fead2167cf09ff27499ba2051b0a76d88344b066a91ccac880caf`。两条通知只对应同一批交付，不重复计数。
- Codex 已核 `useQaSession.ts` 的有效请求与空草稿恢复判断，及 `useAgentChat.ts` 的404专属清除指针；原世代号与取消保护仍在。
- Codex 实际执行 `node scripts/check-qa-session-context.mjs`、`node scripts/check-agent-state.mjs`，退出码均0。受控 promises／依赖检查，没有真实 HTTP、模型或数据库调用，不能替代浏览器复验。
- 此时Q1后端报告尚未收到；后续已接收并按下节处置。C1第二批发出后转回消息箱，不持续观察窗口。
- 后续 `report_available` 的摘要仍为上述 `9d3ff4…`，只消费为重复候选，不算第二批完成。接收任务提示已更新到 fix2，避免下次唤醒重复派单。

## 后端报告接收与合同处置（北京时间 22:45 后）

- Q1 completed事件 `a9adac2f87bb46b70bc8cddc0d26973018b446298171e884ec58df42b22a6995`，2026-11-05T14:41:03.442Z；报告摘要 `70f29d2a95efb55c643dbd5b46ce67f9d710b797d5e5c02d94c77b1b44fcd4e3`。是首轮审计交付，不是后端修复完成。
- Codex独立确认：隐藏同步方式使既有非CDC源无法改选；旧定时增量会被next_slot拒绝；MySQL非owner可保存计划但调度authorize要求owner；事件同ID精确重放响应与AI-INTEGRATION承诺相反。
- 已定案并派发Q1第一批修复，唯一五个backend文件见工作单；POST省略mode默认手动只作用于达梦/MySQL新建，避免改动PUT或既有CDC配置。事件只修响应布尔值，不改原持久outcome、不增加字段。源码修改前五文件快照保存在本机临时目录`rengu-ontology/q1-fix1-before`。
- 已确认 waiting_confirmation 超期期限检查被动作分支提前返回绕过，worker排除staged，confirm异常会回滚；这是源码可证的恢复缺口。但自动关闭必须核对原动作锁、在途证据、终态与补偿，单独定案，未授权本批顺手修改。
- 首轮报告的所有业务复现均未执行。未运行后台测试、模块导入/编译、真实连接、CDC或事件调用。C1第二批继续原工作单，不因Q1合同已出就插入并发前端改动。

## C1第二批独立复核与退回

- 手工completed事件 `693bc57c987d6301b384e100ed6b1d022db7a73406ba386b37494736e3be965e`，2026-11-05T14:45:12.017Z；同批真实stop事件 `252684bc7abaa1166b09e20fe9428b32e4038a9f86b42eb83778cf836e1b90fc`，generation=`cc21ff8d-bb3b-44df-8f23-1860c0d3ea3b`，最终报告摘要`ab68169f1fdd9b916d523e8e11a1658ecf7d52fc39979104d82fc81f6e3eb4e4`。两条通知按同批去重。
- Codex实际执行check-automation-plan.mjs与check-qa-inline-action.mjs，均退出0；自动化脚本有一条非组件onBeforeUnmount警告，未为此扩大修整夹具。
- 静态复核发现检查遗漏：confirmRule执行中loadRuleEvents仍可启动并增加ruleSeq，列表finally清掉ruleBusy，原执行未结束却能再次确认，且旧结果被作废。只读源码可证，业务重现未执行，不声称已经发生重复外部写入。
- 已退回C1补独立执行门禁和穿插搜索的受控promise场景；仅QaConversation.vue与check-qa-inline-action.mjs，完成后只跑这一项受影响检查，不重复其他已通过检查。不提前派Connections页面任务，不与本批互改。

## 后续交付复核（北京时间22:54后）

- Q1 fix1 completed事件`4e97a6304795978857de855eea05a3422571620cb9e7c224574e34f6faa6242a`，2026-11-05T14:52:08.795Z，报告摘要`d10f0cedbb18017126287845e0ac50f1bf910103e9dbd4da31224f66bbad40c5`。对照五文件修改前快照：两处owner检查、Create专属省略mode处理、一条错误说明、一处重放响应及三个旧断言；无额外业务逻辑/表结构变更。直接receive调用者未使用返回deduped改写持久状态。仅静态核对，未运行后台代码。
- C1 fix2-review completed事件`82d59925e45cbdaebe02a6bcbae0cc3bee9d6f03f02dfd9a3aa6914b93514c85`，2026-11-05T14:55:18.089Z，报告摘要`383d68b4ee234b8e1e94ae16c3220b0159f2c5b10fc4e70c2981a0cd8df484a6`。独立列表/执行状态与序号已分开，搜索/分页/换规则/重复确认不能解除同次执行门禁，执行中禁止关闭，跨上下文迟到隔离保留。Codex只重跑受影响check-qa-inline-action，退出0；未重复自动化检查。
- 同批stop回调`0f5a7a1d0da3caa42b93a5198c435b1475f3093bf5436d9aa5150016eee311c5`，generation=`d3927def-b046-4fa1-a264-ed9723800b6b`，报告最终摘要`aadb35ee2ed8f2663bc4200bca8bf09ed5a3d98aecec31318eb506f8e8c5ff90`。仍是fix2-review，不计为fix3交付。
- 两项复核后，才派C1第三批数据连接表单与Q1第二批流程期限退出，均已有实际发送截图。后台期限改动前两文件快照位于临时`rengu-ontology/q1-fix2-before`。尚未取得这两批交付，不提前放行。
- 期限合同：系统仅在持锁重读、无写调用/结果/执行痕迹时撤回到期待确认记录；不改普通人工ACTION_TRANSITIONS，不覆盖在途/UNKNOWN/成功，不自动补偿。标准worker需选择到期待确认；未启动worker，不声称已验证自动扫描。

## Q1第二批复核退回（北京时间23:08后）

- completed事件`05a087d11ee9e7ee28fa499c0dad47cdf25a2177811b04b560fb6a518800daae`，2026-11-05T15:08:11.172Z，报告摘要`a846382e17d35828884bba72f3d22d8bf6320e038abf0419bcc73fb4da56a27a`。独立对照两文件修改前快照及实际stage/confirm/日志/补偿调用者，未运行后台代码。
- 新逻辑保留流程锁→动作行锁；只有staged/approving且无调用/结果/对账/效果痕迹才系统撤回。证据矛盾进入非自动扫描blocked_access，原动作不动；在途/UNKNOWN/成功分支继续原分类。该部分仅静态符合合同。
- 发现实际崩溃窗口遗漏：advance创建动作先提交waiting_action；drive下一轮才转waiting_confirmation。resume也会先提交running。进程若在此中断，staged/approving仍被原ready排除，新增候选又仅限waiting_confirmation。故退回改为外层ACTIVE中正向到期的当前待确认动作，不扩大到blocked/终态。
- 新增withdraw_reason/log及history.at/expiresAt直接嵌ISO时间，详情history原样返回且前端show不格式化；退回复用项目时区秒级展示，数据库datetime和期限比较不变。
- 只限runner/worker及本人报告；未授权真实重启/worker操作、源写入或测试。C1第三批仍待报告，不查看窗口、不重复派发。

## 最新交付与验收边界（北京时间23:13后）

- C1第三批completed事件`4ba08a708196e591b2ca825ff4a3bee45f87c0274b6ec52093cd5288a5bebdfe`，2026-11-05T15:12:52.621Z，报告摘要`b9df9dc76e8abf7fff86f51e8b5ad981019f9df384449d46791037bdc76e4b82`。Codex核真实app.workspace/当前本体角色回填、异步请求/只读保护、新建和旧mode行为，并只运行check-data-connection-state退出0。日志中的403是脚本的受控错误，不是真实接口失败。
- 复核发现CRON_ATOM/CRON_FIELD拒绝MON-FRI/JAN等名字；安装的croniter源码ALPHACONV支持月份与星期名字。这属于前端缩窄既有后端语法，不以原检查通过放行。已按fix3-review退回仅做五段检查，完整语法沿用后台422并保留输入，保持原两文件范围。
- Q1复核补丁completed事件`657e0fddab3989b9e0ff4f5e6518d77f7749e9486b1f4f0df33551a402a7f469`，2026-11-05T15:13:08.051Z，报告摘要`280fce333e445ab5b82c4f1a2a5e4f601ecd592bf8faf3592b761580ea898213`。Codex核worker已移除仅waiting_confirmation限制，外层ACTIVE继续排除blocked/终态，正向到期和动作状态条件仍在；runner新增展示字符串复用_fmt_dt_seconds，数据库datetime与原期限比较未改。当前两文件静态复核通过，未执行后台代码或运行验证。
- 实际页面复验拟定范围为Connections新建/编辑抽屉的显示、默认值、切换与布局查看，不保存、不测试源、不执行动作。已用浏览器工具绑定既有localhost:5280页面，实际AX显示登录页及“暂时无法连接服务，请重试登录”。当前未进入业务页，未读取/填写凭据、未控制服务；没有据此诊断后端停服，也未声称2K业务布局/表单实际验收通过。

## 本轮审查收口

- C1 fix3-review手工completed事件`ef4df5f848ed924812225eff55bbbad5c7cf950c4c539a3e88f81426dee15c5c`，2026-11-05T15:17:18.665Z；真实stop事件`b88e0bdaa170c00ad48adcf5a4710d18cc4746dbbde170db52dc8f5abe1ba735`，generation=`a304d51b-1cd3-40b2-8535-ba91d00253e0`，最终报告摘要`312fb26ae044402af297f90b2771d1cfe6f5952ebc7caf3036b1152ee64320be`。同批去重。
- 旧fix3 stop generation=`41641e0b-bfef-4746-8f5f-e7f14e5994b2`、摘要`815e8adf6026748da1e7b137f4105baf9486abd480441c48ff2b6731fda766c9`只作旧批通知，不计新补丁交付。
- Codex核Connections已删除CRON_ATOM/CRON_FIELD，前端只查五段；受控检查覆盖MON-FRI/JAN原文、三/六段拒绝、422输入与抽屉保留。仅重跑check-data-connection-state，退出0；未再跑其他前端检查，也未运行后台代码。
- 本轮所有已派交付的独立审阅处置已结束，两名助手完成后停止，不继续插入新模块。真实页面/后台运行未验收、剩余候选和约束见[本轮收口报告](review-closeout.md)。官方automation_update已返回`automationId=automation`、`mode=delete`、`deleteStatus=deleted`；本轮自动接收已停止，没有将整个项目标为完成。

## 已完成的首轮交叉复核

- C1原报告#1、#2：当前源码链成立，已明确允许C1实施上述两个修复。
- C1原报告#3：成功响应到达时可能丢本地回执；但恢复函数强制historical=true，不能采信“恢复后可再次应用”的扩大结论，暂不派修。
- C2原报告#1：运行切换期间仍可操作旧运行，源码成立；后台确认／状态／权限仍有效，不等于权限绕过。
- C2原报告#2：关闭状态确认界面可能撤回原待确认动作，源码成立；不会删除历史记录或幂等键，不会撤销已执行动作。
- C2原报告#3：事件筛选后残留旧选择，源码成立；仍受后台事件权限与版本检查。
- C3原报告#1：隐藏同步模式与CDC要求不一致，源码成立，主要涉及既有非CDC连接；DM owner边界必须保留，Q1先核合同。
- C3原报告#2、#3：尚未完成独立复核，不直接作为已确认修复任务。

以上只读源码复核，实际业务复现均未执行。没有将作者报告直接视为验收；没有运行后台测试、业务调用、数据迁移、源写入或服务重启。通信脚本的临时目录自检不属于平台后台测试。

## 派发证据

![前端修复批次已派发](../../evidence/external-workers/cursor-c1-fix1-dispatch.png)

![后端合同核查已开始](../../evidence/external-workers/qoder-q1-backend1-dispatch.png)

![前端第二批已读取工作单](../../evidence/external-workers/cursor-c1-fix2-dispatch.png)

![后端第一批修复已派发](../../evidence/external-workers/qoder-q1-fix1-dispatch.png)

![前端执行门禁复核补充已派发](../../evidence/external-workers/cursor-c1-fix2-review-dispatch.png)

![前端第三批同步方式表单已派发](../../evidence/external-workers/cursor-c1-fix3-dispatch.png)

![后端第二批流程期限已派发](../../evidence/external-workers/qoder-q1-fix2-dispatch.png)

![后端到期候选复核补充已派发](../../evidence/external-workers/qoder-q1-fix2-review-dispatch.png)

![前端Cron兼容复核补充已派发](../../evidence/external-workers/cursor-c1-fix3-review-dispatch.png)
