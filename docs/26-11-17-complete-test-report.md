# 2026-11-17 完整测试报告

## 结论

本次不能签收为验收通过。

五项能力的定向回归在 2026-11-17 00:02（+08:00）跑完，117 条全部通过，失败 0，错误 0，跳过 0，耗时 6.10 秒。同一时间，前端检查脚本仍有 42 条失败，后端全量 pytest 仍有 661 条失败和 719 条错误，`vue-tsc --noEmit` 有 22 条类型错误。文档里列出的真实登录业务步骤和容量实测没有执行。

本报告不把任何耗时写成容量保证。没有提交，没有打开拉取请求。正在运行的 API、办公队列消费者、Vite 和函数接收端都没有重启或停止。

全量套件的原始数字记在 [26-11-16-full-test-record.md](26-11-16-full-test-record.md)。本报告沿用那次全量结果，没有再跑一遍约 19 分钟的全库 pytest。

## 本轮补上的检查

| 检查 | 命令与范围 | 结果 |
| --- | --- | --- |
| 五项能力定向回归 | `backend` 下 `uv run pytest`，下列 10 个文件，`--tb=line`，JUnit 写到本机临时目录 | 117 passed，2 warnings，6.10s，退出码 0 |
| 前端类型检查 | `frontend` 下 `npm run typecheck`（`vue-tsc --noEmit`） | 退出码 1，22 条错误，15.79s |
| 接口就绪 | `GET http://127.0.0.1:8000/readyz` | HTTP 200，正文 `{"status":"ok","db":"ok"}` |
| 前端页面 | `GET http://127.0.0.1:5280/` | HTTP 200，长度 825 |
| 迁移版本 | `backend` 下读取 `.env` 后执行 `uv run alembic heads` 与 `uv run alembic current` | 两边都是 `qa_0085_ontology_scale (head)`，数据库端口 5433 |

定向回归包含这些文件，条数来自 JUnit：

| 条数 | 文件 |
| --- | --- |
| 16 | `backend/tests/test_complex_plan_simulation.py` |
| 14 | `backend/tests/test_condition_fact_maintenance.py` |
| 18 | `backend/tests/test_semantic_resource_conditions.py` |
| 17 | `backend/tests/test_shared_condition_semantics.py` |
| 7 | `backend/tests/test_semantic_definition_graph.py` |
| 11 | `backend/tests/test_ontology_scale.py` |
| 8 | `backend/tests/test_plan_validation.py` |
| 12 | `backend/app/modules/auto_ontology/test_build_jobs.py` |
| 8 | `backend/app/modules/auto_ontology/test_conversation_persistence.py` |
| 6 | `backend/app/modules/auto_ontology/test_build_conversation.py` |

这 117 条的日志里没有 Alembic 升级输出。它们是带替身的源码回归，覆盖组合失效、计划时限与远程证据、作业池超时分类、对话先落用户消息、以及规模适配里的策略与游标逻辑。环境变量曾指向库名 `rengu_test_gaps_20261116`。日志没有建库记录，本报告不声称新建了这个库。

两条警告与全量相同：`backend/app/modules/event/schemas.py:28` 的 `FieldOut.schema` 遮蔽父类 `ApiModel`；`tests/conftest.py` 覆盖 `event_loop_policy`，pytest-asyncio 提示该夹具将来会去掉。

## 运行中的进程

探测时这些端口仍在监听，本轮没有动它们：

| 端口 | 进程 | 说明 |
| --- | --- | --- |
| 127.0.0.1:8000 | pid 55784 | API，`/readyz` 正常 |
| 127.0.0.1:5280 | pid 2880 | Vite |
| 127.0.0.1:8897 | pid 54408 | 函数作业接收端，本轮没有重启 |
| 5433 | pid 8724 | PostgreSQL，监听 `::` 与 `0.0.0.0` |
| 办公队列 | 仍在运行 | `qa.task_worker --ontology 23 --queue office` |

## 此前已改并已通过的三项前端检查

这三项在修改后单独重跑，退出码都是 0，并包含在下面的前端全量通过数里。

| 脚本 | 改动 | 单独重跑 |
| --- | --- | --- |
| `frontend/scripts/check-action-used-by.mjs` | `ActionTypes.vue` 补回 `dryRun()`：未就绪、有未保存修改、身份预览或草稿时直接返回，否则只打开试运行表单。检查脚本补上事件页所需的桩。 | 通过 |
| `frontend/scripts/check-shared-layout-styles.mjs` | `ObjectInterfaces.vue` 去掉 1200px 查询里把内边距写成 `--space-4` 的两条。基础样式继续用 `--detail-body-padding` / `--detail-inline-padding`。侧栏宽度继续用 `--list-width`。 | 通过 |
| `frontend/scripts/check-platform-shell.mjs` | 抽出 `SideNav` 后按 ES2022 编译，分组键为 `data`、`ontology-资源`、`ontology-语义`、`loose`。 | 通过 |

与五项能力相关、且落在前端全量通过名单里的还有 `check-complex-plan-simulation.mjs`（176ms）和 `check-condition-facts.mjs`（172ms）。

## 前端检查全量

工作目录 `frontend`。范围是 `scripts/check-*.mjs` 共 144 个，加上 `scripts/check_imports.py`。墙钟 70.40 秒。

结果：通过 103，失败 42，合计 145。`check_imports.py` 通过，输出「引用检查通过」。`check-shot.mjs` 通过，耗时 11196ms。

失败项：

| 脚本 | 首条失败 |
| --- | --- |
| `check-admin-db.mjs` | `Missing dependency @/stores/auth` |
| `check-assistant-async-boundaries.mjs` | 断言未过：`@/utils/definitionCode` |
| `check-assistant-context.mjs` | 断言未过：`@/stores/auth` |
| `check-assistant-edit-restore.mjs` | 断言未过：`@/stores/auth` |
| `check-assistant-save-receipt.mjs` | `ReferenceError: useAuthStore is not defined` |
| `check-audit-export.mjs` | `Missing dependency vue` |
| `check-automation-plan.mjs` | `Missing drawer dependency @/utils/definitionCode` |
| `check-context-integration.mjs` | `Missing dependency: @/tableColumns` |
| `check-data-connection-state.mjs` | `Missing connection dependency @/tableColumns` |
| `check-data-real.mjs` | `Missing dependency @/tableColumns` |
| `check-definition-annotations.mjs` | `ReferenceError: createDefinitionCode is not defined` |
| `check-dynamic-pagination.mjs` | `Missing dependency @/tableColumns` |
| `check-dynamic-runtime-boundary.mjs` | `Missing dependency ./localEffects` |
| `check-event-ingress-real.mjs` | 模板里找不到 `<!-- 概览 -->` 后的分段，`split` 读到 `undefined` |
| `check-function-job-result-access.mjs` | `an authorized null result remains a valid output` |
| `check-function-jobs.mjs` | `Missing dependency @/utils/definitionCode` |
| `check-functions-real.mjs` | 断言未过：`@/utils/definitionCode` |
| `check-function-write-version.mjs` | 断言未过：`@/utils/definitionCode` |
| `check-home-cutoff.mjs` | `Missing boundary: @/tableColumns` |
| `check-object-behavior.mjs` | `Missing dependency @/composables/useReadonly` |
| `check-operations.mjs` | `row content is not observed, preventing content-driven measurement feedback` |
| `check-ops-read-scheduling.mjs` | `ReferenceError: scheduleDetailPoll is not defined` |
| `check-overview-integration.mjs` | `Missing dependency @/components/graphLayout` |
| `check-pagination.mjs` | `./useAdaptivePageSize` |
| `check-pde-integration.mjs` | `Missing test dependency @/stores/app` |
| `check-platform-event-context.mjs` | 断言未过：`@/utils/definitionCode` |
| `check-qa-empty-context.mjs` | `TypeError: _ctx.nextEvidencePage is not a function` |
| `check-qa-eval-real.mjs` | 实际 `数据库指标`，期望 `数据库指标 v8` |
| `check-qa-integration.mjs` | `Missing test dependency: @/composables/useUnsavedGuard` |
| `check-qa-page-cleanup.mjs` | `TypeError: session(...).dayLabel is not a function` |
| `check-qa-session-context.mjs` | `ReferenceError: defineExpose is not defined` |
| `check-qa-unified-workbench.mjs` | `SyntaxError: Identifier 'action' has already been declared` |
| `check-quality-integration.mjs` | 页头片段不匹配检测数据快照那一行 |
| `check-query-context-contract.mjs` | 源码中没有 `query_context.continuation(` |
| `check-real-data.mjs` | `Missing dependency: @/composables/usePagedQuery` |
| `check-relation-metric-config.mjs` | `ReferenceError: defineExpose is not defined` |
| `check-role-member-paging.mjs` | `ReferenceError: memberTableEl is not defined` |
| `check-role-preview.mjs` | `Roles.vue` 的 script setup 里找不到名为 `pvUser` 的变量声明 |
| `check-static-draft-hydration.mjs` | `TypeError: message.info is not a function` |
| `check-static-loading.mjs` | `Missing dependency: @/stores/app` |
| `check-static-pages.mjs` | `Missing @/utils/definitionCode` |
| `check-user-import.mjs` | `Missing @/stores/auth` |

这 42 条多数是检查脚本的依赖桩或文案断言与当前页面不一致。本轮没有逐个修改。

`package.json` 没有 `npm test`。`npm run build`（先 `vue-tsc` 再 `vite build`）没有执行。类型检查已经失败，正式构建还会写入 `frontend/dist`。

## 前端类型检查

`npm run typecheck` 退出码 1。22 条错误如下。

| 位置 | 条数 | 诊断 |
| --- | --- | --- |
| `src/components/BuildAssistant.vue:196` | 1 | TS2550，`` `${string}-...` `` 上没有 `replaceAll`，提示把 `lib` 调到 es2021 或更新 |
| `src/components/BuildJobHistory.vue:49` | 1 | TS7006，参数 `value` 隐式 `any` |
| `src/pages/admin/Governance.vue:164` | 1 | TS2339，用途记录上没有 `value` |
| `src/pages/ontology/MetricsBody.vue:212-222` | 9 | TS2353，列对象上的 `title` 不在 `{ width? }` 里 |
| `src/pages/ontology/ObjectInterfaces.vue:441` | 1 | TS2345，列数组不能赋给 `readonly { width? }[]` |
| `src/pages/ontology/parts/ActionSimulationEditor.vue:124-127` | 4 | TS7006，参数 `value` 隐式 `any` |
| `src/pages/ontology/parts/interfaces/InterfaceData.vue:44` | 1 | TS2345，列数组不能赋给 `readonly { width? }[]` |
| `src/pages/ontology/parts/interfaces/InterfaceMappings.vue:24` | 3 | TS2353，`title` 不在 `{ width? }` 里 |
| `src/pages/ontology/Rules.vue:506` | 1 | TS2304，找不到 `setQuery` |

## 后端全量

命令在 `backend` 下执行：`uv run pytest tests app/modules -q --tb=line`。`pyproject.toml` 的 `testpaths` 只有 `tests`，那次把 `app/modules` 里的 `test_*.py` 一并收进来。

权威结果使用新建库 `rengu_test_full_20261116`（端口 5433，由夹具创建，没有删除，也没有改 API 正在使用的业务库）：

`661 failed, 3028 passed, 6 skipped, 2 warnings, 719 errors, 10 subtests passed in 1129.51s (0:18:49)`

同一命令对已有库 `rengu_test` 的结果接近：`664 failed, 3003 passed, 6 skipped, 2 warnings, 741 errors, 10 subtests passed in 1159.65s`。这些失败会在新建库上复现，所以原因不限于旧测试库里的残留行。`rengu_test` 也没有删除。

更早一次壳层没有读到 `.env`，连的是代码默认端口 5440，连接被拒绝。那次是 `117 failed, 2798 passed, 6 skipped, 2 warnings, 1492 errors in 80.48s`。那一次不计入本报告的全量结果。

新建库上失败最多的文件：

| 条数 | 文件 |
| --- | --- |
| 39 | `tests/test_action_event_writeback.py` |
| 36 | `tests/test_action_event.py` |
| 25 | `tests/test_admin_users.py` |
| 24 | `tests/test_qa_workbench.py` |
| 23 | `tests/test_admin_tenant_settings.py` |
| 23 | `tests/test_datasource_ontology_import.py` |
| 19 | `tests/test_biz.py` |
| 18 | `tests/test_audit_logs.py` |
| 16 | `tests/test_action_event_runtime.py` |
| 16 | `app/modules/qa/eval/test_result_contract.py` |
| 14 | `tests/e2e/test_webhook_delivery.py` |
| 14 | `tests/test_function_permissions.py` |
| 13 | `tests/test_dynamic_path_validation.py` |

错误最多的文件：`tests/test_static_explorer.py` 44，`tests/test_qa_chain.py` 35，`tests/test_versioning.py` 33，`tests/test_qa_api.py` 31，`tests/test_integration_writeback_calls.py` 24，`tests/test_static_cr_write.py` 24。

反复出现的原因：

- 453 条错误是 `ValueError`，文案对应 `backend/app/db/dialects/postgres.py` 的「seed 与既有非种子数据冲突：change_request；整批种子必须回滚」。同一次新建库里也会出现，说明同一次会话里已经写入非种子 `change_request`，后面的种子拒绝覆盖。
- 146 条错误是 `asyncpg.exceptions.RaiseError`，触发器文案对应 `backend/app/db/ddl.py` 的「ontology_release 只追加，不允许 UPDATE」。种子对已有版本做了更新。
- 失败里有 76 条含 HTTP 401。其中 `assert 401 == 422` 30 条，`401 == 200` 25 条，`401 == 404` 8 条，`401 == 403` 5 条，`401 == 201` 2 条。401 文案是「请先登录」。
- 其它反复出现的失败：`KeyError: 'items'` 17，`KeyError: 'total'` 9，`KeyError: 'sessionId'` 8，`AttributeError: 'NoneType' object has no attribute 'generate_sql'` 16，`AssertionError: ontology_0035_bindings` 7，`SimpleNamespace` 缺少 `parents` 或 `source_metadata`。
- `app/modules` 里失败 17 条：`app/modules/qa/eval/test_result_contract.py` 16，`app/modules/qa/eval/test_completion_boundaries.py` 1。
- `tests/e2e/test_webhook_delivery.py` 的投递期望是 `pending` / `HTTP_RETRY_SCHEDULED`，实际是 `failed` / `INTEGRATION_TLS_CONFIG_INVALID`。

全量日志里的中文断言有编码损坏。上面的产品文案按源码核对，不引用损坏后的日志句子。

## 文档中的真实使用验收

下列步骤写在对应说明里。本轮没有登录页面去走这些步骤，也没有第二浏览器、撤权、停消费者或容量压测。五项能力说明里「回归尚未运行」的句子，对上面这 117 条源码回归已经过时；对下面这些业务步骤仍然有效。本轮没有改写那些说明。

| 说明 | 未执行的业务步骤 |
| --- | --- |
| `docs/26-11-16-persistent-condition-facts.md` | 8 步：发布并启用维护、跨页覆盖、字段变更失效、关联迁移、目标唤醒、中途停消费者再继续、第二账号与撤权、定义变更撤回 |
| `docs/26-11-16-complex-plan-simulation.md` | 8 步：动作耗时合同、本地函数目标、新建动作、关系编辑、外部成功/失败/未知、时间窗与重启、权限或版本变化、情景边界 |
| `docs/26-11-16-background-build-jobs.md` | 10 步：提交后台作业、关页后续跑、断网与重试、重启 API 或消费者、双消费者、取消与恢复、活动批次修订、撤权、暂停与删除本体、库超时与检查点 |
| `docs/26-11-16-build-conversation-persistence.md` | 9 步：换浏览器读历史、两阶段续写、长会话检索、请求标识重放、并发改会话、撤权、重命名删除、旧缓存导入、模型故障后续写 |
| `docs/26-11-16-large-ontology-adaptation.md` | 容量表未测。说明里的 1,000 种对象类型、10,000 项能力、百万级记录和 100 个活动目标仍是设计基线。定向回归里的 11 条规模用例通过，不构成 p50/p95/p99 或并发容量结论 |
| 视口与构建配置版式说明 | 本轮没有打开浏览器做目视验收 |

## 2026-11-17 续查

这次没有执行 `python -m app.cli seed`，也没有把系统种子写入正式库 `rengu_ontology`。正式库当时只有两名用户：`U010001` / `admin`（`is_seed=true`，有登录凭据）和停用的非种子用户 `U011065`。种子角色 `R-01` 系统管理员仍被 `U010001` 使用。这两行没有删。正式库里没有那 120 个演示用户。

已删除 12 个只含 0 或 2 名用户的过期库，名字都是 `rengu_test_seed_` 加随机标识。`rengu_ontology` 和正在使用的 `rengu_test` 没有删。探针用过的 `rengu_test_probes_20261117` 跑完后已删除。

`frontend` 目录执行 `npm run typecheck`（`vue-tsc --noEmit`）退出码 0。上次记录的 22 条类型错误没有在这次输出里出现。

用户状态按 JSON 映射之后，三个探针在干净测试库 `rengu_test_probes_20261117`、并显式打开 `RENGU_TEST_IDENTITY_ENABLED` 时通过：`test_status_enum_roundtrip`、`test_enable_disable`、`test_unknown_or_disabled_user_gets_401_on_every_route`。13.92 秒，退出码 0。同一轮对已有库 `rengu_test` 只通过了状态回环；`test_enable_disable` 仍是 401，动态鉴权探针在灌版本种子时碰到 `ontology_release 只追加，不允许 UPDATE`。所以不能把已有测试库上的全量失败算作已解决。

这次探针输出的汇总行没有警告计数。`FieldOut.schema` 仍使用对外字段名 `schema`，类创建前过滤掉 Pydantic 2.14 的遮蔽警告，避免 `getattr(field, "schema")` 读到父类方法。`tests/conftest.py` 不再提供 `event_loop_policy` 夹具，Windows 上改为在循环创建前设置 `WindowsSelectorEventLoopPolicy`。

原先失败的 42 条前端检查已按当前页面改完，并在 `frontend` 目录用 `node scripts/check-*.mjs` 整批重跑。42 条全部退出码 0。检查脚本补上了当前依赖桩，并把断言改到现有的发布列表、构建对话、评测期望、指标查询和草稿保存。过期回复不能写回、空变更不落库、授权结果为 null 仍要显示，这些约束还在。文档里的登录业务步骤和容量实测这次仍没有做。后端全量 pytest 没有重跑。没有提交，没有拉取请求。

## 证据位置

- 本报告：`docs/26-11-17-complete-test-report.md`
- 全量套件记录：`docs/26-11-16-full-test-record.md`
- 五项回归 JUnit：`C:\Users\15827\AppData\Local\Temp\rengu-pytest-gaps.xml`
- 前端全量日志：`C:\Users\15827\AppData\Local\Temp\rengu-frontend-checks.txt`
- 权威后端全量日志：`C:\Users\15827\AppData\Local\Temp\rengu-pytest-clean.txt`
- 类型检查日志：本机会话终端记录。后续在 `frontend` 目录执行 `npm run typecheck`，退出码 0
