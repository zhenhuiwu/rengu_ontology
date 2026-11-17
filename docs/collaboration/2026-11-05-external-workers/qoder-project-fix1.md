# Q1 后端第一批修复：同步合同及事件重放响应

保持现有 Qoder「了解这个项目」与 DeepSeek-Flash-1017 最大，不新建会话/子代理。你的 backend1 报告已收到 completed，摘要 `70f29d2a95efb55c643dbd5b46ce67f9d710b797d5e5c02d94c77b1b44fcd4e3`。Codex 已独立读取调用链，确认本批问题。先读同目录 `data-sync-contract.md`，以该合同为准。

## 本批交付

1. 达梦/MySQL create/update 非手动方式统一在入口要求 owner，保留 connections:manage、调度/绑定/CDC 的现有保护与 FORBIDDEN 错误码。更新错误文案覆盖定时和 CDC，不扩大手动权限。不要去掉执行端 owner 检查。
2. **只修 POST 默认值**：DatasourceCreate 对达梦/MySQL 且未显式传 mode 时选择手动。保持其他类型默认值、显式旧值拒绝以及 DatasourceUpdate 整表单的原行为，避免更新旧 CDC 源时隐式暂停。建议只在 Create 子类校验，不把公共基类/数据库默认统一改成手动。
3. next_slot 的无效模式文案应列出手动、定时全量、实时（CDC），保持错误码、Cron 校验与时区算法。
4. receive() 已有 eventId 精确重放分支直接响应 deduped:true，不更改事件持久化 outcome、窗口、订阅、哈希、锁顺序或冲突校验。读取所有调用者和同文件测试断言；只修受该语义影响的重放/并发断言，不改首次入站或其他场景，不添加新响应字段。

## 唯一允许修改

- `backend/app/modules/data/router.py`
- `backend/app/modules/data/schemas.py`
- `backend/app/modules/data/mirror_scheduler.py`
- `backend/app/modules/event/ingress.py`
- `backend/tests/test_event_ingress.py`：只修改上述合同改变的既有断言，**不运行测试**。
- 本人 `qoder-project-report.md` 仅追加交付，保留原报告。

先查调用者，保持现有分层与编码风格，不引入新抽象/依赖/表结构。其余文件若确需修改，报告原因并停止扩大。流程 waiting_confirmation 超期问题留给 Codex 单独定案，本批不改自动化或 dynamic。

## 检查与禁止项

本批只做源码/调用者/断言的静态核对，报告明确“未运行任何后台测试或运行检查”。不执行 pytest、后台模块导入/编译、ruff、全量检查、集成/迁移、业务 HTTP/MCP、数据库、依赖同步、模型请求、源连接、真实 CDC 安装/启用、服务/worker控制。不得读取凭据、清理/重置、提交/推送。不要为验证启动新进程或执行业务动作。

保留已有大量未提交成果。完成后说明精确改动、兼容性、未验证边界；唯一运行例外仍为本人完成通知：

```text
node scripts/collaboration/worker-bus.mjs notify --task Q1 --status completed
```

报告全部保存后再通知；失败如实说明。完成即停，等 Codex 复核，不自动接下一个任务。
