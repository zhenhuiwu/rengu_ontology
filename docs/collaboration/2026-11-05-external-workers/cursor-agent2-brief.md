# C2：前端规则／多步流程／动作卡与恢复

指定现有会话：Cursor `agent2`，保持 Grok4.7 Extra High。工作区 `D:\项目\rengu_ontology`。

先完整读取同目录README。首轮仅只读审计，唯一允许写入：`docs/collaboration/2026-11-05-external-workers/cursor-agent2-report.md`。不改源码，不测试／lint／构建／类型检查，不访问浏览器、HTTP/MCP、DB或模型，不读凭据、不控制服务、不安装依赖、不提交／推送／格式化，不新建会话或改模型。

## 必读

- `AGENTS.md`、`docs/AI-INTEGRATION.md`。
- `docs/palantir-gap-development-plan.md` 最新 `priority-current`。
- `docs/26-11-05-priority-business-verification.md`、`docs/26-11-05-assistant-memory-time-verification.md`。
- `docs/26-11-05-persistent-automation.md`、`docs/26-11-05-automation-rule-proof.md`。

## 审计范围

- `frontend/src/pages/ontology/Rules.vue`。
- `frontend/src/pages/ontology/parts/AutomationDrawer.vue`、`AutomationBindingEditor.vue`、`WorkflowRuleBindingEditor.vue`、`AutomationValueEditor.vue`、`automationPlan.ts`。
- `frontend/src/pages/qa/Workbench.vue` 的建议动作／确认／结果恢复部分、`frontend/src/components/ConfirmActionModal.vue`、`ActionEffects.vue`。
- `frontend/src/pages/ops/Actions.vue` 和对应 `frontend/src/api/automations.ts`、`dynamic.ts`；必要时只读后端can/status合同。

追踪流程定义编辑与版本锁、运行切换／刷新、步骤与phase选择、确认原动作、明确失败重试、UNKNOWN／待对账／本地效果待恢复的按钮门禁、原回执显示及替代动作卡失效。重点找实际会错误执行用户意图、把旧运行状态盖回新运行、丢失已提交回执或错误开放处置入口的源码链。

新建议已替代旧卡、流程详情刷新摘要、事件父摘要刷新、原FLOW动作禁止独立重提、额度转人工和历史失败保留已有修复／实操。不要把正常待确认、显式补偿或未验收故障矩阵误报为功能缺失。

不审查普通会话选择／草稿竞态，归C1；不推导后端执行安全漏洞，归Q1。禁止实际点击、发起／确认／重试／补偿任何动作或流程。

## 交付

最多3个有当前代码证据、用户可复现的新问题，严格用README报告结构：准确行号和调用链、未执行操作步骤、影响、最小建议、候选改动文件、已修记录排除。未业务验证与真实bug分开。无可靠问题就明确写没有，报告待审，写完停止。
