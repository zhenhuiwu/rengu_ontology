# 08 · 测试体系、本地联调接收器与验收脚本指南

[返回文档中心](../README.md) · [上一篇：接口总览与错误码手册](07-api-and-error-reference.md) · [下一篇：常见需求开发配方](09-development-cookbook.md)

> [!IMPORTANT]
> 本项目严格遵守测试授权纪律：所有自动化测试、构建检查、本地接收器实操与页面验收，均须在**获得用户明确授权后**运行；功能验证必须通过前端真实界面完成闭环。

## 后端 Pytest 测试体系（`backend/tests/`）

后端在 `backend/tests/` 下维护了 **364 个 `test_*.py` 测试文件**（其中顶层 363 个；另在 `backend/app/` 模块内有 12 个就近测试文件），所有 `tests/` 用例共享 `backend/tests/conftest.py` 提供的隔离基建：

1. **自动创建与迁移独立测试库**：
   - 自动连接或新建 `rengu_test` 库（可通过环境变量 `RENGU_TEST_DB` 为不同分支/模块指定独立库，如 `rengu_test_qa`）；
   - Session 初始化时自动运行 `alembic upgrade head` 校验迁移链完整性。
2. **零污染事务回滚机制**：
   - 每个测试用例在独立外层事务中运行，结束后整库回滚；
   - `client` 异步测试客户端在每次 HTTP 请求外包一层 `SAVEPOINT`（`session.begin_nested()`），保证测试中触发 `422`/`409` 错误不会破坏前序准备好的测试数据。
3. **安全隔离默认配置**：
   - 强制 `RENGU_ENV=test`、`RENGU_TEST_IDENTITY_ENABLED=true`、`RENGU_EMBEDDED_WORKERS_ENABLED=false`；
   - 默认将 `DASHSCOPE_API_KEY` 置空，防止单元测试意外向外部大模型计费发请求；
   - 默认冻结时钟 `RENGU_FIXED_NOW=2026-10-25T15:42:00+08:00`（单用例可用 `with clock.frozen(dt):` 任意推进时间）。
4. **快照 Section 注册隔离**：通过 `_isolated_sections` `autouse` fixture 保证各测试用例独立隔离 `versioning.sections` 注册表，互不干扰。

### 常用运行命令（在 `backend/` 目录下）

```bash
make check                                      # 提交前完整检查：ruff check + ruff format + alembic check + pytest
uv run pytest -q tests/test_versioning.py       # 定向运行单个模块测试
uv run python -m app.modules.agent.check        # 离线检查独立公共问数适配器边界（不连库）
```

---

## 本地受控联调与模拟接收器（`backend/scripts/`）

开发外部系统动作写回、超时对账、远程函数计算或长耗时异步 `remote_job` 时，无需依赖外部真实生产系统，可直接使用 `backend/scripts/` 内置的环回（`127.0.0.1`）受控接收端：

| 脚本模块（在 `backend/` 执行） | 适用场景 | 常用启动与调试参数 |
| --- | --- | --- |
| `python -m scripts.local_webhook_receiver` | 签名 HTTPS Webhook 接收端（不连库、自动生成本地测试证书与签名秘钥） | `--prepare` 初始化临时秘钥目录；`--directory <dir>` 启动；`--self-check` 离线自检 |
| `python -m scripts.local_office_receiver` | 外部 HTTP 动作写回与幂等查询接收端（默认端口 `8767`） | `--outcome SUCCESS\|FAILED`；**`--post-delay-seconds 10`**（先写回执再延迟响应，专用于复现超时与 `结果未知` 对账）；`--http --no-auth` 隔离无鉴权环回测试 |
| `python -m scripts.local_function_receiver` | 同步远程纯计算函数接收端（默认端口 `8769`，接口 `/calculate`） | `--ontology-id <id>`、`--revision <rev>`、`--token-file <path>` |
| `python -m scripts.function_job_receiver` | 持久异步计算参照服务（联调 `remote_job` 提交/进度/取消/恢复） | 独立进程启动后配置到 `RENGU_FUNCTION_TARGETS` |
| `python -m scripts.sanitize_database_export` | 离线 `pg_dump` SQL 导出文件脱敏器 | 自动清除登录凭据/会话/API Key 表并置空数据源与平台加密字段 |

---

## 前端布局验收与定向检查脚本（`frontend/scripts/`）

前端在 `frontend/scripts/` 下维护了 **159 个脚本文件**（含 **155 个 `.mjs` 检查与截图脚本**）：

### 1. 全站双分辨率一屏与规范检查（`npm run shot`）
依赖已安装的 Playwright 与本地 dev/preview 服务（端口 `5280` / `5281`），`shot.mjs` + `shot-checks.mjs` 会自动在 **`1920×1080`** 和 **`2560×1440`** 两档分辨率下校验：
- 无页面级横向/纵向溢出；
- 主区至多存在一个实际滚动区且不嵌套滚动；
- 可见 DOM 文字与输入框符合设计字号与字重；
- 浏览器控制台零 Error。

```bash
cd frontend
npm run shot -- /build/ontology/object-types          # 检查并截图单个页面
npm run shot -- --all                               # 检查并截图 nav.ts 全站路由
SHOT_BASE=http://localhost:5281 npm run shot -- /   # 针对 preview 构建产物验收
```

### 2. 常用定向检查脚本（`node scripts/check-*.mjs`）
- **视觉与三层布局**：`check-platform-design.mjs`（双主题精确色板）、`check-platform-shell.mjs`、`check-shared-layout-styles.mjs`、`check-adaptive-pagination.mjs`。
- **问答、沙盘与操作页**：`check-qa-reading.mjs`、`check-qa-unified-workbench.mjs`、`check-qa-session-context.mjs`、`check-qa-eval-real.mjs`、`check-workshop-filters.mjs`、`check-complex-plan-simulation.mjs`。
- **接入、绑定与管理**：`check-external-binding-save.mjs`、`check-source-sync.mjs`、`check-role-member-paging.mjs`、`check-api-key-copy.mjs`。
