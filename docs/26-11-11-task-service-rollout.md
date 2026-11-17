# 真实任务服务启用与只读验收

2026-11-11，接交接台账 r8。用户报告“任务服务尚不可用，请在服务更新后重试”，随后明确批准“允许迁移并验证只读任务”。

## 根因与限定迁移

真实 8000 已注册 `/api/qa/v1/tasks`，但库中没有 `qa_task`，请求触发 `UndefinedTableError`，不是再重启就能补齐。前端曾把旧 404 探测错误留在页面；原 GET 列表成功也没有清除此错误，缺少单独重检入口。

先离线生成并检查 `docs/evidence/task-service-rollout/2026-11-11-qa-0068-0070.sql`：单事务、只创建 `qa_task/qa_task_step` 并添加后续任务字段/约束/索引/RLS/角色授权，不删表、不改业务表或业务记录。起点不通过时不得应用其它未批准前置版本。

用户批准后维护命令核对真实起点恰为 `data_0067_mirror_history`，执行 `alembic upgrade qa_0070_goal_read_budget`，仅应用 0068、0069、0070；随后 `alembic current` 确认为 0070。没有 seed、重灌或历史回填。获批维护后的系统目录验收确认两表强制 RLS、runtime role 非超级用户/非 BYPASSRLS，固定 8/目标 24 的 CHECK 存在；只查询系统目录，没有借维护命令读取业务或任务行。业务核查与任务结果均通过 HTTP 和受治理 worker。

## 可诊断与可恢复的入口

- `task_router.task_schema_ready` 为所有 Task 入口共享依赖，先执行原真人/角色权限检查，再只读检查 `pg_catalog` 两表及当前必需列；缺失返回 503 `QA_TASK_SCHEMA_NOT_READY` 和明确的 0068–0070 说明。不自动迁移、不缓存未就绪、不吞其它数据库故障。这只是列级就绪检查，不能代替 RLS/约束迁移验收。
- 任务页独立记录服务错误。“重新检测任务服务”只 GET 列表；成功仅清服务探测错误并恢复提交，保留业务错误、目标、输入和原 nonce，不自动创建或重发。未知创建 key 仍须查询原请求。
- 实际探测先得到明确的缺迁移 503，迁移后 HTTP 200。页面在输入原目标后点击重检，原文保留、错误消失，且手动提交前任务列表仍为空。

## 只读 worker

没有启动默认全量 Task/动作/事件 worker。新增可选 CLI：

```powershell
cd D:\项目\rengu_ontology\backend
.\.venv\Scripts\python.exe -B -m app.modules.qa.task_worker --ontology 6 --read-only
```

`--read-only` 必须显式指定正整数本体；只扫描该本体，不枚举其它本体。持 Task 行锁领取时，在任何状态/预算变化前排除动作授权、原动作引用及所有动作步骤，只允许固定核查三步或目标任务的 plan/read_objects/inspect_relation。修订、租约、预算和迟到结果围栏保持。keyset 跳过被拒的动作候选，避免前 20 项阻塞后续读取任务；默认 CLI 行为未改变。

当前隐藏进程 launcher 64564 / worker 37456 以该命令运行，仅本体 6 的只读任务可推进；允许操作的任务不会由它领取。它不是系统自启动服务；重启主机或维护停止后应按相同限定命令恢复，不能为方便去掉只读/本体范围。API 当前进程 41440，5280 前端仍是原进程 11800，所有本体暂停标志核对不变。

## 实际任务验收

从真实页面创建一个 `relationship-integrity-v1` 固定核查，使用目录关系 `L-0001`，`allowActions=false`，没有生产写回或业务动作：

| 项目 | 结果 |
|---|---|
| 本体 / 任务 | 6（1030） / `QT-683bc6877be349e8b4825914bb620955` |
| 状态 | completed；源/目标/关系三检查点均完成，各 attempts=1 |
| 预算 | 逻辑读取 4/8；模型、工具派发 0；无 actionRun |
| 范围 | 59 个平台、9 个装备型号，关系最终共检查 68 条记录 |
| 缺失关联键 / 重复目标键记录 / 孤儿 | 0 / 0 / 0 |
| 来源读取时点 | 2026-11-11 10:42:10 |
| 装备捕获更新时间 / 版本 | 2026-11-06 08:38:07 / 12470 |
| 来源限制 | 镜像 full、删除对齐、无基线待处理；CDC reconnecting，实时新鲜度未知 |

页面与授权 HTTP 核对任务只有一条；刷新原任务保持相同编号与 4 次消耗，不重建、不重复读取。截图明确显示“仅当前捕获数据”和新鲜度未知。这个结果是固定关系核查的真实验收，不代表所有自由目标、生产动作、历史读取或实时仿真通过。

证据：`2026-11-11-live-readonly-task.json`、`2026-11-11-live-readonly-page.jpg`、`2026-11-11-live-schema-security.json`，均在 `docs/evidence/task-service-rollout/`；没有凭据或异常业务样例记录。

## 回归与收尾

隔离 PostgreSQL 合跑 **107 passed**：worker scope 新增 24、readiness 新增 22、原固定状态 24、原目标状态 37。使用独立 loopback 55440 临时测试库，不连接实际库跑 pytest。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider tests/test_qa_task_worker_scope.py tests/test_qa_read_tasks.py tests/test_qa_goal_agent.py tests/test_qa_task_readiness.py -q --tb=short
```

任务前端控制器回归、typecheck/build、五个后端修改/测试文件 Ruff check/format check 与 `git diff --check` 通过。测试容器完成后清理；实际 API 和限定只读 worker 保留，供后续读取任务使用。没有改旧函数、动作策略或业务表，没有启用任何已暂停本体。
