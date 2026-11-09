# AI 问数正确性评测增量（2026-11-05）

完整 HTTP、expectedPlan v2、评分证据与兼容边界见
[评测合同](../backend/app/modules/qa/eval/README.md)。本增量不需要迁移或重新灌种子。

实际页面路径：本体构建 → 问数调优 → **评测题库** → **题目** → **新增用例**。
填写题目、可空分类，选择“动作建议”或“指标查询”，配置类型化期望后保存。
平台分配 EQ-... 编号；列表显示“未运行”。刷新页面后，“配置期望”可再次读取已保存的完整条件。
既有题目从同行“配置期望”进入编辑，保存带 baseDigest，过期或有评测运行时拒绝覆盖。

人工动作题按当前目录选动作，目标对象类型自动显示，填真实对象编号；参数按目录 API 与类型编辑。
可选参数用勾选加入完整期望集合。保存不会调用模型，不会暂存、确认或执行动作。
“运行评测”仍为原来的显式手动入口；本次验收仅保存/刷新时不要点击该按钮。

实现文件：

- `backend/app/modules/qa/eval/contracts.py`：v2、时间规范和混合字段拒绝。
- `backend/app/modules/qa/eval/scoring.py`：时间、否定/阈值/过滤集合、指标 API、动作目标和完整类型化参数。
- `backend/app/modules/qa/eval/router.py`：当前本体目录、人工新增、期望读取/基准保存与四态题库筛选。
- `backend/app/modules/qa/eval/job.py`：原运行入口三态评分、固定期望快照、摘要统计；未知不计通过。
- `backend/app/api.py` 仅挂载独立路由，qa schemas/service 仅扩展评测字段与展示；未改问数 chain/router/sql_guard。
- 前端 `qaEvaluation.ts`、`EvalExpectationEditor.vue`、`EvalTab.vue`，qa API 类型跟随新增结果结构。

证据不足使用“不可判定”，与未运行/失败分开。旧时间/过滤文字不能当作已校验；旧题需人工配置，旧分数显示“旧评分”。
SQL 仅可核对一部分简单谓词，不能仅凭 SQL 非空/列标题证明指标公式；即使这些谓词匹配，指标身份仍无法证明时整体未知。
可靠指标计划使用实际执行的 metricQuery；动作只核建议内容，不证明外部执行成功。
非空多轮 scenario 只保存定义，本轮不发附加模型请求，明确不可判定。

静态检查：新独立后端文件 Ruff、变更文件 F/E9、AST；前端 typecheck、
`node scripts/check-qa-eval-expectation.mjs`（真实组件 + 受控 Promise，无 HTTP）。
`backend/tests/test_qa_eval_expectations.py` 留有最小回归定义，按本次约束未执行；未启动后台测试、真实模型或服务重启。
真实 UI 保存/刷新和后续显式评测的验收结果由主会话另外记录，本说明不宣称它们已通过。
