# Q1 第二批：待确认流程超期的持久退出

保持现有Qoder「了解这个项目」与DeepSeek-Flash-1017最大，不新建会话/子代理。fix1五文件已由Codex对照修改前快照和调用者复核，符合合同；未运行后台检查/测试，未经真实业务验收。

本批解决你报告的P2-1：advance的关联动作分支在期限检查前返回waiting_confirmation，worker又不选择staged/approving，导致期限后仍无法进入expired。Codex已核实际流程锁、动作行锁、confirm异常回滚和expired_compensation路径。

## 定案与保护

- 正向流程期限已到、当前步骤已关联动作且动作仍为staged/approving时，可由平台按已冻结期限撤回**确实从未发出的待确认记录**，将当前步骤与流程置为expired。此为流程期限的系统处置，不是用户关闭确认卡；不修改普通人工撤回权限或ACTION_TRANSITIONS。
- 必须先持有既有locked_run，再按原动作行锁方式刷新ActionRun，重新检查状态、关联、当前步骤与期限。动作行锁后检查该动作的写调用证据；采用保守条件：无任何WritebackCall(kind=write)，无结果回执/成功/未知/执行痕迹，才能自动撤回。若有矛盾或派发痕迹，不得根据期限猜“未发送”，保留动作证据并进入明确需人工核查的流程阻断，不能重发或自动补偿。
- 与confirm并发时，行锁后状态若已改变，按现行action_result/dispatch_phase分类继续处理，不覆盖executing、queued/claimed、unknown、succeeded或本体效果待恢复。不能把本分支放到所有关联动作之前一概判过期。
- 撤回保留原action/runId、幂等键、输入、确认/来源与历史；写清系统期限原因、finished_at和原动作日志，步骤/流程的error_code使用AUTOMATION_EXPIRED并有完成时间。使用已有ActionRunRepo日志方法；不借此调用外部适配器或运行ActionService.confirm。
- 系统撤回只处理经过上述证据检查的staged/approving；普通人工ACTION_TRANSITIONS不扩展。历史approving若已出现任何派发/结果痕迹，保留并阻断核查，不能强制关掉。
- worker候选查询应选中期限已到的正向waiting_confirmation当前待确认动作，使标准worker可持久推进，不只修API手动resume路径。保留每运行锁、并发上限、工作空间范围和非阻塞claim。不能让异常记录反复占满同一批扫描；矛盾证据进入非自动恢复的清晰阻断。
- 已成功且配置显式补偿的前序步骤，仍由既有expiredCompensation核查所有动作/在途证据后给人工入口；期限不等于业务失败，不能自动触发补偿、延长期限、清记录或重提。新撤回记录应被既有action_result视为failed供安全补偿校验，无需绕过校验。
- API的confirm若先遇期限仍可按原409/回滚，标准worker随后落持久终态；不要在异常路径偷偷commit或改GET为执行入口。无worker时的部署依赖如实记录，不声称API可独立自动扫描。

## 唯一允许修改

- `backend/app/modules/automation/runner.py`
- `backend/app/modules/automation/worker.py`
- 本人报告仅追加本批交付、锁/事务顺序、边界与未来业务复验步骤，保留原文。

不改dynamic/service、router、前端、模型/迁移或测试文件。若按当前结构无法在两文件内保留上述边界，报告具体阻断后停止扩大；不自行放宽合同。

## 本轮禁止运行

不运行任何后台测试/pytest、模块导入/编译/检查/ruff、全量回归、集成/迁移、HTTP/MCP、数据库/源库、真实动作/事件/CDC、模型、依赖同步；不读凭据、不控制服务/worker、不清理重置提交推送。只做源码/调用者静态核对，不能把它声称为运行验证。

报告未来需实测：无确认等待超期落expired、并发确认、已有派发痕迹拒绝自动撤回、原UNKNOWN不动、前序成功步骤显式补偿可用且原期限不延长、关闭/重启worker后的到期候选恢复。步骤均标未执行。全部保存后仅运行原Q1本人完成通知并停止，等Codex复核。
