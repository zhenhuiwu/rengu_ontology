# 07 · 接口总览、状态机字典与错误码手册

[返回文档中心](../README.md) · [上一篇：数据库表全景与 Seed](06-database-schema-and-seeds.md) · [下一篇：测试体系与本地调试工具](08-testing-and-debugging-tools.md)

> 机器调用与外部软件集成的逐字段请求体示例，请配合查阅 [AI 集成指南（AI-INTEGRATION.md）](../AI-INTEGRATION.md)；本页聚焦日常开发与排障中最常查阅的**请求规范、核心状态机、接口分域总表及高频错误码字典**。

## 公共请求头与响应规范

| 请求头 | 适用范围 | 说明 |
| --- | --- | --- |
| `X-Ontology-Id` | 所有业务请求（必填） | 正整数工作空间编号；缺失返回 `422 ONTOLOGY_CONTEXT_REQUIRED` |
| `Authorization` | 机器 API / MCP | `Bearer rg_live_...` 或 `rg_test_...`；人类浏览器使用 `rengu_session` HttpOnly Cookie |
| `Idempotency-Key` | 动作、任务、批提交 | 1–80 位字母/数字/下划线/连字符（沙盘/Workshop 批次用 UUID）；同键异体返回 `409 IDEMPOTENCY_CONFLICT` |
| `X-Data-Purpose` | 启用用途治理时 | 当前授权的数据用途编码 |
| `X-Request-ID` | 可选（透传） | 全链路响应头与日志 `[request_id]` 关联标识（异步 Worker 日志中通常为 `-`，改用 `runId`/`eventId` 定位） |

**统一错误响应体**（`backend/app/core/errors.py`）：

```json
{
  "code": "SUBMISSION_CRITERIA_FAILED",
  "message": "提交条件未满足",
  "details": {"failed": [{"name": "状态检查", "fail": "当前不可执行"}]},
  "requestId": "req-..."
}
```

---

## 核心业务状态机字典

1. **动作运行状态（`ActionStatus`）**：
   - `待确认`（`confirm` 策略或等待用户确认）→ `审批中` → `执行中` → `成功` / `失败` / `结果未知` →（对账后）`已对账`；撤回态为 `已撤回`。
   - **关键约束**：进入 `结果未知` 后严禁换键重发或自动重试，必须由有权限成员对账确认外部真实结果；仅 `失败` 态允许以新幂等键重新提交。
2. **变更单状态（`CrStatus`）**：`草稿` ↔ `审核中` → `doing` → `已发布`。
3. **目标任务状态（`QaTask`）**：
   - 运行控制态：`queued`、`running`、`waiting_input`、`paused`、`waiting_confirmation`、`waiting_action`、`unknown`、`blocked`、`budget_exhausted`、`completed`、`failed`、`cancelled`。
   - 独立验收态（`acceptance.status`）：`report_ready`（报告已交付）、`goal_verified`（独立重读核验达成）、`not_met`（未达成）、`unverifiable`（缺失证据或采样中断）。
4. **评测题四态**：`通过`、`失败`、`不可判定`（`last_result=NULL`、`evaluation.status="unknown"`）、`未运行`（`unrun`）。

---

## 高频 HTTP 接口分域总览

| 业务领域 | 关键方法与路径 | 说明 |
| --- | --- | --- |
| **认证与会话** | `POST /api/auth/v1/login`、`GET /session`、`POST /logout`、`POST /password` | 浏览器同源登录、会话检查与改密 |
| **工作空间与发布** | `GET /api/ontology/v1/workspaces/current`、`POST /workspaces/{id}:pause-workers` / `:resume-workers`、`GET /releases/current`、`POST /releases:precheck`、`:formal` | 空间状态、Worker 启停、预检门禁与只追加正式发布 |
| **能力与生态导出** | `GET /api/ontology/v1/meta/capabilities`、`/meta/resources`、`/meta/resources/objects/{code}/readiness`、`GET /ontology/lineage`、`GET /delivery/sdk/python`、`GET /delivery/openapi.json` | 能力发现、对象工程诊断、定义血缘、零依赖 Python OSDK 与 OpenAPI 3.1 |
| **数据源与托管表** | `POST /api/data/v1/datasources:test`、`import-preview`、`import-to-cr`、`PUT /external-read-bindings/{code}`、`POST /external-read-bindings/{code}/cdc/(probe\|plan\|install\|enable)`、`PUT /governed-bindings/{code}`、`POST /governed-bindings/{code}:provision`、`GET/PUT /external-read-bindings/{code}/composition` | 连接测试、内省导入、CDC 全链路、自动初始化托管表 `ont_m_*` 与多源组合 |
| **条件、推演与沙盘** | `POST /api/ontology/v1/business-conditions/{id}/evaluate`、`GET/PUT /business-conditions/fact-maintenance`、`POST /api/qa/v1/object-sets/evaluate`、`GET /object-sets/timeline/{code}`、`POST /scenarios`、`POST /scenarios/{id}:(recalculate\|submit)`、`POST /scenarios:compare`、`POST /instance-graph:(expand\|path\|alerts)` | 条件核验、事实维护、OBDA/DuckDB 代数求值、双时态时间线、40 步虚拟沙盘与实例图谱 |
| **动作、事件与 Saga** | `POST /api/ontology/v1/machine/actions/{id}:execute`、`GET /machine/action-runs/{runId}`、`POST /internal/v1/events`、`GET/POST/PUT /api/ontology/v1/automations`、`GET /automation-runs`、`POST /automation-runs/{code}:decide-approval` | 机器执行与查回执、外部事件入站、Saga 流程编排与审批推进 |
| **智能助手、Workshop 与 MCP** | `POST /api/qa/v1/workbench/dispatch`、`POST /api/qa/v1/assistant-queue`、`POST /api/qa/v1/pages:from-workbench`、`PUT /pages/{pid}/workshop`、`POST /api/qa/v1/interfaces/{id}/search`、`POST /api/qa/v1/metrics/{id}/drilldown`、`POST /api/qa/v1/mcp` | 统一问答入口、共用排队、生成操作页、共享接口跨对象检索、指标下钻与无状态 MCP |

---

## 高频核心错误码排查字典

| 错误码 | HTTP 状态 | 典型触发位置 | 原因与处理建议 |
| --- | --- | --- | --- |
| `VALIDATION_FAILED` | 422 | 全局参数校验 | 请求字段缺失或类型错误，查看 `details.fields` |
| `UNAUTHORIZED` / `PASSWORD_CHANGE_REQUIRED` | 401 / 403 | `admin/login.py` | 未登录、会话失效或首次登录尚未改密 |
| `CSRF_ORIGIN_REJECTED` | 403 | `admin/login.py` | 浏览器写请求缺失或跨非法 Origin，核对代理 Host 与 `RENGU_AUTH_ALLOWED_ORIGINS` |
| `READONLY` | 403 | `common/context.py` | 处于 `?ver=` 历史回放或 `?previewAs=` 预览态禁止写入（`details.mode` 标明原因） |
| `VERSION_CONFLICT` | 409 | 各编辑/发布模块 | `lockVersion` 或 `baseDigest` 过期，重拉最新版再提交 |
| `IDEMPOTENCY_CONFLICT` | 409 | 动作/任务/作业入口 | 同一 `Idempotency-Key` 携带了不同的业务参数或目标 |
| `SUBMISSION_CRITERIA_FAILED` | 422 | `action/checker.py`、`integration/execution.py` | 动作提交前校验不通过，按 `details.failed` 检查参数或对象权威状态 |
| `ACTION_DEFINITION_VERSION_MISMATCH` | 409 | `dynamic/service.py` | 调用方传入的 `expectedTypeVersion` 与当前已发布动作版本不一致 |
| `ACTION_RESULT_UNKNOWN` / `ACTION_RECONCILE_REQUIRED` | 409 | `automation/router.py`、`dynamic/service.py` | 动作处于 `结果未知` 挂起，需先在动作中心按 `runId` 完成人工对账 |
| `SQL_REJECTED` | 403 | `common/sql_guard.py` | 问数 SQL 含非只读 SELECT、未登记表或未配置 `RENGU_QA_READONLY_DATABASE_URL` |
| `FEDERATED_MEMORY_LIMIT` / `FEDERATED_NUMERIC_RANGE` | 409 | `ontology_algebra/duck_runtime.py` | 跨源联邦查询超过 192MB 临时内存配额或 38 位十进制精度，请缩小范围或分页 |
| `FORMAL_RELEASE_QUALITY_BLOCKED` / `RELEASE_IMPACT_BLOCKED` | 409 / 422 | `versioning/precheck.py` | 正式发布或分支合并遇到失效引用或未通过 `qa_eval_gate` 核心题集门槛 |
| `QA_CONTEXT_CONFLICT` | 409 | `qa/router.py`、`workbench_service.py` | 并发会话 `expectedHead` 过期，调用 `GET /sessions/{sid}?settled=true` 恢复 |
| `QA_GOAL_WINDOW_TOO_LARGE` | 409 | `qa/goal_read_window.py` | 单次操作需求量超出整个 60s 滑动额度窗口容量 |
| `DATABASE_BUSY` | 503 | `core/errors.py` | 主库连接池等待超时（响应头带 `Retry-After: 2`），检查并发或连接池配置 |
