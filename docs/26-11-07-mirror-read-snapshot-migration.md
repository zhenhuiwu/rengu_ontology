# 镜像读取快照权限增量

本次增量为专用只读账号增加受限镜像状态投影，用于在业务读取的同一个 PostgreSQL 可重复读事务内核对镜像版本。部署管理员通过项目既有 Alembic 入口应用 `data_0059_mirror_read_snapshot`。

## 升级已有部署

1. 按部署既有流程备份平台数据库，并核对本次代码与配置指向该部署的平台库。
2. 在服务端核对 `RENGU_QA_READONLY_DATABASE_URL` 已配置现有专用只读账号，并指向同一平台数据库。配置继续保存在服务端密钥或环境配置中。
3. 在后端目录执行项目迁移入口。

```powershell
uv run --no-sync alembic upgrade head
```

当前增量链为 `interfaces_0058_contracts` → `data_0059_mirror_read_snapshot`。升级创建 `public.external_mirror_read_snapshot` 视图，并将该视图的 `SELECT` 授予现有 `rengu_ontology_scoped` 与配置中的只读用户名。用户名作为 SQL 标识符严格转义。配置指向尚未建立的数据库角色时，迁移明确失败，由部署管理员先准备实际角色后继续升级。

## 投影与本体边界

视图采用 `security_barrier`，底层关系固定为 `public.external_mirror_state`。视图使用所有者权限访问原表，自身的显式本体条件取自当前事务的 `rengu.ontology_id`，该条件是投影的隔离边界。原表强制行级安全配置保留。应用继续由 `scope_readonly_conn` 设置本体，再通过原只读连接查询视图。

投影只包含本体、对象编码、状态版本、绑定摘要、运行编号、扫描编号、完整性、待验证与重启标志、上一绑定摘要及三个数据时间标量。`read_mode` 以标量区分普通镜像与 CDC。应用依据这些列构造读取合同所需字段。

该视图撤销 `PUBLIC` 权限，并为指定角色授予 `SELECT`。部署账号通过此投影读取快照证据，API 对象、字段、行范围、用途与掩码授权继续由受控读取入口执行。有关视图权限与安全屏障的数据库语义见 [PostgreSQL CREATE VIEW](https://www.postgresql.org/docs/current/sql-createview.html)。

## 更换专用只读账号

迁移时会读取当时配置中的用户名。后续更换账号时，由部署管理员将新角色的既有业务读取授权与以下单项快照授权一起接入。角色名使用实际部署名称，并按 SQL 双引号标识符规则转义。

```sql
GRANT SELECT ON public.external_mirror_read_snapshot TO "actual_readonly_role";
```

随后更新服务器只读连接配置，并按原部署方式重启相应 API 连接池。此授权属于部署管理，业务集成仍通过 HTTP API 或 MCP 访问。

## 业务验收

管理员核对迁移回执后，通过真实对象查询、接口分页、关系指标及固定版本组合指标检查业务结果。相同逻辑读取中的本地计数、行数据与各镜像版本应来自同一可重复读事务。跨物理源的结果仍报告各来源独立快照。

视图缺失或专用账号缺少该视图权限时，接口返回脱敏的 `503 READ_SNAPSHOT_UNAVAILABLE`。开始读取前镜像版本与已装载来源合同发生冲突时，接口返回 `409 READ_SNAPSHOT_CHANGED`。实际部署与业务验证结果由执行迁移的主任务记录。
