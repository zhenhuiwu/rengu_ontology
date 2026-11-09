# ES 与多数据源：第二轮真实流程验收

本轮在前一轮 PG＋ES 的基础上补测 **MySQL 受控镜像＋ES 原生读取**，并继续检查 ES 原生聚合、日期、空值、权限和深分页。实际发现了错误结果并修复，没有只以“请求成功、页面能显示”作为通过依据。

验收跨 2026-11-06 至 2026-11-07，使用独立 Chrome、固定 **2560×1440**，正常 admin 登录。数据准备和读取均通过平台 HTTP/实际工作台；只有本轮专用 ES 索引的合成文档通过 ES REST 管理接口创建和调整。没有直接连接平台库、MySQL 或达梦取数，没有执行动作，没有运行后台测试。

## 这轮发现并修复的根因

| 问题 | 修复与复验 |
|---|---|
| ES 把 `IS NOT NULL` 当成 `IS NULL` | PostgreSQL 方言将否定保存在 `Is.negate`，适配层原先忽略它。修复正反谓词；多源历史观测由错误 0 条恢复为 3 条，温度去重为 2。原生非空文本查询也正确保留空串。 |
| 同一数值的 JSON 整数/浮点形式被重复计数 | 按声明的数值类型归一为有限 Decimal 后去重，`20` 与 `20.0` 视为同一值；关联身份键仍保持严格类型，不将字符串或布尔值混成数值。 |
| ES 分组的次级 DESC 反转了 NULL 位置 | 分离非空与空值，仅排序非空部分，按明确的 NULLS FIRST/LAST 拼接。 |
| 上层会话排序又覆盖了修好的 NULL 位置 | 排序合同支持真实字段或真实 SELECT 输出别名，以及可选 `nullsFirst`。贯通校验、SQL 回写与续问保存；保留聚合主排序及分组次排序。只允许已验证投影别名，不接受任意排序表达式。 |
| 常量 CAST 曾直接丢掉类型转换 | 仅接受可证明无损的有限转换，其他返回明确不支持，不能把 `1.8 AS INTEGER` 当成原始 1.8 下推。此项补了回归定义，没有运行后台测试。 |
| LIKE 左侧 CAST 曾忽略类型与长度 | 仅允许文本字段转 TEXT 或无长度 VARCHAR；不支持的截断转换不能直接移除。实际 TEXT＋LIKE 返回 M1-NEW；VARCHAR(2)＋LIKE 明确拒绝，等价修复也不能改掉原条件。 |
| 排序输出别名可能绕过底层字段的筛选权限 | 在当前 SQL 作用域内追溯投影别名、序号及派生来源，对实际属性检查 filter 权限；歧义时拒绝。真实页面验证读取温度允许、别名排序及聚合别名排序拒绝。 |
| 排序权限解析对大写 CTE/派生来源可能误拒 | 按 PostgreSQL 标识符规则匹配来源：未引用转小写，引用保留精确大小写；只沿当前作用域追溯，冲突拒绝。已独立源码复核并补定义，未单独实操 CTE 路径。 |
| 日期分组生成不支持的语法后直接失败 | 给模型补充 ES 单源日期技能：DATE_TRUNC、AT TIME ZONE、DATE 标签；单源语法不支持时最多进行一次受控等价修复。来源、筛选、字段、聚合、日期粒度、时区和排序不得改变。实际 UTC/上海日界线已通过；不能把日改月来“修好”。 |
| MySQL 配置库名没有在所有入口强制生效 | 共用 schema 校验覆盖目录、内省、导入、绑定、镜像及 CDC；未传列表或传空列表均限定为配置库。保留真实大小写，不把 PG 数据库名当作 schema。 |
| 多源步骤内的来源时间还带 ISO 格式 | 对公开步骤来源时间也统一秒级展示；没有修改数据库原生时间类型。 |

源错误与修复后记录保存在 [验收证据](evidence/es-multisource-followup/)。`numeric-distinct-before-fix.json`、`numeric-distinct-before-proof.json`、`group-null-before-fix.json`、`date-group-before-fix.json` 保留了修复前失败或错数。

## 数据与隔离范围

- 工作空间 **10：流程可靠性合成验收**：复用既有 `ReliabilityDevice` 表镜像和 `ReliabilityDeviceView` 视图镜像，只读三条合成基础记录。没有修改 MySQL 源表或原业务记录。
- 为上述空间追加一个专用 ES 连接、对象 `MirrorDeviceObservation` 和三条验收关系；没有修改已有规则或动作。
- 工作空间 **13：ES聚合边界合成验收**：独立单源定义，读取同一个专用索引，验证原生 SQL 路径。
- 专用索引 `rengu-es-multisource-mw5485sf` 最终四条合成观测：设备 1 有两条历史温度 10、20.0；设备 2 有一条温度 20；另有一条孤立设备 999、温度 99。基础设备 3 没有观测。
- `nullable_text` 分别为缺失、NULL、空串、`x`；`active` 有两条 false。用以区分空值、空字符串与假值。
- 孤立观测时间设为 `2026-11-05T23:30:00Z`，其余在 11 月 6 日 UTC；用于实际验证 UTC 与北京时间的不同日界线。
- 曾短暂追加一条排序专用孤立观测，使 a 组数量为 2；验证完已删除。最终索引仍是上述四条，读取授权已恢复。

MySQL 来源为**镜像快照**，ES 来源为**原生读取**。回答中的当前 readAt 不是 MySQL 源库实时性保证；镜像的 dataCheckedAt/dataPublishedAt 另行展示。没有将 full 镜像解释为 CDC 已追平。

## 实际通过的流程

通过真实结果的 **24 项业务断言**，详见 [business-assertions.json](evidence/es-multisource-followup/business-assertions.json)。这不是后台单元测试。

| 场景 | 真实结果 | 证据文件 |
|---|---|---|
| MySQL 镜像关联 ES 每台最新观测 | 三台设备；1→warning/20，2→ready/20，3→空；孤立观测不混入 | `case-mirror-latest.json` |
| 全历史温度精确去重 | 关联得到 3 条观测，非空温度去重数 2 | `case-numeric-distinct.json` |
| 一对多统计主体与子记录 | 基础设备去重 3，真实观测 3，不把左关联缺失行算成观测 | `case-base-count.json` |
| 主体分数每台只算一次 | 总分 95；模型可以省去不影响该总分的冗余关联，未重复累加 | `case-fanout-sum.json` |
| 最新观测过滤、主体排序及 Top1 | id=2、score=40、temperature=20 | `case-top1.json` |
| 多源续问保留其余条件 | 仅将基础 score 改为 >=40，仍返回正确 Top1 | `case-keep-score.json` |
| 表→视图→ES 两跳 | 三个真实读取步骤、两条指定关系，返回三台设备并保留缺失观测 | `case-two-hop.json`、`final-fixture-and-plan.json` |
| COUNT 空值与空串 | 总量 4，非空文本 2，非空文本去重 2 | `case-native-counts.json` |
| 原生数值聚合 | SUM 149、AVG 37.25、MIN 10、MAX 99、去重 3 | `case-native-sum.json` |
| IS NOT NULL 的记录身份 | 仅 M2（空串）和 M999（x），不是两条空值记录 | `case-native-not-null-rows.json` |
| false 不是空值 | active=false 数量 2 | `case-native-false.json` |
| 空集合聚合 | COUNT=0，SUM/AVG=NULL | `case-native-empty-sum.json` |
| 数量并列，次级降序且 NULL 最后 | c、b、a、NULL | `group-null-after-fix.json` |
| 主次排序优先级同时生效 | 临时 a 组数量为 2 时：a/2、c/1、b/1、NULL/1 | `group-order-priority.json` |
| UTC 自然日 | 11-05 为 1，11-06 为 3 | `case-native-day.json` |
| 北京时间自然日 | 11-06 为 4 | `case-native-day-local.json` |
| 允许使用等价日期标签语法 | UTC 日期标签和分桶仍为 1＋3，没有换时区或漏文档 | `case-native-format.json` |
| 字段授权与工作空间隔离 | 撤销 temperature 后不返回该字段、排序 422；本体13读取只属于10的对象404；授权恢复 | `es-field-and-workspace-boundaries.json` |
| MySQL 配置库边界 | office_demo 预览成功；别库预览明确拒绝，不读取别库。当前错误由导入入口包装为 INTROSPECT_FAILED/502，具体范围原因可见 | `mysql-schema-boundary.json` |
| ES 真分页及深分页回查 | 10025 条，第1/2页不重复；每页5条第2005页正确。现场约198/167/576毫秒，仅为本机样例 | `es-pagination-recheck.json` |
| 清理及原暂停状态 | 临时排序文档删除、源恢复4条、授权恢复；工作空间10仍保持原暂停状态 | `final-fixture-and-plan.json` |
| 可读不等于可排序 | 同一临时用途下读取四条温度记录成功，普通别名与 SUM 别名排序均 GOVERNANCE_DENIED；原空治理策略已恢复 | `governance-order-read-vs-filter.json` |
| 无损文本 CAST＋LIKE | TEXT 转换后查询 wa 前缀，准确返回 M1-NEW/warning | `cast-like-live.json` |
| 有损 CAST 不静默执行 | VARCHAR(2) 截断再 LIKE 的请求明确 ES_QUERY_UNSUPPORTED，未追加伪成功结果，未用旧表格当新结果 | `cast-like-live.json` |

两跳结果及来源可在工作台下方展开。所有页面操作固定 2560×1440，页面 scrollWidth=clientWidth=2560；本轮未修改前端源码，未重复运行已通过的前端类型检查。最后一次 API-only 重启后，真实页面重新验证读取允许、两种别名排序拒绝，随后再次确认治理策略恢复。前端与 API `/healthz` 均返回200，见 `final-ui-health.json`。

![MySQL表镜像→视图镜像→ES，两跳真实查询与来源步骤](evidence/es-multisource-followup/multi-source-panel-2560.jpg)

## 没有冒充通过的项目

### 达梦当前连接

使用已保存连接和用户此前提供的参数分别通过平台连接测试，均返回 **-70019**。TCP 5236 可达不等于数据库登录已经成功。本轮没有因此修改真实达梦业务定义、清理源表或声称 DM＋ES 已通过。

证据见 [dm-current-connection.json](evidence/es-multisource-followup/dm-current-connection.json)。官方附录将该代码列为网络通讯失败；官方排查也涉及可登录服务、会话上限或登录模式，需结合服务端日志确认实际原因，不能仅凭端口通就推断账号、驱动或平台代码一定正常。[达梦官方错误码附录](https://eco.dameng.com/document/dm/zh-cn/pm/programmer-appendix)、[官方数据库访问排查](https://eco.dameng.com/document/dm/zh-cn/faq/faq-dm-databse.html)。

### 镜像中断与恢复

工作空间10原本 `workersPaused=true`。手动镜像请求返回 `409 WORKSPACE_PAUSED`；没有擅自恢复整个空间的自动化，以免启动旧规则或动作。因此本轮没有制造该空间的 partial 镜像，也没有宣称完成中断、删除对齐及 CDC 追平的故障恢复验收。已验证的是其既有 full、删除对齐的镜像与 ES 的实际联查。

### 其余边界

- 未运行后台测试、pytest、全量回归、迁移测试或独立后台编译/导入检查。新增测试文件仅是回归定义，没有声称执行通过。
- 常量 CAST 的未知转换拒绝、一次语法修复的全部语义保护分支以源码复核和回归定义为主；列 CAST 的无损文本读取及截断转换拒绝已实操。日期普通请求和允许等价语法的请求已实际通过，未强制伪造模型错误来冒充触发所有修复分支。
- ES9、生产 TLS、多分片大规模并发、大整数/高精度金额的精度边界，尚未在本轮验收。
- 多源仍有既有 10000 行完整中间集、200 行最终展示及防循环/超时边界；跨来源没有统一事务快照。

## 已有部署需要注意什么

本轮没有新增数据库表迁移；正常更新代码并重启 API 即可加载语义修复。保留原本地配置和加密密钥，不用开发机配置覆盖部署机。

MySQL 配置库名现在是服务端强制边界，不能再依赖一个连接去读取未登记的其他库：

1. 配置库与对象来源 schema 一致时，无须删除或重建已有对象、字典和指标。
2. 如果过去通过同一连接登记了别库对象，为那个真实库建立独立连接，再将对象映射、读取授权对齐到正确连接；保留原对象编码和已录入的语义定义。
3. 通过正常页面重新同步并核对 complete、stale、deletionsAligned；在验证完成前保持明确不可用状态，不用旧镜像冒充新来源。
4. 不强制改成小写，按源库真实名称和大小写配置；PostgreSQL/金仓的 database 与 schema 仍是两个概念。

本轮未打包、提交、推送或导出数据库；前后端继续运行，收尾只退出并关闭独立测试浏览器。
