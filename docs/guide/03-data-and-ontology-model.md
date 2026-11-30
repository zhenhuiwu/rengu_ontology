# 03 · 本体建模、数据源接入、版本发布与迁移指南

[返回文档中心](../README.md) · [上一篇：本地开发与部署](02-local-dev-and-deployment.md) · [下一篇：权限、编排、沙盘与 AI/MCP](04-execution-ai-and-integration.md)

## 静态语义建模资源

平台在「构建 → 本体」中维护核心语义模型（对应模块 `static/`、`interfaces/`、`delivery/`）：

- **对象类型与属性（`ObjectType` / `Property`）**：配置业务主键、标题字段、来源表映射、属性可见性与敏感度、数据冲突策略（`user_edit_wins` / `latest_source_ts`）以及生命周期定义；支持工作空间软删除、恢复与永久清理（`ontology_0093_purge_workspace`，默认工作空间不可删）。
- **关系类型（`LinkType`）**：定义有向关系及基数，支撑图谱浏览、跨跳指标、业务条件计数、行级一跳过滤与对象集遍历。
- **共享属性与对象接口（`SharedProperty` / `ObjectInterface`）**：允许多个具体对象通过显式字段映射复用属性契约与通用规则而不合并对象身份，支持接口继承（`interfaces_0066_inheritance`）和跨对象搜索（`POST /api/qa/v1/interfaces/{id}/search`）。
- **可复用对象集合（`ObjectCollection`）**：支持 `dynamic`（动态筛选条件）和 `fixed`（最多 5000 个固定主键）两种集合，可直接用于对象集求值、规则、Saga 逐项循环以及动态目标范围绑定。
- **复杂指标（`Metric`）**：支持单对象聚合、无时间快照指标（`hasTimeField=false`）、沿 `LinkType` 路径按贡献键去重防扇出的跨跳关系度量（`relationPlan`）、固定版本组合公式及 `MOM(expr)` / `YOY(expr)` 窗口对比；支持 MetricFlow 导出与点击数字下钻（`POST /api/qa/v1/metrics/{id}/drilldown`）。

---

## 数据源接入、托管物理表与状态账本

```mermaid
flowchart LR
  subgraph Sources["受控数据来源"]
    PG["PostgreSQL（同库受控表 / 托管表 ont_m_*）"]
    MySQL["MySQL（定时镜像 + 已提交 binlog CDC）"]
    DM["达梦 DM8（定时镜像 + 触发器 CDC v2）"]
    ES["Elasticsearch（单索引原生 PIT 查询）"]
  end

  PG --> Binding["受控绑定 / 多源组合（1 主 + ≤8 补充来源）"]
  MySQL --> Mirror["external_mirror_row（平台 PG 镜像）"] --> Binding
  DM --> Mirror
  ES --> Native["受控原生适配器（不入 PG 镜像）"] --> Binding

  Binding --> Ledger["双时态账本与写回覆盖（ontology_0092）"]
  Pending["在途写回预测（integration_0098 · 2 分钟窗口）"] -.includePendingOverlay=true.-> Binding
```

### 1. 四类正式数据源（`backend/app/modules/data/`）
`GET /api/data/v1/datasources/meta` 与 `connector.supports()` 统一声明支持类型（历史金仓与 ERP 仅保留只读维护与删除，服务端拒绝新建与切换进入）：
- **PostgreSQL**：支持应用同库 `public.*` 受控读取与托管表（新建仅手动模式）。
- **MySQL**：支持定时全量/增量镜像及已提交 binlog CDC，视图只支持已验证唯一键镜像。
- **达梦 DM8**：支持定时全量镜像及基于私有触发器的 CDC v2 逐变更行镜像（安装需源库 DDL 权限；达梦 TLS 身份校验尚未完成）。
- **Elasticsearch**：通过 PIT + `search_after` 原生读取（不复制全量文档到 PG，同步方式固定为手动）。

### 2. 正向建模托管物理表（`managed_storage.py` · `data_0090_managed_table_ddl`）
正向建模先建对象类型、尚无外部源表时，可通过 `POST /api/data/v1/governed-bindings/{code}:provision`（或构建计划 `managed: true`、MCP `builder_provision_managed_table`）自动建表：
- 调用数据库 `SECURITY DEFINER` 函数 `public.rengu_provision_managed_table` 创建/演进 `public.ont_m_<oid>_<slug>_<hash6>`；
- 自动启用 `FORCE ROW LEVEL SECURITY`（绑定 `rengu.ontology_id`）、确保存在 `DS-MANAGED-<oid>` 数据源并激活 `GovernedBinding`，立即开放查询与六类原生 CRUD 动作。

### 3. 多源对象组合、双时态账本与在途覆盖
- **多源对象组合（`object_composition.py`）**：主对象保持唯一主键，最多挂载 **8 个**补充来源（`managed` / `local` / `mirror`）；`1:N` 来源在左关联前先聚合保证主行不膨胀，每个来源独立校验行权限与字段治理。
- **双时态版本账本（`ontology_0092_bitemporal_overlay` / `bitemporal.py`）**：`OntologyWritebackOverlay` 与只追加 `OntologyBitemporalVersion`（`[valid_from, valid_to)` + `recorded_at`）统一记录本地与可编辑镜像的变更，支撑历史 `asOf` SQL 下推及实例时间线查看（`GET /api/qa/v1/object-sets/timeline/{object_code}`）。
  > 注意：当前全量镜像扫描已识别用户覆盖字段，但达梦/MySQL 增量 CDC 仍存在整行替换路径；若同对象同时开启“用户编辑优先”与增量 CDC，需关注冲突对齐（见 [工程化差距评估](../26-11-18-palantir-engineering-gap-assessment.md)）。
- **在途写回预测（`integration_0098_pending_overlay` / `pending_overlay.py`）**：外部动作领取写入时保存 `WritebackCall.pending_overlay`；列表/集合/操作页传 `includePendingOverlay: true` 时，在 **2 分钟内且权威值未变**的窗口叠加显示在途值；源端变化、失败或 `结果未知` 立即撤回覆盖。

---

## 变更单、整版发布与只追加快照

1. **保存即生效 vs 正式发布**：单账户构建保存立即可在工作空间内使用；**正式发布（Formal Release）**则通过全局序列变更单 `CR-NNNN` 将完整本体冻结为只追加快照。
2. **唯一发布与回滚入口（`app/contracts/versioning.py`）**：
   - `VersionService.create_version(session, change_order_ids, *, rollback_of=None, published_by, note)` 在同一事务内加全局锁 `ontology.publish` 写入 `ontology_release`（触发器 `enable_append_only` 防篡改）并写 `outbox_event`（`release.published`）；定义表展开发生在同一事务内同步完成。
   - **Section 登记规范（`app/modules/versioning/sections.py`）**：`load_sections()` 自动扫描各模块 `sections.py` 导出的 `BUILDERS` 或幂等 `register()`；禁止在 `__init__.py` 顶层 import 时直接注册。
   - 整版回滚通过传入最新版本号给 `rollback_of` 创建新版本，并在 `SAVEPOINT` 内调用 `RestorableSection.restore_section` 恢复定义表（注：函数 `Function` 不走 `ontology_release`，独立存入 `fn_version`）。
3. **发布门槛与分支交付（`versioning/precheck.py` & `delivery/`）**：
   - `POST /api/ontology/v1/releases:precheck` 与 `delivery/branches/{id}/precheck` 扫描 Workshop 页面/模板、条件、规则、认证问答及核心评测门槛（`qa_eval_gate`），阻断失效引用或未达标发布。
   - `GET /api/ontology/v1/delivery/sdk/python` 与 `openapi.json` 基于当前可见能力目录动态导出零依赖强类型 Python OSDK 与 OpenAPI `3.1.0` 契约。

---

## 数据库建模规范与 Alembic 迁移链

### ORM 模型基础约定（`app/db/base.py`）
- **代理主键与外键**：统一使用 `IdMixin`（`id bigint`）和 `CodeMixin`（对外只暴露唯一业务编号 `code`），外键一律指向对方 `id`。
- **通用 Mixin**：`MutableTableMixin`（含 `lock_version` 乐观锁与 `is_seed`）、`AppendOnlyTableMixin`（配合 `enable_append_only` 触发器）、`SoftDeleteMixin`、`OntologyVersionMixin`。
- **跨方言写入**：批量 upsert 和事务咨询锁使用 `get_adapter(session).upsert(...)` / `.xact_lock(...)`，避免直接手写 `ON CONFLICT`。

### Alembic 迁移链现状
- 全仓共有 **123** 个单线迁移文件（`0001` → `integration_0098_pending_overlay`），`procrastinate_*` 队列表已从 `alembic check` 排除。
- 修改已有业务/语义模块时，若需新增迁移，必须从当前链尾 `integration_0098_pending_overlay` 继续线性延伸，确保 `downgrade()` 正确且每条 `op.execute()` 只执行一条 DDL 语句（`asyncpg` 约束）。
- 近期核心增量迁移段：`semantics_0080–0082`（条件/事实/推演）→ `auto_ontology_0083–0084/0086–0087`（构建作业/对话/覆盖/交接）→ `qa_0085/0088/0094–0097`（规模索引/助手队列/Workshop/沙盘/滑动额度）→ `action_0089`、`data_0090–0091`、`ontology_0092–0093`、`integration_0098`（六类编辑/托管表/镜像索引/双时态/空间清理/在途覆盖）。
