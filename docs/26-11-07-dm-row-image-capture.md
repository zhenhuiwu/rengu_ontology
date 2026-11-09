# 达梦逐变更行镜像与旧捕获升级

## 捕获合同

新建达梦 CDC 计划使用 `capture.schemaVersion=2`。私有 journal 为每个 `readColumns` 授权列保存一对原生类型列，触发器在业务事务内直接插入 `:OLD` 与 `:NEW` 值。

| 操作 | before | after |
|---|---|---|
| insert | null | 全部授权列 |
| update | 全部授权列 | 全部授权列 |
| delete | 全部授权列 | null |

同一行连续变化 `A→B→C`，或者变化后恢复 `A→B→A`，分别保留每次已提交操作的前后状态。空值和未改变字段也在对应 image 内。业务事务回滚时，journal 一起回滚。

“完整”范围由已批准的 `readColumns` 确定。触发器不捕获未授权列。原生类型由服务端反射、方言编译并固定到 `imageColumnTypes` 与所有权配置摘要，安装和消费均重新核对。该方案不依赖源端 JSON 函数。

当前支持可无损映射为既有镜像标量的整数、小数、浮点、布尔、普通文本、日期和日期时间类型。日期时间须可核验为 0 至 6 位小数秒精度。二进制、自定义类型、仅时间类型、CLOB/NCLOB/TEXT/LONGVARCHAR 等 LOB 类型及超过 6 位的时间精度在计划阶段拒绝。现有分页基线尚未提供受控 LOB 读取，须先缩小授权列。非有限数值、列缺失、操作形状错误、主键冲突、驱动返回值类型不匹配或超过 262144 字节的单侧 image 均使整批失败，源记录保持未确认。

时间元数据查询沿用 DM 方言反射的名称解析，目录查询参数使用 `denormalize_name`，返回列名使用 `normalize_name`。这同时适用于源表和私有 journal，保留混合大小写及显式引用名称的语义。目录缺列、缺少精度、精度冲突和精度超限会返回不同的 `details.reason`。已有原生类型明确写出精度时，可用于补全空的 DATA_SCALE。

只读 `/cdc/plan` 的错误详情提供 `schema`、`table`、`column`，取得该列目录行时还提供 `dataType` 和 `dataScale`。真实高精度列返回 `reason=precision_unsupported` 及解析后的 `precision`。可通过带 `previewOnly=true` 的平台 HTTP 计划请求收集这些元数据证据，无需源端写入。

小数先按精确文本保存，并在 `sourcePosition.decimalPaths` 标识来源数值类型。生命周期求值使用按可信路径恢复的 Decimal 副本，持久化 JSON 保持原精确文本。非法路径、缺失列或损坏数值会拒绝该批，普通文本不会被猜测为数值。同步事件映射到数值字段时复用精度校验，只接受能由 JSON 数字无损表达的结果。

## 事实与当前态

每条 v2 journal 产生独立的 `ExternalCdcChange`，以 `dm:<generation>:<eventId>` 为稳定事实身份。更新操作的前后 image 进入现有生命周期核验与历史记录，使用源捕获时间。已发布的同步事件可通过显式映射进入现有事件入站和投递流程。

当前镜像仍对本批 dirty keys 查询源当前行，并更新当前态。这个查询只承担分页基线后的收敛，不生成历史 image。历史 image 不回放覆盖当前镜像，因此基线已经读到的新状态不会被较早的 journal 值覆盖。

平台在同一事务内提交事实、生命周期、事件入站/出站、镜像与待确认 ID。平台提交成功后才向源 journal 精确 ACK。ACK 失败按已持久化的 ID 重试，不能用 ID 大小作为已提交位点。迟提交且 ID 较小的源变更仍会被读取。

源捕获时间是触发器执行时间。DM journal ID 不承诺跨事务提交顺序，也没有事务分组或全局提交位点。现有安装事务栅栏仍然适用。TRUNCATE、绕过触发器的装载和管理员篡改捕获对象不在此合同内。

## 状态与同步事件

`GET /api/data/v1/external-read-bindings/{code}/cdc` 新增以下状态字段。

| 字段 | 含义 |
|---|---|
| captureSchemaVersion | 达梦源捕获版本，旧合同为 1 |
| rowImagesAvailable | 订阅合同是否具备逐变更完整授权列 image |
| historyCapability | row_images 或 current_state_only |
| captureUpgradeRequired | 旧达梦订阅需要显式升级才能提供完整历史 |

v2 达梦与 MySQL binlog 均可使用既有 `/cdc/event-mapping` GET/PUT。先读取接口返回的 `sourcePaths` 和当前已发布同步事件字段，保存时携带绑定 `version` 与 `mappingVersion`。

达梦的事件 `source` 为 `dm-trigger`，位置提供 `sourcePosition.generation`、`sourcePosition.eventId`、`sourcePosition.schemaVersion`。MySQL 保留 `mysql-binlog` 来源及现有 file/position/gtid 路径。两种来源均提供 `op`、`before`、`after` 及授权列子路径。事件类型版本或授权列改变会拒绝入站并阻止该批 ACK，须先核对映射。

## 旧订阅升级

缺少 `schemaVersion` 的已有订阅按 v1 读取，保持原有当前镜像同步。v1 仅保存主键线索，不能还原漏掉的中间状态，因此不会创建新的逐变更生命周期事实或同步事件。已有历史记录保持原样。

升级由真实所有者通过现有明确安装入口完成，所有业务请求携带 `X-Ontology-Id`。机器身份使用 Bearer API Key，并遵循相应接口权限。

运行中的旧订阅可先向 `/cdc/plan` 提交 `{"version": 当前绑定版本, "previewOnly": true}`，只读查看 v2 原生类型与 SQL 计划。接口返回新 generation、`previewOnly=true` 和是否须先暂停的 `requiresPause`。此调用只读取平台配置与源元数据，不修改订阅、游标、retiredCaptures、pendingAck 或安装状态，也不执行源 DDL。`previewOnly` 只接受 JSON 布尔值，字符串、数字和 null 返回 422。

只读预览的摘要不会保存，不能直接用于安装。确认升级时，先暂停订阅，再以省略 `previewOnly` 或 `previewOnly=false` 的正常计划请求保存安装计划，并使用该次返回的摘要。

1. 暂停目标订阅消费，保存既有待确认与恢复信息。
2. 读取当前绑定版本，调用 `/cdc/plan`。v1→v2 必须使用新 generation，新计划会保留旧 capture、旧 pendingAck 与原 planDigest 到 `retiredCaptures`。
3. 人工核对新计划 SQL、`planDigest` 和 `sourceWriteImpact`。源库安装会建立私有原生类型 journal 与触发器，需要既有 DDL、读取和事务栅栏权限。
4. 明确调用 `/cdc/install` 并携带新摘要。安装可能分步提交，失败时保留本次资源和恢复计划，按同一计划重试。
5. 明确 `/cdc/enable` 并使用 `reinitialize=true` 建立新基线，随后观察追赶与持续消费状态。
6. 重新读取能力目录、当前发布和同步事件映射，核对逐变更历史起点。

安装的触发器在业务事务内增加镜像日志写入，增加存储与写入开销。journal 写入失败会使相应业务变更失败，须在源端安装评审时确认。

旧捕获资源和未确认日志不会自动清理。新增 v2 历史从新触发器生效后开始，旧主键日志不能转换为完整历史。

## 验证范围

定向离线回归定义位于 `backend/scripts/check_dm_cdc_source_contract.py` 与 `backend/scripts/check_cdc_events.py`，覆盖连续变化与恢复、insert/delete/主键修改、精确小数和空值、坏 image 拒绝、迟提交 ID、原生时间精度、事实/生命周期逐条消费、两种来源事件合同。

本次实现期间未运行这些定义，也未执行源库安装、DDL、业务写入或服务控制。目标达梦实例上的原生类型反射、触发器安装、事务回滚、进程崩溃恢复和性能仍需另行授权验证。
