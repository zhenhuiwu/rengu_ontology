# Q3：后端问数／指标／语义／日期与参数正确性

指定现有会话：Qoder `本体搭建师与测试`，保持 DeepSeek-Flash-1017 最大。会话名称含“测试”不构成本轮运行测试的授权。工作区 `D:\项目\rengu_ontology`。

先完整读取同目录README。首轮仅只读审计，唯一允许写入：`docs/collaboration/2026-11-05-external-workers/qoder-builder-test-report.md`。不改源码／测试／配置，不跑pytest、前端／后台检查、模型评测、构建、lint或脚本，不导入应用、不访问HTTP/MCP／DB／浏览器／模型，不读凭据，不控制服务、不安装依赖、不提交／推送／格式化，不新建会话或改模型。

## 必读

- `AGENTS.md`、`docs/AI-INTEGRATION.md`。
- `docs/palantir-gap-development-plan.md` 最新 `priority-current`。
- `docs/26-11-05-priority-business-verification.md`、`docs/26-11-05-assistant-memory-time-verification.md`，包含API14/15后续验证。
- `docs/26-11-05-qa-structured-context.md`、`docs/26-11-05-qa-evaluation-contract.md`、`docs/26-11-05-function-invocations-runtime-lineage.md`。

## 审计范围

- `backend/app/modules/qa/query_context.py`、`conversation_context.py`、`action_context.py`、`intent.py`、`chain.py`、`router.py`。
- `qa/semantic.py`、`metric_defaults.py`、`sqlfix.py`、`page_execution.py`。
- `backend/app/modules/static/metric_trial.py`、`metric_program.py`，共享 `backend/app/core/schema.py`。
- 必要时只读 `qa/eval/contracts.py`、`scoring.py`，区分保存期望与真实评分。

沿当前可信输入→语义／参数→生成／确定性修正→实际SQL／试运行→保存与恢复检查：数值／状态／否定替换、ORDER BY／LIMIT／HAVING与展示列修改、时间窗口／时区／日期粒度、指标身份和版本、typedparams及目标、权限／本体／修订隔离。只读检查动作建议续改；历史卡不是新执行授权，禁止生成实际动作请求。

普通会话24轮／12k窗口、pending澄清、排序与阈值修复、旧动作卡superseded硬拒、当前目标可见性重核、无绑定聊天及文本ISO列类型保护已有后续实现。不得按旧文档重报。展示秒格式与原始协议、SQL时间锚、事件信封和签名分开；不建议把源数据库值全改字符串。AI评测题保存恢复成功不等于评分已运行；独立指标无持久运行编号是已知边界。

前端会话状态归C1；后台流程恢复归Q1；源事务生命周期归Q2。只沿必要合同读取，不扩大审计。

## 交付

最多3个有当前代码证据、用户可复现的新问题；给准确路径／行号、实际语义或值传递链、未执行复现、具体错误结果与应有结果、影响、最小建议、候选改动文件及已修记录排除。无法可靠判断的归假设／未验证，不冒充真bug；不为凑数量臆造。只写本人待审报告，写完停止。
