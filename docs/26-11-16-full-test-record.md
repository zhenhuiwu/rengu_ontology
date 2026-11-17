# 2026-11-16 全量测试记录

记录本轮先改掉的三项前端失败，以及随后跑过的前端检查脚本和后端 pytest。数字只来自这次命令输出。写这份记录时没有跑 `vue-tsc`、`vite build`，没有开浏览器，没有提交。

类型检查、运行态探测、迁移版本核对和五项能力定向回归写在 [26-11-17-complete-test-report.md](26-11-17-complete-test-report.md)。上面关于 `vue-tsc` 的句子只描述写本记录当时的范围。

## 三项失败

这三项在修改后单独重跑，退出码都是 0。

| 脚本 | 改动 | 重跑结果 |
| --- | --- | --- |
| `frontend/scripts/check-action-used-by.mjs` | `ActionTypes.vue` 补回 `dryRun()`：未就绪、有未保存修改、身份预览或草稿时直接返回，否则只打开试运行表单。检查脚本补上事件页所需的 `@/stores/app`、`@/utils/eventOutcome`、主题色和分页桩。 | 通过。输出：`Action used-by and real dry-run checks passed` |
| `frontend/scripts/check-shared-layout-styles.mjs` | `ObjectInterfaces.vue` 去掉 1200px 媒体查询里把 `.detail-content` 写成 `var(--space-4)`、把 `.detail-tabs` 写成 `0 var(--space-4)` 的两条。基础样式继续用 `--detail-body-padding` / `--detail-inline-padding`。同一断点下 `tokens.css` 已把 `--detail-inline-padding` 收成 `--space-4`。省略号规则保留。侧栏宽度仍是 `var(--list-width)`，不再写死 260px。 | 通过。输出：`Shared layout styles passed` |
| `frontend/scripts/check-platform-shell.mjs` | 抽出 `SideNav` 函数后按 ES2022 编译，`[...new Set(...)]` 不再被降成对 `Set` 无效的 `__spreadArray`。分组键恢复为 `data`、`ontology-资源`、`ontology-语义`、`loose`。调试用的 `console.log` 已删。 | 通过。输出：`Platform shell passed` |

## 前端全量

工作目录 `frontend`。范围是 `scripts/check-*.mjs` 共 144 个，加上 `scripts/check_imports.py`。墙钟 70.40 秒。

结果：通过 103，失败 42，合计 145。`check_imports.py` 通过（169ms，输出「引用检查通过」）。上面三项都在通过名单里。`check-shot.mjs` 通过，耗时 11196ms。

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
| `check-quality-integration.mjs` | 页头片段不匹配 `/class="t-12 c-3">检测数据快照 <span class="num">{{ dataCutoff }}/` |
| `check-query-context-contract.mjs` | 源码中没有 `query_context.continuation(` |
| `check-real-data.mjs` | `Missing dependency: @/composables/usePagedQuery` |
| `check-relation-metric-config.mjs` | `ReferenceError: defineExpose is not defined` |
| `check-role-member-paging.mjs` | `ReferenceError: memberTableEl is not defined` |
| `check-role-preview.mjs` | `Roles.vue` 的 script setup 里找不到名为 `pvUser` 的变量声明 |
| `check-static-draft-hydration.mjs` | `TypeError: message.info is not a function` |
| `check-static-loading.mjs` | `Missing dependency: @/stores/app` |
| `check-static-pages.mjs` | `Missing @/utils/definitionCode` |
| `check-user-import.mjs` | `Missing @/stores/auth` |

这 42 条没有在本轮逐个改。多数是检查脚本的依赖桩或文案断言落后于当前页面。

## 后端全量

命令在 `backend` 下执行：`uv run pytest tests app/modules -q --tb=line`。`pyproject.toml` 的 `testpaths` 只有 `tests`，这次把 `app/modules` 里的 `test_*.py` 一并收进来。

测试库由 `tests/conftest.py` 从 `RENGU_DATABASE_URL` 改库名得到。本次把库名设为 `rengu_test_full_20261116`，由夹具在端口 5433 上新建，没有删除原有的 `rengu_test`，也没有改正在给 API 用的业务库。

权威结果（新建库，退出码 1）：

`661 failed, 3028 passed, 6 skipped, 2 warnings, 719 errors, 10 subtests passed in 1129.51s (0:18:49)`

同一命令先对已有库 `rengu_test` 跑过一次，形状接近：`664 failed, 3003 passed, 6 skipped, 2 warnings, 741 errors, 10 subtests passed in 1159.65s`。所以这些失败不是只由旧测试库里的残留行造成的。

更早一次没有读到 `.env`，连的是代码默认端口 5440，连接被拒绝。那次是 `117 failed, 2798 passed, 6 skipped, 2 warnings, 1492 errors in 80.48s`，不作为本次结果。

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

错误和失败里反复出现的原因：

- 453 条错误是 `ValueError`，文案对应 `backend/app/db/dialects/postgres.py` 的「seed 与既有非种子数据冲突：change_request；整批种子必须回滚」。同一次新建库里也会出现，说明会话进行中已有非种子 `change_request`，后面的种子拒绝覆盖。
- 146 条错误是 `asyncpg.exceptions.RaiseError`，触发器文案对应 `backend/app/db/ddl.py` 的「ontology_release 只追加，不允许 UPDATE」。种子对已有版本做了 `ON CONFLICT DO UPDATE`。
- 失败里有 76 条含 HTTP 401。其中 `assert 401 == 422` 30 条，`401 == 200` 25 条，`401 == 404` 8 条，`401 == 403` 5 条，`401 == 201` 2 条。401 文案是「请先登录」。
- 其它反复出现的失败：`KeyError: 'items'` 17，`KeyError: 'total'` 9，`KeyError: 'sessionId'` 8，`AttributeError: 'NoneType' object has no attribute 'generate_sql'` 16，`AssertionError: ontology_0035_bindings` 7，`SimpleNamespace` 缺少 `parents` 或 `source_metadata`。
- `app/modules` 里失败 17 条：`app/modules/qa/eval/test_result_contract.py` 16，`app/modules/qa/eval/test_completion_boundaries.py` 1。

两条警告：

- `backend/app/modules/event/schemas.py:28`：`Field name "schema" in "FieldOut" shadows an attribute in parent "ApiModel"`。
- `tests/conftest.py` 覆盖 `event_loop_policy`，pytest-asyncio 提示该夹具将来会去掉。

`tests/e2e/test_webhook_delivery.py` 的投递期望是 `pending` / `HTTP_RETRY_SCHEDULED`，实际是 `failed` / `INTEGRATION_TLS_CONFIG_INVALID`。

这次没有把通过数写成容量保证。新建的测试库 `rengu_test_full_20261116` 还在端口 5433 上，没有删除。
