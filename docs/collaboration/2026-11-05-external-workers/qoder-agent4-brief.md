# Q2：后端生命周期所选字段、guard／effect与写入口

指定现有会话：Qoder `agent4`，保持 DeepSeek-Flash-1017 最大。工作区 `D:\项目\rengu_ontology`。

先完整读取同目录README。首轮仅只读审计，唯一允许写入：`docs/collaboration/2026-11-05-external-workers/qoder-agent4-report.md`。不改源码／测试／迁移，不运行任何检查、测试、应用导入或业务脚本，不访问HTTP/MCP／DB／浏览器／模型，不读凭据，不控制服务／源权限／CDC，不安装依赖、不提交／推送／格式化，不新建会话或改模型。

## 必读

- `AGENTS.md`、`docs/AI-INTEGRATION.md`。
- `docs/palantir-gap-development-plan.md` 最新 `priority-current`。
- `docs/26-11-05-priority-business-verification.md`、`docs/26-11-05-assistant-memory-time-verification.md`。
- `docs/26-11-05-lifecycle-execution-contract.md`、`docs/26-11-05-object-composition.md`。

## 审计范围

- `backend/app/modules/dynamic/lifecycle_contract.py`、`lifecycle_runtime.py`、`lifecycle_edit.py`、`writeback.py`。
- `backend/app/modules/action/checker.py`。
- `backend/app/modules/integration/action_edits.py`、`source_database.py`，以及直接调用的执行预检入口。
- `backend/app/modules/data/mysql_cdc_source.py`、`external_cdc.py` 中实际生命周期历史接线。

追踪公开所选字段API到实际主源列、固定生命周期版本、动作触发编号、参数值和类型、guard／effect冲突、初始状态、普通非状态编辑、旧自由文本、源事务条件更新及CDC事实历史。区别平台可控本地写、源数据库事务、不可控HTTP远端；检查多来源补充属性只读，不把主表锁说成全部来源事务锁。

name字段T1/T2及score恢复40、非法目标源事务回滚与镜像提前预检都有真实记录；不能再称“固定status未修”“guard/effect仍仅说明”或“只有平台预检没有源事务”。达梦仅主键捕获不能保证逐次前后状态，这是已说明合同边界，不自动算新bug。

流程调度／补偿／Unknown属于Q1；只沿生命周期必要调用读取，不扩大为所有后端安全审计。禁止实际写源、触发CDC、发动作或更改授权。

## 交付

最多3个有当前源码证据、用户可复现的新问题。给文件／准确行号、逐层字段和版本传递链、未执行复现、影响、最小建议、候选改动文件及为什么最新修复仍未覆盖。已实现未验收单列，无可靠问题明确说明。报告待Codex审阅，写完停止。
