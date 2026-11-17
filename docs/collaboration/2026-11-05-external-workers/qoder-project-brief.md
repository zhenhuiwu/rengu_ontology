# Q1：后端任务恢复／失败未知／有效期与幂等

指定现有会话：Qoder `了解这个项目`，保持 DeepSeek-Flash-1017 最大。工作区 `D:\项目\rengu_ontology`。

先完整读取同目录README。首轮仅只读审计，唯一允许写入：`docs/collaboration/2026-11-05-external-workers/qoder-project-report.md`。不改源码／测试／配置／迁移，不运行任何测试、脚本、应用导入、worker或模型，不访问HTTP/MCP／DB／浏览器，不读凭据、不安装依赖、不控制服务／进程／容器，不提交／推送／格式化，不新建会话或改模型。

## 必读

- `AGENTS.md`、`docs/AI-INTEGRATION.md`。
- `docs/palantir-gap-development-plan.md` 最新 `priority-current`。
- `docs/26-11-05-priority-business-verification.md`、`docs/26-11-05-assistant-memory-time-verification.md`。
- `docs/26-11-05-persistent-automation.md`、`docs/26-11-05-automation-rule-proof.md`、`docs/26-11-05-flow-continuity.md`。

## 审计范围

- `backend/app/modules/automation/{plan,runner,service,rule_binding,worker,router}.py`，路径列表只表示分别读取这些文件。
- `backend/app/modules/event/{delivery,worker,ingress}.py`。
- `backend/app/modules/integration/{execution,reconcile,emitter,action_effects,worker}.py`。
- 必要的 `dynamic/service.py`、`rule_dispatch_guard.py` 和持久模型关联。

沿当前调用链检查持久游标、claim／锁、调用前TTL复查、失败与权限阻断区分、函数失败证据、UNKNOWN不重发、事件outbox补发、补偿资格、步骤关联及幂等。必须区分排队／尚未外发、真实尝试未知、明确失败、外部成功但本地效果未恢复；状态查询不是写入重试。不能因一个函数叫retry就认定盲重发。

已有重启接续、函数失败后显式补偿、R-003只恢复第三步、原FLOW动作禁止独立重提、QUEUED不发Unknown、真实Unknown冻结事件合同及稳定发生时间等修复。先核当前代码和最新记录，勿重复旧bug。真实UNKNOWN恢复／过期补偿尚未实测，应列验收缺口，除非能证明实际源码错误。

源生命周期执行细节归Q2；QA参数抽取／语义归Q3。禁止实际触发worker、任务、重试、对账、补发或业务执行。

## 交付

最多3个有代码证据、用户可复现的新问题，按README写准确文件行号、实际调用链、前置条件和未执行复现、影响、最小建议及候选改动文件。对并发／崩溃问题给出具体状态交错和现有锁为何不足，不以“存在await”直接判漏洞。无可靠问题明确说明，报告待审，写完停止。
