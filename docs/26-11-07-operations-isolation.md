# 运行监控与规则、QA 页面 worker 隔离

## 1. 部署结果与升级顺序

本轮新增 `ops_0062_observability`，父版本为 `data_0061_source_read_evidence`。它增量创建进程心跳和分钟样本表，保留既有业务、队列、规则、页面、镜像与 CDC 数据。当前开发环境已应用迁移，并实际执行过队列运维准备入口。

在既有备份和运维窗口内正常停止旧 API、旧混合规则/页面 worker 及其他旧版周期 worker，部署新代码。下面命令均在 `backend` 目录执行，使用已安装依赖的环境。

已有队列结构的部署执行以下命令。

```powershell
uv run alembic upgrade head
uv run python -m app.jobs.operations_setup --prepare
```

首次安装队列结构的部署执行以下命令。

```powershell
uv run alembic upgrade head
uv run python -m app.jobs.operations_setup --install-schema
```

`--install-schema` 在队列结构缺失时安装 Procrastinate schema，然后执行与 `--prepare` 相同的精确授权和索引准备。两个模式均只准备运维基础设施。运行账号须有相应结构、授权和索引管理权限。

早期已应用 `ops_0062_observability` 的环境也须执行 `--prepare`。Alembic 已记录的迁移不会重新执行后来补入的队列授权。该入口幂等补齐 `rengu_ontology_scoped` 对固定队列表、事件序列、类型和 finish 函数的所需权限，并准备终态事件索引。

准备入口使用2秒锁等待和15秒语句超时。锁争用或大表建索引超时后，由运维人员处理原因并重试。生产大表应在运维窗口先用独立、事务外的数据库管理连接预建有效同名索引，再执行准备入口。

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_procrastinate_events_ops_recent
ON public.procrastinate_events(at, job_id)
WHERE type IN ('succeeded', 'failed', 'cancelled', 'aborted');
```

恢复 API 后，分别为两个 worker 配置独立服务，并按既有运维规范设置退出重启与日志采集。

```powershell
uv run python -m app.modules.dynamic.worker
uv run python -m app.modules.qa.page_worker
```

旧混合进程须先正常停止，再启动这两个入口。页面定时刷新现在依赖第二个服务。生产启用前仍须核对原有已启用规则、页面计划和积压任务的授权，部署命令本身不激活规则或业务动作。

## 2. worker 与连接预算

| 服务入口 | 消费队列 | 周期任务 | 并发 | 队列池 |
| --- | --- | --- | --- | --- |
| `app.modules.dynamic.worker` | `rules` | `rule.sweep` | 1 | 1至4 |
| `app.modules.qa.page_worker` | `qa_pages` | `qa.page.sweep` | 1 | 1至4 |

每个入口只登记自己的任务与周期，保留原队列、任务、全局锁和周期标识。两者共用 `ReliableApp` 的归属与恢复合同。规则入口启动后通过正常队列周期接续。

两个模块入口在依赖解析前加载绝对路径 `backend/.env`，已有进程环境变量优先。Windows 使用 psycopg 所需的 Selector loop。配置与代码变化后须重启对应进程。

| 环境变量 | 默认值 | 含义 |
| --- | --- | --- |
| `RENGU_DB_POOL_SIZE` | 10 | 每进程主库池大小 |
| `RENGU_DB_MAX_OVERFLOW` | 0 | 每进程主库池额外连接 |
| `RENGU_DB_POOL_TIMEOUT_S` | 5 | 主库取连接等待秒数 |
| `RENGU_QA_DB_POOL_SIZE` | 5 | 每进程 QA 只读池大小 |
| `RENGU_QA_DB_MAX_OVERFLOW` | 0 | 每进程 QA 只读池额外连接 |
| `RENGU_QA_DB_POOL_TIMEOUT_S` | 5 | QA 只读池取连接等待秒数 |
| `RENGU_READY_TIMEOUT_S` | 3 | `/readyz` 检查期限秒数 |

Procrastinate 原生 LISTEN 另占1条连接，独立于上述队列池。因此两个专用 worker 各自的保守连接预算为主池上限加 QA 只读池上限、4条队列池连接和1条 LISTEN 连接。默认配置按每个 worker 最多20条规划，实际只读池按需初始化。API、副本、其他 worker 及专用锁连接分别累计，再与数据库连接总额核对。

本轮隔离覆盖进程、队列槽位和连接预算。CPU、内存、磁盘 IO 与数据库整体负载的硬隔离仍由部署层的容器、服务资源限制和数据库容量配置负责。

## 3. 监控入口与统计口径

在后台系统设置进入“运行与监控”，也可在设置页使用 `?tab=operations`。访问需要真实登录会话、设置页查看权限、显式 `X-Ontology-Id` 及该工作空间成员资格。恢复操作另需设置管理权限及可写上下文。

| 接口 | 用途 |
| --- | --- |
| `GET /api/admin/v1/operations/summary` | 平台进程、队列、当前工作空间状态 |
| `GET /api/admin/v1/operations/tasks` | 分页查看任务元数据 |
| `GET /api/admin/v1/operations/history` | 分页查看分钟样本 |
| `POST /api/admin/v1/operations/recover-periodic` | 人工回收符合门禁的周期任务外壳 |

平台队列和进程数据具有平台范围，工作空间计数按当前本体收窄。接口拒绝机器密钥与服务账号。展示任务元数据、聚合计数与延迟统计，任务参数、业务载荷和连接凭据不进入监控输出。

- API 和使用新版 `ReliableApp` 的 worker 每20秒写入心跳，65秒内的有效心跳计为存活。旧 worker 是否运行须结合服务管理器与部署版本核对，尚未升级登记的进程无法仅凭监控缺项判定。
- 每个进程每分钟保存一份样本，查询保留最近7天，过期物理记录分批清理。当前进程清单最多200条，达到上限时返回清单截断提示。
- HTTP 与数据库耗时按单调时钟的分钟桶聚合，启动初期覆盖进程已运行时长，稳定运行后实际覆盖约240至300秒。`p95UpperMs` 是直方图桶上界，超过最大桶时为空。HTTP 使用路由模板聚合。
- 数据库指标仅覆盖已挂接的 SQLAlchemy 主库与 QA 只读引擎，包含后台控制、权限、监控自身的 SQL。`main/functions`、`main/cdc`、`main/mirror` 等名称区分后台工作来源。原生 psycopg 队列连接和外部源驱动需通过各自运维指标观测。
- 队列待办、运行与停滞数来自当前任务状态。成功、失败数统计最近24小时内发生过对应终态事件的不同任务编号，同一任务先失败后成功可同时进入两列。
- 存储缺失或权限不足时组件返回降级信息。每个读取组件总期限2.5秒，取消导致连接失效时结束请求并返回503。独立分钟队列采样期限2秒，取消后关闭其会话，父心跳写入期限5秒。`/readyz` 默认3秒内返回就绪或503，`/healthz` 仅检查进程存活。

## 4. 周期外壳恢复

自动恢复在 worker 启动及随后每30秒执行，只检查该入口已登记、所属消费队列内的白名单周期任务。人工入口复用同一安全判定，排除默认关闭的每日模型评测，回收结果与人工审计在同一事务提交。

回收须同时满足任务仍为 `doing`、参数为空或仅含整数 `timestamp`、原生心跳超过120秒、归属锁可取得。worker 记录缺失时还须确认最近 started 记录超过120秒。符合条件后仅将原周期外壳标为 `failed`，保留任务和事件历史。

后续工作由正常周期和业务既有 claim、权限、幂等门禁接续。结果未知的外部写入继续按原运行查询回执或人工对账，禁止通过壳恢复重放业务。日志 `Retired orphan periodic shell` 可按队列、任务名和任务编号关联。

## 5. 空闲控制负担与验证边界

函数循环成功且无任务、无关联流程接续时从2秒退避到5秒，有处理数量或异常抛至 loop 时保持2秒。API 创建、取消、恢复仍通过提交后的 `BackgroundTasks` 直接派发。原 `sweep` 内部逐本体异常捕获保持既有行为，全部异常被内部捕获且汇总为0时仍可能进入5秒休眠。

CDC 在未发现配置任务时每2秒重新发现，已有配置但暂未读到变化时保持0.4秒，实际处理到变化时保持0.1秒。新增配置的首次发现受2秒间隔影响。

本说明记录部署合同与已完成的迁移、运维准备事实。前端和 HTTP 实操证据由本轮独立复验记录提供，后台回归定义尚未运行，生产故障矩阵仍需在对应部署环境完成。
