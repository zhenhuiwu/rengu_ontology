# C3：前端连接／绑定／同步／分页及首屏性能

指定现有会话：Cursor `agent3`，保持 Grok4.7 Extra High。工作区 `D:\项目\rengu_ontology`。

先完整读取同目录README。首轮仅只读审计，唯一允许写入：`docs/collaboration/2026-11-05-external-workers/cursor-agent3-report.md`。不改源码、不运行测试／构建／类型检查／lint或性能脚本，不访问浏览器、HTTP/MCP、DB或模型，不读凭据、不控制服务／同步／CDC、不安装依赖、不提交／推送／格式化，不新建会话或改模型。

## 必读

- `AGENTS.md`、`docs/AI-INTEGRATION.md`。
- `docs/palantir-gap-development-plan.md` 最新 `priority-current`。
- `docs/26-11-05-priority-business-verification.md`、`docs/26-11-05-assistant-memory-time-verification.md`。
- `docs/26-11-05-object-composition.md`、`docs/source-sync-diagnostics-verification.md`、`docs/26-11-03-first-screen-performance.md`。

## 审计范围

- `frontend/src/pages/data/Connections.vue`。
- `GovernedBindingModal.vue`、`ExternalReadBindingModal.vue`、`SourceDatabaseBindingModal.vue`。
- `SourceSyncPanel.vue`、`SourceSyncHealthDrawer.vue`、`CdcEventMappingModal.vue`。
- `frontend/src/api/datasources.ts`、`sourceSync.ts` 以及其直接分页／上下文依赖。

追踪连接选择、分页／搜索／首屏装载、轮询生命周期、切本体／切对象／卸载迟到响应、绑定／组合的独立版本、保存后同步状态及错误恢复。只读检查凭据表单逻辑，禁止打开或打印实际凭据。性能发现需给出具体请求触发链、循环／重复加载与规模放大条件；没有测量不能声称耗时多少或已找到“5秒根因”。

本地与原生镜像主对象、多补充来源独立聚合、0056独立组合版本不重建CDC代次、多个源动作授权合并、分页同步诊断都有后续实现／实操；不能拿旧缺口重复报告。生产规模／真实达梦重连未验，不等于这次可静态证明的bug。

后端组合编译与源事务不在主审范围，只在确有前后端合同疑问时读取入口；不要扩大为数据库或性能实测。

## 交付

最多3个有当前代码证据、用户可复现的新问题，附准确文件／行号、完整触发链、未执行复现、影响、最小建议、候选改动文件及已修记录排除。已实现未验证单列；无可靠问题明确说明。只写本人待审报告，写完停止。
