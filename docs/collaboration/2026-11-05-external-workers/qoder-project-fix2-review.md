# Q1 fix2 独立复核补充：崩溃窗口候选与时间展示

Codex已对照q1-fix2-before快照核对runner/worker及实际stage、confirm、日志、补偿路径；未运行任何后台检查/测试。主要持锁与保守证据保护符合合同，以下两点补齐后再进入静态通过状态。

## 1. 到期候选不能仅限waiting_confirmation

当前worker新增条件固定 `AutomationRun.state == waiting_confirmation`。但advance创建动作后会先把step/run置waiting_action，提交该事务后drive再dispatch/下次advance才归类为waiting_confirmation。进程若在这两次提交之间中断，留下合法waiting_action+staged；同样API resume先将状态置running、后由BackgroundTasks drive，在此窗口中断也留下running+staged。现有ready排除staged/approving，新增条件又只匹配waiting_confirmation，这些真实持久恢复窗口仍会永久漏扫。

改为：已有外层ACTIVE范围中，正向、期限已到、当前步骤关联staged/approving，都进入本次到期候选。不要扫描所有过期终态，不纳入blocked_access/UNKNOWN，不移除runner的持锁重读、关联和证据检查，不改变正常未到期动作分类或并发上限。

## 2. 新增展示时间复用项目秒级格式

`_withdraw_expired_pending`把ISO格式的expiresAt直接写进人类可见withdraw_reason和日志，history.at/expiresAt也直接返回给详情里的show()，与用户要求的年月日时分秒展示不一致。

只将本批新增的人类展示字符串与history的at/expiresAt改为现有 `app.core.schema._fmt_dt_seconds`（或同一现有display_time方法）的项目时区秒级格式。实际run.expires_at、finished_at等数据库datetime及所有期限比较保持原样，不做全局ISO字符串替换，不改其他旧history。

## 文件与验证边界

只改 `backend/app/modules/automation/runner.py`、`worker.py`，本人报告追加本复核补丁。只做源码/调用者静态核对；禁止后台测试、模块导入/编译/检查、业务HTTP/DB/源连接/模型、凭据、服务/worker控制、提交推送。不扩大测试夹具或其他文件。

报告未来业务复验补上waiting_action+staged和running+staged两种持久中断状态到期恢复、blocked_access不重复扫描、年月日时分秒展示，全部标未执行。全部保存后使用原Q1通知命令发completed并停止等审查。保持现有会话和模型。
