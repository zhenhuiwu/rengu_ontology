# 09 · 常见需求开发配方（Developer Cookbook）

[返回文档中心](../README.md) · [上一篇：测试体系与本地调试工具](08-testing-and-debugging-tools.md)

本页把仁谷本体平台最常见的五类扩展开发任务整理成标准步骤清单，帮助你绕开隐藏坑位，一次写对隔离、版本、幂等与前端规范。

---

## 配方 1：新增一张业务表与数据库迁移

1. **选对基类与 Mixin（`backend/app/db/base.py`）**：
   - 需要前端业务编号（如 `ACT-...`、`QA-...`）：继承 `CodeMixin` + `MutableTableMixin` + `Base`；
   - 只追加审计/事件/命中记录：继承 `IdMixin` + `AppendOnlyTableMixin` + `Base`；
   - 仅当页面明确存在“删除/恢复”时才额外混入 `SoftDeleteMixin`。
   - **注意自动 RLS**：只要模块位于 `app.modules.<非admin且非ontology>.*`，`Base` 会自动注入 `ontology_id` 外键并把所有唯一约束改写为包含 `ontology_id`。
2. **注册 ORM 发现**：在 `backend/app/db/models.py` 中 `import` 新建的 `models.py`。
3. **编写增量迁移**：
   - 从当前链尾 `integration_0098_pending_overlay` 线性新增迁移（`cd backend && make revision m="module: desc"`）；
   - 为带 `ontology_id` 的表启用 `ENABLE ROW LEVEL SECURITY` / `FORCE ROW LEVEL SECURITY`、创建 `ontology_scope` 策略并向 `rengu_ontology_scoped` 授权；
   - 若为只追加表，逐条执行 `enable_append_only(table)`；所有 `op.execute(...)` 一次只执行一条 SQL 语句（`asyncpg` 限制）；时间列统一用 `DateTime(timezone=True)`，应用层用 `app.core.clock.now()`。

---

## 配方 2：新增后端接口并遵守只读/并发守卫

1. **挂载路由**：在 `backend/app/api.py` 的 `MOUNTS` 中将路由器挂入对应分组（如 `qa`、 `ontology`、`data`）；带冒号动作路径（如 `:submit`）必须在同路径前缀的 `/{id}` 路由之前注册。
2. **绝不误拦只读路径**：全局分组已挂 `ReadonlyGuardDep`，**查询/检索接口严禁调用 `check_writable` 或 `require_workers_enabled`**，防止在历史 `?ver=` 或只读预览 `?previewAs=` 下报 403。
3. **统一分页与错误信封**：
   - 列表分页使用 `PageParamsDep` + `repo.list_page(stmt, page)`（会自动把越界页码收拢到最后一页，不报 422）；
   - 业务错误统一抛 `AppError` 子类（见 [错误码手册](07-api-and-error-reference.md)），禁止直接抛 FastAPI `HTTPException`；
   - 跨行取号或防并发重复创建使用 `get_adapter(session).xact_lock(session, key)`。

---

## 配方 3：为本体整版发布增加新的快照 Section

1. 在 `backend/app/contracts/versioning.py` 的 `SECTION_OWNERS` 中登记 `"<sectionName>": "<module>"`。
2. 在 `backend/app/modules/<module>/sections.py` 实现 `SnapshotSectionBuilder`（`build_section` 与 `seed_section`），若支持版本回滚恢复定义表，再实现 `RestorableSection`（`restore_section(session, content, *, release_id)`）。
3. 在该 `sections.py` 导出模块级 `BUILDERS = [...]` 或幂等的 `register()` 函数。**严禁**在模块 `__init__.py` 或顶层 import 时直接调用 `register_section()`。

---

## 配方 4：新增一个受控 MCP 工具

1. 在 `backend/app/modules/qa/mcp_tools.py` 的 `TOOLS` 字典中新增 `Tool(...)`：
   - 开放给外部集成（API Key）的工具：填写明确的 `scope`（如 `objects:read`），并在 `_with_catalog` 中从当前能力目录读取合法 `enum` 范围；
   - 仅限平台内人类管理员使用的构建工具：将 `manage_pages` 设为所需页面管理权限（如 `("functions",)`），服务端会自动拒绝 API Key 调用。
2. 工具内部一律复用既有受控服务或机器接口，保持行级过滤、脱敏和审计链路完整。

---

## 配方 5：新增前端三层页面与交互细节

1. **注册页面**：在 `frontend/src/nav.ts`（或 `src/router/pdePages.ts`）配置菜单与组件导入，路由及面包屑会自动生成并接入区/页面权限过滤。
2. **选择对应层级卡片原语（`frontend/src/components/layout/`）**：
   - 列表页用 `CatalogPage.vue` + `.paged-scroll` / `.page-viewport`；
   - 实体详情页用 `DetailPage.vue` + `EntitySwitcher.vue`（自动获得 `popover` / `sidebar` 双切换模式）；
   - 子编辑器/设置页用 `SubPage.vue`。
3. **牢记 4 条前端交互铁律**：
   - **样式全走 Token**：在 `theme.ts` / `tokens.css` 取颜色、字号与圆角，同时在浅色与海军蓝模式自查对比度；
   - **防跨空间串数据**：异步请求前后校验 `app.workspaceEpoch` 与自增请求序号 `seq`；
   - **主路径零断层**：弹窗/表单主按钮（如“应用”“保存”）提交前自动归并待填输入项，筛选/参数枚举与对象引用用选择控件；
   - **权限交集展示**：在 `?previewAs=` 或 `?ver=` 下保留筛选条件和原有布局，只置灰无权操作按钮。
