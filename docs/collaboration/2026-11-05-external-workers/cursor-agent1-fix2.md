# C1 前端第二批：运行选择、关闭确认与规则事件选择

继续使用既有 Cursor agent1，保持 Grok4.7 Extra High 与原 Fast 设置，不新建会话或子代理。第一批两个修复已由 Codex 复核并重跑指定内存检查通过；真实页面未验收。本批是三个已独立核对源码的问题，不扩展后台合同。

## Codex 确定的行为合同

### 1. 流程运行切换不能操作旧运行

`AutomationDrawer.vue` 的 `loadRun(B)` 进行中仍保留 A，`blocked` 不含 `runLoading`，旧操作会对 A 发起并可能重新选回 A。切换选择立即使旧详情不可操作；显式加载期间禁止处置，失败不得恢复旧记录为可操作的新选择。请求世代、本体、流程、关闭边界继续有效；操作完成后只更新当时仍选中的运行，不把迟到响应显示到别的选择。保持只查询轮询、原运行幂等、UNKNOWN 人工对账和服务端 can/state 判断。不要通过新增后台接口或放宽 can 实现。

### 2. 关闭问数确认卡只关闭，不撤回

`Workbench.vue` 的 `runAction` 无论恢复已有待确认记录还是刚 stage 新记录，取消确认框现在都会 `withdrawAction`。统一改成：关闭/取消不发送任何执行或撤回写请求，保留原 runId/已暂存记录；只有用户点击“确认并执行”才调用 confirm，显式撤回仍由现有动作处置入口负责。刷新/恢复/旧卡保护/匹配目标参数/只读检查保留；失败时查原 runId，不重新 stage，不猜成功。不引入新后台行为。错误提示不得再把仅关闭描述为“撤回失败”。

### 3. 规则事件筛选选择一致并拒绝迟到响应

`QaConversation.vue` 的 `loadRuleEvents(reset)` 不清 `selectedEvent`，也没有请求世代。重置搜索/打开新规则时清选择与分页；只有当前打开对话框、规则轮次、会话、本体身份版本上下文匹配的最新请求可写列表/错误/loading。关闭、切会话/本体、卸载时作废旧结果。加载更多保持当前筛选且去重；确认事件必须属于当前有效列表，加载或执行中禁止二次确认。执行请求捕获目标轮次与 eventId，迟到结果不改新对话框或新会话。定时规则无事件分支保持可用。不可自动执行规则、自动重发或换成演示选项。

## 唯一允许修改的文件

- `frontend/src/pages/ontology/parts/AutomationDrawer.vue`
- `frontend/src/pages/qa/Workbench.vue`
- `frontend/src/pages/qa/components/QaConversation.vue`
- `frontend/scripts/check-automation-plan.mjs`
- `frontend/scripts/check-qa-inline-action.mjs`
- 本人 `cursor-agent1-report.md` 仅追加本批证据，保留原文。

先读取实际调用者/检查脚本，复用现有请求序号、上下文与 Vue 生命周期方式；不抽象新框架、不重构无关代码。若需要其他文件，报告原因后停在该边界。

## 仅允许两项定向前端内存检查

1. `node scripts/check-automation-plan.mjs`：给实际 Drawer 的 script 状态加受控 promises 断言，覆盖加载 B 时旧 A 不可操作、失败不误用旧运行、迟到响应及切本体不回写。保留原检查。
2. `node scripts/check-qa-inline-action.mjs`：保留实际 Workbench 逻辑检查，增加恢复/新 stage 后取消不 withdraw/confirm、确认恰好一次；以受控依赖检查实际 QaConversation 的事件请求乱序、搜索清选择、关闭/切上下文迟到不回写、无效选择不执行与定时分支。

只准这两个纯前端检查；不得访问 HTTP/模型/数据库、运行后台测试、全量构建/回归/迁移、依赖同步、服务/worker控制或真实动作。夹具若阻断，只在这两个脚本小范围适配，不反复扩大测试。内存检查不称为真实业务验收。

不读取凭据，不清理工作树、不提交推送、不改 backend 或通信脚本。保留全部既有成果。

## 完成通知与停止

修改和完整追加报告保存后，仅执行本人通知：

```text
node scripts/collaboration/worker-bus.mjs notify --task C1 --status completed
```

写清实际改动、实际执行的两个结果、未执行的业务复验与边界。完成后停止，等待 Codex 审查；通知失败如实记录，不重复操作其他会话。
