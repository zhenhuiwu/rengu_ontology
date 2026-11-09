# 外部系统页面重整

本次将外部系统改为“系统列表 → 系统详情”，不调整已保存的系统、接口、授权或调用记录。

## 页面组织

- 系统列表：搜索名称、编号或供应商，查看系统概况，点击“详情”进入系统。
- 基本信息：查看连接、认证、执行策略和关联动作；在这里维护系统、授权与探测配置。
- 系统接口：独立搜索、用途筛选和分页，配置请求、响应及字段映射。
- 调用记录：独立结果筛选、分页和详情。结果未知仍走对账，不增加自动重试。
- 返回列表保留列表搜索和分页；详情链接可直接打开，原调用详情链接继续有效。

## 接口兼容

`GET /api/data/v1/ext-systems` 沿用服务端分页，并转发搜索条件。

`GET /api/data/v1/ext-systems/{id}/http-endpoints` 无分页参数时仍返回完整的 `{version,endpoints}`；带 `page/size/kw/purpose` 时返回 `{version,items,total,page,size}`。接口目录存储为最多32项的配置集合，筛选与分页在服务端完成。

接口编辑时显式读取完整版本快照，保存仍使用原整集合 PUT 和版本锁。分页结果不会作为完整目录提交；版本冲突保留输入并要求重新加载，防止覆盖其他修改。

无需数据库迁移。原动作绑定、接口选择器与数据库写回授权继续使用已有契约。

## 验证记录

已完成以下检查，范围只覆盖本次改动：

- `npm run typecheck`：通过。
- `node scripts/check-external-navigation.mjs`：通过。执行真实页面脚本的内存场景，覆盖按需取数、独立分页、跨本体旧响应隔离、23个接口中单项编辑保留完整目录、版本冲突及错误恢复；没有调用后台或源库。
- 浏览器实际操作：固定 2560×1440，使用 admin 登录与本体1的现有记录；系统搜索、进入详情、编辑取消、接口新建取消、调用记录第2页、失败筛选、调用详情和刷新恢复、探测配置取消、返回列表保留搜索均可用。业务请求均显式携带 `X-Ontology-Id: 1`。
- 通过受控浏览器网络失败检查错误和重试，失败不会回填演示数据；重试后恢复真实列表。
- 白色和海军蓝均已查看；1920×1080及2560×1440下整页无横向溢出，分页可见；修正悬浮构建助手遮挡分页条数选择器的问题。

浏览器未保存或删除任何系统、接口、授权，不调用外部业务接口。当前示例 CRM 的动作授权接口因缺少部署适配器返回 `503 RECONCILE_UNAVAILABLE`，页面按真实结果提示；没有声称该示例的外部系统已联通。真实接口目录为空，非空目录分页编辑的23项场景由定向内存检查覆盖。

没有运行后台测试、全量回归、打包或推送。无需迁移现有数据库。

操作记录：[verification.json](evidence/external-systems-redesign/verification.json)。

### 页面截图

系统列表：

![系统列表](evidence/external-systems-redesign/05-system-list-navy-2560.jpg)

基本信息：

![基本信息](evidence/external-systems-redesign/06-system-overview-navy-2560.jpg)

接口管理：

![接口管理](evidence/external-systems-redesign/08-interfaces-navy-2560.jpg)

调用记录：

![调用记录](evidence/external-systems-redesign/07-calls-navy-2560.jpg)
