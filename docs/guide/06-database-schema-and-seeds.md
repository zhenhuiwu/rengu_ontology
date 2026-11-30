# 06 · 数据库表结构全景、RLS 自动隔离与 Seed 体系

[返回文档中心](../README.md) · [上一篇：前端开发与视觉规范](05-frontend-ui-conventions.md) · [下一篇：接口总览与错误码手册](07-api-and-error-reference.md)

仁谷本体平台在 PostgreSQL 17（配合 `pgvector` 与 `pg_trgm` 扩展）之上管理 **182 张 ORM 表**（汇总导入于 `backend/app/db/models.py`），并通过 **123** 个线性 Alembic 迁移脚本持续演进。

## 为什么不同本体的数据不会串库？—— 两段式自动 RLS 机制

平台并非靠人工手写 `WHERE ontology_id = ?` 来防止串数据，而是由底层 ORM 与数据库会话钩子在**建表定义期**与**事务执行期**双重强制完成：

```mermaid
flowchart LR
  ORM["1. ORM 类继承 Base\n(app/db/base.py)"] -->|"__init_subclass__ (除 admin/ontology 外)"| Inject["自动注入 ontology_id 外键\n重写 UniqueConstraint / UniqueIndex 首列为 ontology_id"]
  Req["2. HTTP / Worker 开启事务"] -->|"SQLAlchemy after_begin 事件\n(app/common/ontology.py)"| Downgrade["SET LOCAL ROLE rengu_ontology_scoped\nset_config('rengu.ontology_id', oid)\n加共享咨询锁防空间删除冲突"]
  Downgrade --> PG["3. PostgreSQL FORCE ROW LEVEL SECURITY\n策略 ontology_scope 拦截所有读写"]
```

- **表设计通用 Mixin（`backend/app/db/base.py`）**：
  - `IdMixin`：所有表统一使用自增代理主键 `id bigint`，外键一律指向对方 `id`。
  - `CodeMixin`：在 `id` 基础上增加唯一业务编号 `code`（对外 API 只暴露 `code`，如 `CR-0016`、`ACT-...`）。
  - `MutableTableMixin`：含 `created_at`、`updated_at`、`created_by`、`is_seed`、`lock_version`（乐观锁）。
  - `AppendOnlyTableMixin`：用于版本、审计、事件、命中记录等只追加表，配合数据库触发器 `enable_append_only(table)` 禁止 `DELETE`、`TRUNCATE` 和实质性 `UPDATE`。
  - `SoftDeleteMixin`：仅前端明确支持删除/恢复的表使用（`deleted_at` / `deleted_by`）。

---

## 核心表结构按业务域分览

### 1. 平台基础与工作空间（共享表，不加 `ontology_id`）
- **身份与授权（`admin`）**：`sys_user`、`auth_credential`、`auth_session`、`auth_login_throttle`、`sys_role`、`sys_role_scope`、`sys_role_member`、`sys_tenant`、`sys_org`、`api_key`、`service_account`、`api_key_usage`、`api_key_call`、`platform_setting`
- **审计与运维监控（`admin`）**：`audit_log`、`audit_export_job`、`audit_export_row`、`ops_process`（心跳）、`ops_sample`（分钟采样）
- **工作空间（`ontology`）**：`ontology_workspace`（含 `workers_paused` / `deleted_at`）、`ontology_member`、`ontology_role_binding`

### 2. 本体定义、共享接口与发布快照
- **版本快照（`versioning`）**：`ontology_release`（整版 JSON 快照、`ver`、`parent_id`、`rollback_of_id`、`snapshot_sha256`）
- **静态定义与变更单（`static`）**：`object_type`、`property`、`object_view`、`link_type`、`link_quality`、`onto_qa_path`（及 `_step` / `_example`）、`metric`、`metric_input_snapshot`、`dimension`（及 `dim_level` / `dim_value` / `dim_mapping`）、`knowledge`、`knowledge_apply`、`change_request`（及 `cr_event` / `cr_target` / `cr_item` / `cr_check` / `cr_impact` / `cr_trial`）
- **接口与交付（`interfaces` / `delivery`）**：`shared_property`、`object_interface`、`object_collection`、`definition_branch`、`definition_package_install`

### 3. 数据接入、托管物理表与双时态状态账本
- **数据源、镜像与 CDC（`data`）**：`datasource`、`datasource_run`、`datasource_table`、`governed_binding`、`external_read_binding`、`external_mirror_state`、`external_mirror_row`、`external_mirror_run`、`mirror_history_snapshot`、`mirror_history_row`、`external_cdc_subscription`、`external_cdc_change`、`quality_check`、`quality_run`、`quality_schedule_cursor`
- **动态托管表**：正向建模自动生成的 `public.ont_m_<oid>_<slug>_<hash6>`（开启 Force RLS）
- **双时态账本与虚拟沙盘（`ontology_algebra`）**：`ontology_writeback_overlay`、`ontology_bitemporal_version`、`qa_virtual_scenario`、`qa_virtual_scenario_batch`
- **演示业务数据（`biz`）**：`store`、`product`、`biz_order`、`order_line`

### 4. 执行引擎、规则、Saga、事件、函数与业务条件
- **动作定义与运行（`action` / `dynamic`）**：`action_type`、`action_type_rule`、`action_param`、`submission_criterion`、`ontology_edit_rule`、`side_effect`、`action_type_version`、`action_run_daily_stat`、`action_run`、`action_run_log`、`action_run_daily_counter`、`alert`、`alert_log`、`decision_log`
- **规则与生命周期（`dynamic`）**：`rule`、`rule_version`、`rule_draft`、`rule_hit`、`rule_schedule_cursor`、`rule_schedule_run`、`scenario_template`、`scenario`、`scenario_result`、`scenario_impact`、`lifecycle`（及 `_version` / `_state` / `_transition` / `_draft` / `_change`）
- **Saga 自动化流程（`automation`）**：`automation`、`automation_run`、`automation_step_run`
- **事件与集成对账（`event` / `integration` / `notifications` / `common`）**：`event_type`、`event_payload_field`、`event_envelope_field`、`event_subscription`、`event_type_version`、`event`、`event_delivery`、`event_delivery_record`、`event_dedup`、`event_daily_stat`、`ext_system`、`source_write_binding`、`writeback_call`（含 `pending_overlay`）、`reconcile_task`、`notification`、`outbox_event`
- **函数与语义条件（`functions` / `semantics`）**：`function`、`fn_param`、`fn_use`、`fn_version`、`fn_invocation`、`fn_job`、`business_condition`、`business_condition_version`、`condition_observation`、`condition_fact_maintenance`、`condition_maintained_fact`、`condition_fact_dependency`

### 5. 智能助手、构建助手、Workshop 与评测
- **问答、工作台与评测（`qa`）**：`qa_session`、`qa_session_option`、`qa_turn`、`qa_turn_event`、`qa_favorite`、`qa_permission_request`、`qa_page`、`qa_page_card`、`qa_page_share_member`、`qa_page_subscription`、`qa_template`、`qa_template_card`、`qa_workshop_batch`、`qa_cert`、`qa_cert_variant`、`qa_eval_question`、`qa_eval_gate`、`qa_eval_run`、`qa_eval_fail`、`qa_feedback`、`qa_freq_question`、`qa_synonym_link`、`qa_object_type_view`、`qa_query_log`、`qa_task`、`qa_task_step`、`qa_goal_profile`、`qa_goal_trigger`、`qa_goal_trigger_receipt`、`qa_goal_event_cursor`、`qa_goal_event_seen`、`qa_quality_trigger`、`qa_quality_event`、`assistant_message_queue`、`assistant_message_progress`、`ontology_resource_index`、`ontology_catalog_revision`
- **构建助手（`auto_ontology`）**：`ontology_build_plan`、`ontology_build_conversation`、`ontology_build_message`、`ontology_build_job`、`ontology_build_job_event`
- **历史办公试点（`office`）**：`office_profile`、`office_asset`、`office_ticket`、`office_operation`

---

## 12 阶段 Seed 加载顺序与脱敏导出

在空白开发库执行 `cd backend && make seed` 时，`app/seeds/registry.py` 按以下外键依赖顺序在**同一事务内**完成幂等写入：
`admin` → `data` → `integration`（只写 `ext_system`）→ `biz` → `versioning`（组装 `ontology_release`）→ `static` → `action` → `event` → `dynamic` → `demo_mainline` → `integration_runs`（`writeback_call` / `reconcile_task`）→ `qa`。

> [!TIP]
> 如需导出数据库用于迁移或演示分发，可使用离线脱敏脚本 `python -m scripts.sanitize_database_export`（位于 `backend/scripts/`）：它在不连接数据库的情况下处理 `pg_dump` 导出文本，自动清除 `auth_*`、`api_key*` 敏感表内容并将数据源/设置密文列置空。
