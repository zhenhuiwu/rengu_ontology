# C1 fix3 复核补充：不缩小服务端支持的 Cron 语法

Codex已独立核Connections及受控检查，并仅执行check-data-connection-state.mjs，退出0。同步方式、旧值保留、owner门禁与异步边界符合定案；真实页面未验收。以下一点补齐后才放行第三批。

当前CRON_ATOM/CRON_FIELD只允许数字、星号、范围和步长，拒绝合法的 `0 9 * * MON-FRI`、`0 0 1 JAN *`。后端next_slot使用现有croniter，安装版本源码ALPHACONV明确支持月份/星期名称。因此这是前端把既有服务端能力缩窄，不应再实现一份不完整Cron解析器。

- 删除自写CRON_ATOM/CRON_FIELD，前端只校验trim后恰好五个非空字段。完整语法、范围与步长由既有服务端next_slot/croniter校验；保留原422错误显示与表单输入，不静默替换表达式。
- 不添加依赖、不移植Cron库、不增加字段/接口/描述横幅。默认Cron、手动/CDC不校验Cron、owner门禁和旧值改选继续有效。
- 在现有受控检查里补两种带名字的五段式可提交且请求原样保留；保留三/六段拦截，并用受控422证明表单与Cron输入仍在。只运行check-data-connection-state.mjs这一项，不重复其他已过检查。

唯一允许修改仍为Connections.vue、check-data-connection-state.mjs及本人报告追加。后台/业务请求/源连接/凭据/服务/worker/构建/提交推送均禁止。完成后用原本人C1通知，停止等复核。保持原模型与会话。
