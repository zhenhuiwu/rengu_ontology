# C1：前端智能助手上下文与刷新／切本体边界

指定现有会话：Cursor `agent1`，保持 Grok4.7 Extra High。工作区 `D:\项目\rengu_ontology`。

先完整读取同目录README，遵守其所有边界。首轮仅只读审计，唯一允许写入：`docs/collaboration/2026-11-05-external-workers/cursor-agent1-report.md`。不修源码，不跑任何检查／测试，不访问浏览器、HTTP/MCP、DB或模型，不读凭据，不控制服务，不安装依赖、不提交／推送／格式化，不新建会话或改模型。

## 先读事实

- `AGENTS.md`、`docs/AI-INTEGRATION.md`。
- `docs/palantir-gap-development-plan.md` 的最新 `priority-current`。
- `docs/26-11-05-priority-business-verification.md`。
- `docs/26-11-05-assistant-memory-time-verification.md`，必须看API14/15后续验收，不能重报已修问题。

## 审计范围

以当前真实前端路径追踪会话选择、请求与迟到响应、草稿、澄清、范围／口径、刷新／离页返回及切换本体／身份后的状态隔离：

- `frontend/src/pages/qa/useQaSession.ts`、`qaScope.ts`。
- `frontend/src/pages/qa/components/QaComposer.vue`、`QaConversation.vue`、`QaSessionPanel.vue`。
- `frontend/src/pages/qa/Workbench.vue` 中仅会话协调部分。
- `frontend/src/api/qa.ts`；独立公共组件 `frontend/src/agent/useAgentChat.ts`、`api.ts`、`AgentChat.vue`。
- 必要时只读 `BuildAssistant.vue`／`useAssistantDraft.ts` 中已有定义编辑对话的恢复边界，以及对应后端schema以核合同。

关注同一异步操作是否在选择／本体／身份改变后仍写回、刷新是否丢真实保存结果、澄清是否误用旧轮、错误恢复能否保留正确草稿。已知新建／发送门禁、选择序号、路由双向同步、服务端pending、普通text来源与旧动作卡失效已修，不凭旧描述认定仍有bug。

不审查动作确认、工作流步骤和执行结果UI内部逻辑，归C2；不审查后端记忆算法本身，归Q3。共享文件仅按上述职责读取，任何文件都不能修改。

## 交付

最多3个当前源码能证明、用户能复现的新问题；无可靠问题明确说明。按README逐项给文件／准确行号、实际调用链、未执行复现、影响、最小建议、候选改动文件及已修记录排除依据。把“已实现但未验证”单列，不算真bug。报告待Codex审阅，写完停止，不开始修复。
