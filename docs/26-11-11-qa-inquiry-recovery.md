# 直接问答报错复验记录

2026-11-11。用户报告“会话已同步，未确认原问题已保存（回答失败，请重试（INTERNAL_ERROR））”，并提供了平台—装备关联完整性核查原题，随后明确允许重启后端加载最新代码。

## 已确认的事实

- 该提示来自直接问答 SSE：回答失败后 GET `?settled=true` 同步成功，但未找到已保存的新轮次。它不表示同步接口失败，也不能认为失败问题已落库。客户端没有自动重复 POST。
- 旧 8000 PID 77600 启动于 11 月 10 日 15:07，未加载前批源码修改；原出错时的异常堆栈未保留。当前不能把旧 `INTERNAL_ERROR` 断言为某一具体异常或历史动作卡片问题；最近的 S0026 实际没有历史轮次。
- 按新授权重启后，健康/就绪检查均 200。原题第一次复验 S0027 没有保存轮次，返回受控 `QA_LLM_FAILED/APITimeoutError`，请求编号 `d0416e4d18524e30968440d7c0491bc5`。第三个模型生成在独立语义核验阶段，提示词 50,041 字符，两次物理尝试均受现有 30 秒超时限制。
- 当前 QA 使用数据库中已配置的 `deepseek-flash`、30 秒超时。本次没有改模型、地址、密钥或超时设置。

## 修改

1. `backend/app/modules/qa/federated_semantics.py`：独立核验只发送语义投影，保留全部候选对象/字段、完整语义证据、别名、身份标志、指标公式与真实口径；移除执行操作元数据、CDC 运行状态及未知 AST。校验仍对原完整目录执行，不依据规划器删候选，不绕过语义检查。错误的旧指标执行/关系结构转受控错误，不再因投影产生 Python 500。
2. `frontend/src/api/qa.ts`、`pages/qa/useQaSession.ts`：SSE 错误保留请求编号，正文优先、兼容从原 POST 的 `X-Request-ID` 取值；横幅可复制编号。原错误码、同步与不自动重发行为保持。
3. `frontend/src/pages/qa/components/QaQuerySources.vue`：区分读取时间和捕获数据更新时间；旧证据只有检查时间时使用准确标签。只按当次已保存的 CDC 证据提示重连/新鲜度未核验，不拿现在的源状态改写旧回答。

## 验证

后端只跑隔离替身/纯逻辑，不连接真实库或外部模型，六文件 **256 passed**：

```powershell
cd D:\项目\rengu_ontology\backend
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider tests/test_qa_action_context.py tests/test_qa_unbound_definitions.py tests/test_qa_llm_json.py tests/test_federated_semantics.py tests/test_native_sql_semantics.py tests/test_federated_catalog.py -q --tb=short
```

新增语义投影/错误结构 8 例包含在分母内；6 项原失败是过期夹具（Executor 缺同步 close、mirror state 缺版本/绑定签名），只补实际必需字段，所有原断言保留。合成提示词从 16,275 降至 2,446 字符，不能按该比例宣称实际 50,041 字符也已下降。

前端 `check-qa-stream-boundary.mjs`、`check-date-time-display.mjs`、`check-qa-session-context.mjs`、typecheck 和 build 通过。请求编号丢失与新旧来源时点渲染均有旧代码失败的回归；全仓既有 lint 未做治理，新增行与差异检查通过。

实际页面在本体 6（1030）中复验原题，按当前目录确认 `PltPlatform.equip_id → EqpEquipment.equip_id`、关系 `L-0001`。原问题成功保存为 **S0027-T001**，历史核对只有这一条成功轮次；无业务动作或业务数据修改。

| 项目 | 实际结果 |
|---|---|
| 平台数 / 装备型号数 | 59 / 9 |
| 缺失关联键 / 重复目标键 / 悬空外键 | 0 / 0 / 0 |
| 异常代表记录 | 本次没有异常，返回“无” |
| 读取时间 | 2026-11-11 09:49:52 |
| 装备捕获数据更新/检查时间 | 2026-11-06 08:38:07 |
| 装备数据版本 / 镜像完整性 | 12467 / full，删除已对齐、无基线待处理 |
| 当次 CDC 状态 | reconnecting；实时新鲜度未核验 |

实际本次成功路径由模型选择单条只读 SQL，约 58.6 秒，逻辑生成 1 次、物理请求 2 次（含一次超时重试）。它没有进入新语义投影分支，所以不能将本次成功或耗时归因于该投影，也没有实际测得该分支的新真实提示词长度。第一阶段提示词仍 133,831 字符，总体上下文和模型延迟是保留限制；没有为了通过而改变全局预算或删业务概念。

结果仅代表当时已捕获数据，不是实时源库健康证明。证据为 `docs/evidence/qa-inquiry-fix/2026-11-11-actual-read.json` 和同目录实页 JPG。页面已明确显示这次读取与旧捕获时间及重连限制。当前可在 `/use/qa/workbench?ontology=6&session=S0027` 查看原回答，不必重复发送已保存的问题。

## 运行边界与待确认

最终 API 进程为 54092（隐藏启动、同原 uvicorn 参数、日志在忽略目录 `backend/.local/qa-inquiry-projection-20261111-094830.*.log`），5280 前端原进程 11800 未重启。没有新开 Task、动作或事件 worker；本体暂停标志核对保持原值。

另只读探测确认真实库没有 `qa_task` 表，新目标任务入口仍待 0068–0070 增量迁移。本次重启不等于迁移授权，已单独请求用户确认；截至本记录未执行。前批 M0–M4 的隔离结果保留，不改称已完成真实任务部署。历史不同值读取、原 MCP 500 与所有旧函数实际合同未在本次扩验。

后续更新：用户已另行明确批准迁移和只读验收，r8 完成真实 0068–0070 及本体 6 固定核查，详情见[真实任务服务启用记录](26-11-11-task-service-rollout.md)。上段为 r7 时点的历史边界，不再作为当前待授权项。
