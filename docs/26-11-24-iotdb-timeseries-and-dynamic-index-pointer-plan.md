# Apache IoTDB 时序数据库接入与“字段值动态指向索引/路径”跨源关系实施方案

> **文档定位**：针对工业物联网、运维观测与多库混合场景下的两大关键缺口——① **缺少 Apache IoTDB 等时序数据库原生支持**；② **当 MySQL / 达梦等关系库某条记录的字段值本身存的是目标 ES 索引名或 IoTDB 设备/测点路径时，当前无法建立跨源对象绑定与动态关系**——给出一套对标 Palantir Foundry（Time Series Properties + Dynamic Cross-Source Resolution）且完全契合仁谷本体平台架构的完整技术方案与分期计划。  
> **状态说明**：本轮仅完成深度调研与完整实施方案编写，**未修改任何前后端源码，未运行任何测试或迁移**。  
> **配套总纲**：[26-11-24-mature-ontology-master-blueprint.md](./26-11-24-mature-ontology-master-blueprint.md)

---

## 1. 现状源码诊断：为什么当前支持不了 IoTDB 和“列值存索引”关系？

通过对 `backend/app/modules/data/models.py`、`elasticsearch_source.py`、`object_composition.py`、`static/models.py` 与 `common/relation_resolver.py` 的逐行核查，定位到 **3 处底层硬限制**：

1. **数据源类型缺失时序库（`data/models.py:28-36`）**：
   - `DsType` 仅包含 `PostgreSQL`、`达梦 DM8`、`人大金仓 KingbaseES`、`MySQL`、`Elasticsearch`、`ERP`，没有 `Apache IoTDB`（及同类 TSDB）的连接器、元数据内省与时序原生查询执行层。
2. **Elasticsearch 与关系库绑定强锁死“1 对象 = 1 固定表/单索引”（`elasticsearch_source.py:137-138`）**：
   - `elasticsearch_source.py:137-138` 写死：“*只允许具体单个索引，不支持多索引别名或数据流作为对象来源*”；
   - `ObjectType.source_table` 只能静态指向一张物理表或一个固定 ES 索引名。一旦业务上按设备/产线/项目/租户分了成百上千个 ES 索引（或 IoTDB 设备路径），根本不可能人工建几百个静态对象类型。
3. **关系类型 `LinkType` 仅支持“值等值外键连接”，不支持“行级动态路由指针”（`static/models.py:292-324`、`relation_resolver.py`）**：
   - 当前所有关系都假设源对象和目标对象各自绑定了固定表/索引，通过 `source.col = target.col`（或中间表 `via`）关联；
   - **真实生产高频场景却大量存在“值即索引/值即路径”**：
     - **例 1（MySQL / 达梦 → ES 动态索引指针）**：MySQL `t_project`（或 `t_device`）里每行记录都有一列 `es_index_name`，第 1 行存 `"logs_line_a"`、第 2 行存 `"logs_line_b"`、第 3 行存 `"logs_line_c"`（甚至附带行内过滤键 `device_sn`）；
     - **例 2（MySQL / 达梦 → IoTDB 设备/测点路径指针）**：达梦 `t_equipment` 里每行存 `iotdb_device_path = "root.plant1.workshop2.cnc_01"`，或子表 `t_sensor` 每行存 `iotdb_series_path = "root.plant1.workshop2.cnc_01.spindle_temp"`；
     - **核心特征**：只有先从 MySQL / 达梦读出某条主对象记录后，才知道它对应的 ES 索引或 IoTDB 路径具体叫什么！

---

## 2. 整体架构设计：时序原生引擎 + 动态指针跨源关系

核心设计原则：**海量时序与日志绝不搬库镜像进 PostgreSQL**（沿用现有 ES 原生查询理念），通过 **“两阶段动态路由解析（主对象受 RLS 查指针值 → 白名单安全校验 → 原生并发下推 IoTDB / ES）”** 打通全平台！

```mermaid
flowchart TB
    subgraph SRC["1. 异构底层数据源"]
        RDB["关系型主数据（MySQL / 达梦 / PG）<br/>如 设备表 t_equipment:<br/>id='EQ-01', es_index='logs_line_a',<br/>iotdb_path='root.p1.w2.eq01'"]
        ES["Elasticsearch 集群<br/>logs_line_a / logs_line_b / ..."]
        IOT["Apache IoTDB（树模型 & 2.0 表模型）<br/>root.p1.w2.eq01.{temp,vibration,...}"]
    end

    subgraph MODEL["2. 本体建模双新增抽象（100% 向下兼容现有静态模型）"]
        M1["时序数据源与时序属性 (Time-Series Property)<br/>IoTDB 原生受控只读查询<br/>支持最新值 · 时间窗统计 · 降采样曲线"]
        M2["模板型动态目标对象 (bindingMode='dynamic_template')<br/>1 个对象类型对应一类同构 ES 索引 / IoTDB 设备路径<br/>定义白名单模式 + 统一逻辑 Schema"]
        M3["动态指针关系 (LinkType.linkMode='dynamic_pointer')<br/>源对象列值 -> 动态路由至目标 ES 索引 / IoTDB 路径<br/>支持复合过滤键 · 1对多数组/子表指针 · 双向反查"]
    end

    subgraph EXEC["3. 两阶段安全动态路由执行引擎"]
        S1["阶段 1：按调用者 RLS + 脱敏查询 MySQL/达梦主对象<br/>提取指针列值 ptr_value (+ 可选过滤键)"]
        S2["阶段 2：动态指针安全门禁<br/>标识符校验 + 数据源范围 + 关系 allowedPattern 白名单<br/>扇出熔断 (maxTargets<=20) + 强制时间窗"]
        S3["阶段 3：原生并发下推 ES / IoTDB<br/>自动归属回填 __parent_pk / __resolved_target"]
        S1 --> S2 --> S3
    end

    subgraph USE["4. 全链路消费（零特殊适配，开箱即用）"]
        U1["对象详情页 & Workshop（实时曲线 + 关联日志表）"]
        U2["实例图谱 & 对象集代数（跨 MySQL->ES/IoTDB 导航）"]
        U3["业务条件 / 规则告警（最近10分钟均值>阈值 / 报错频次）"]
        U4["Python SDK & 模型函数（ont.query_timeseries / ont.get_links）"]
        U5["AI 智能助手 & 构建助手（自动识别指针关系，不猜索引名）"]
    end

    RDB --> S1
    ES --> S3
    IOT --> S3
    M1 --> S3
    M2 --> S2
    M3 --> S1
    S3 --> U1
    S3 --> U2
    S3 --> U3
    S3 --> U4
    S3 --> U5
```

---

## 3. 模块一：Apache IoTDB 时序数据库原生接入方案（兼顾同类 TSDB 扩展）

### 3.1 数据源注册与双模型适配（`DsType.iotdb`）
- **数据源类型**：在 `data/models.py:DsType` 新增 `iotdb = "Apache IoTDB"`；底层抽象 `BaseTimeSeriesAdapter`（后续若需扩展 TDengine / InfluxDB / TimescaleDB，只需实现同一接口，上层零改动）。
- **完整兼容 IoTDB 两种主流数据模型（通过配置字段 `iotdb_model` 选择）**：
  1. **树模型（Tree Model，IoTDB 1.x / 2.x 最常见）**：
     - 路径层级如 `root.<storage_group>.<workshop>.<device>.<measurement>`；
     - 元数据内省：`SHOW DATABASES` → `SHOW DEVICES root.<scope>.** LIMIT ...` → `SHOW TIMESERIES root.<device>.*` 自动发现设备模板与测点数据类型（`BOOLEAN / INT32 / INT64 / FLOAT / DOUBLE / TEXT / STRING / TIMESTAMP`）。
  2. **表模型（Table Model，IoTDB 2.x 新一代标准）**：
     - 结构如 `database.table(time, tag_cols..., attribute_cols..., field_cols...)`；
     - 元数据内省：`SHOW DATABASES` → `SHOW TABLES` → `DESC <table>`，识别 `TIME / TAG / ATTRIBUTE / FIELD` 列类别，天然支持按 `TAG` 过滤。
- **连接协议与安全边界**：
  - 优先支持 **IoTDB REST API v2**（轻量异步 `httpx`，天然复用本仓 DNS IP Pinning + TLS 校验 + 响应体积上限 + `trust_env=False`，无阻塞线程风险）；同步支持可选 **IoTDB Native RPC Session（6667 端口）** 连接池用于高吞吐批量读取；
  - 账号强建议只读权限，查询层硬拦截所有非 `SELECT / SHOW / COUNT` 语句，严禁写/删/建时序语句通过查询通道执行。

### 3.2 IoTDB 查询原语（面向海量点位的原生下推）
绝不把十亿级原始采样点拉进 Python 内存，全部下推至 IoTDB 原生算子：
1. **最新快照查询（`latest`）**：下推 `SELECT LAST <measurements> FROM <path>`，毫秒级返回各测点最新值与时间戳；
2. **时间窗聚合查询（`aggregate`）**：下推 `SELECT AVG(x), MAX(x), MIN(x), COUNT(x), FIRST_VALUE(x), LAST_VALUE(x) FROM <path> WHERE time >= :start AND time <= :end`；
3. **降采样曲线查询（`downsample`）**：下推 `GROUP BY ([start, end), interval)`（树模型）或 `DATE_BIN`（表模型），根据请求时间跨度自动计算安全步长（保证单条曲线返回点数 `<= 1000` 点，既适合前端 ECharts 渲染，又能直接喂给异常检测模型）；
4. **原始明细分页查询（`raw_points`）**：强制带时间窗口（默认最近 1h，上限可配）+ 硬 `LIMIT <= 2000` + 游标分页（按 `time > :last_ts`），杜绝深 `OFFSET`。

### 3.3 IoTDB 在本体中的两种一等建模形态
- **形态 A · 时序属性（Time-Series Property / TSP，对标 Palantir Foundry）**：
  - 在 MySQL / 达梦主对象（如「数控机床」）上新增一种属性配置：`source_kind = "timeseries"`，绑定：
    - 时序数据源（`DS-IOTDB-01`）；
    - **静态测点路径** 或 **引用本对象某列作为动态设备/测点路径**（与模块二无缝统一！）；
    - 测点名、单位、默认展示模式（最新值 / 过去 1 小时均值 / 趋势迷你图 Sparkline）。
  - 对象列表页可展示最新值/摘要，打开对象详情或 Workshop 自动渲染交互式时序趋势图。
- **形态 B · 时序观测对象（固定表或动态模板对象）**：
  - 适用于 IoTDB 2.0 表模型或树模型同构设备组，直接抽象为只读观测对象参与对象集查询、业务条件、告警规则与指标计算。

---

## 4. 模块二：“MySQL / 达梦字段值存的是目标索引/路径”动态指针关系方案

这是彻底打通“关系型主台账（MySQL / 达梦） + 动态分索引 ES / 动态路径 IoTDB”的核心架构创新。

### 4.1 四种典型真实数据结构，一套模型全覆盖

| 场景编号 | MySQL / 达梦里存的值是什么 | 目标源类型 | 路由方式示例 |
|---|---|---|---|
| **P1 · 单值 ES 索引名** | `t_device.log_index = "logs_device_a"` | Elasticsearch | 直接查索引 `logs_device_a` |
| **P2 · ES 索引名 + 行内过滤键** | `t_device.log_index = "logs_line_2026"`, `device_sn = "SN01"` | Elasticsearch | 查索引 `logs_line_2026` 且 `term(device_id="SN01")` |
| **P3 · ES 索引前缀/模板或数组** | `t_project.index_prefix = "proj_09"` 或 `indices = ["idx_a","idx_b"]` | Elasticsearch | 经模板 `logs_{value}_*` 展开并在白名单内匹配后查询 |
| **P4 · IoTDB 设备路径 / 测点全路径 / 2.0 表名** | `t_equipment.iotdb_path = "root.plant1.line2.eq01"` 或子表 `t_sensor.series = "root.p1.eq01.temp"` | Apache IoTDB | 直接路由 `FROM root.plant1.line2.eq01`（或指定测点/表）并叠加时间窗 |

### 4.2 元模型扩展设计（100% 向下兼容已有对象与关系）

#### 1. 模板型动态目标对象（`ObjectType` 绑定扩展）
当基于 ES 或 IoTDB 创建目标对象（如「设备运行日志」「传感器遥测记录」）时，在受控读取绑定中新增 **`bindingMode = "dynamic_template"`**：
- **`datasourceCode`**：指向已授权的 ES 或 IoTDB 数据源；
- **`allowedTargetPattern`**：强制配置的索引/路径白名单模式（如 ES `logs_line_*`、IoTDB `root.plant1.**`），必须是数据源总范围的子集；
- **`sampleTarget`**：任选 1 个真实存在的样本索引/设备路径（如 `logs_line_a` / `root.plant1.line2.eq01`），一键内省生成标准的属性 Schema（对象属性、类型、时间列）；
- **`allowDynamicFields`**：可选布尔项，开启后当个别动态索引多出少量扩展字段时，仍可在详情中作为扩展属性安全展示（受脱敏策略管控）。

#### 2. 动态指针关系（`LinkType` 新增 `linkMode = "dynamic_pointer"`）
在现有 `LinkType`（默认 `linkMode = "value_join"`，零改动老关系）上增加可空 JSONB 列 `pointer_spec`，支持创建**指针型关系**：
```json
{
  "linkMode": "dynamic_pointer",
  "targetDatasourceCode": "DS-ES-01",
  "pointerKind": "es_index | es_index_pattern | iotdb_device | iotdb_series | iotdb_table",
  "sourcePointerProp": "es_index_name",
  "sourceMultiValue": false,
  "viaPointerTable": null,
  "pointerTemplate": "{value}",
  "allowedPattern": "logs_line_*",
  "extraFilterBindings": [
    { "sourceProp": "device_code", "targetField": "device_sn", "op": "eq" }
  ],
  "timeField": "@timestamp",
  "defaultTimeWindow": "24h",
  "maxTargetsPerQuery": 20,
  "onTargetMissing": "empty_with_warning"
}
```
- **亮点细节**：
  - `viaPointerTable` 支持“设备主表 → 中间映射表（记录 1 个设备对应的多个 ES 索引或 IoTDB 测点路径） → 目标源”的 1 对多映射；
  - `pointerTemplate` 支持列值仅存后缀编号（如列值存 `"line01"`，模板写 `"logs_{value}"` 或 `"root.factory.{value}"`），灵活适配各种老系统命名规范；
  - `onTargetMissing = "empty_with_warning"`：如果某台新设备在 MySQL 里填了 `es_index = "logs_new_dev"` 但 ES 尚未产生首条日志（404 索引不存在），遵循 `AGENTS.md` 显式状态分层原则，返回空数组并附清晰提示“目标索引尚未创建”，**绝不因单台设备无日志导致整批查询 500 崩溃**！

### 4.3 运行时两阶段动态路由解析（正向 + 反向全闭环）

1. **正向遍历（MySQL/达梦主对象 → 动态 ES 索引 / IoTDB 路径）**：
   - **Step 1**：对源对象（MySQL/达梦镜像或本地表）按**当前访问者 RLS 行权限 + 字段脱敏**执行查询，取出命中行的主键、`sourcePointerProp` 与 `extraFilterBindings` 对应列值；
   - **Step 2**：经 `pointerTemplate` 构造目标索引名或 IoTDB 路径，**逐条通过安全门禁**：
     - 严格正则校验（ES 仅允许 `[a-z0-9][a-z0-9_.-]*`、严禁 `.` 开头系统索引与 `..`/斜杠；IoTDB 仅允许合法路径段 `root.[A-Za-z0-9_`]+`、严禁分号/注释/SQL 关键字注入）；
     - 同时匹配数据源范围与关系 `allowedPattern` 白名单；
     - 去重后若超过 `maxTargetsPerQuery`（默认 20，上限 50），截断并返回 `truncated: true` 与分页提示；
   - **Step 3**：按目标索引/路径并发下推原生查询（ES 用单次 `_msearch` 合并查询多个动态索引，大幅降延迟；IoTDB 并发批量查询，自动按时间窗降采样），结果按源对象主键聚合回填。
2. **反向遍历（从 ES 日志 / IoTDB 异常 → 反查所属 MySQL/达梦主对象）**：
   - 当已知目标记录所属的 `_index`（ES）或 `device_path`（IoTDB）时，按 `pointerTemplate` 反向还原出列值 `val`，直接下推 `WHERE source_pointer_col = :val`（受主对象 RLS 过滤）精准定位到 MySQL / 达梦里的所属设备或项目！
3. **跨源权限天然继承**：
   - 因为动态索引/路径的值来源于 MySQL / 达梦主对象受 RLS 过滤后的可见行，**若某用户只被授权查看“华东厂区”的设备，他天然只能解析并查询到华东厂区设备所指向的 ES 索引与 IoTDB 测点路径**，无需在 ES 和 IoTDB 里再重复配一套复杂的业务组织权限！

---

## 5. 全平台消费联动（AI 助手 · 函数与模型 · 规则 · 实例图谱 · 构建助手）

1. **AI 智能助手（问答 + Goal + 透明思考 `AgentTrace`）**：
   - 在能力目录 `/meta/capabilities` 与 `ontology_subgraph` 中完整暴露：
     - 对象的时序属性清单（支持查最新值、区间统计、趋势）；
     - 动态指针关系元信息（明确标注“沿此关系可自动根据主对象字段路由至对应 ES 索引或 IoTDB 路径”）。
   - 新增 1 个原生只读工具 **`query_timeseries`**（`objectType`, `objectId`, `seriesPropOrLink`, `start`, `end`, `mode: latest|aggregate|downsample`, `interval?`），并让既有 `query_relation` / `query_object_set` 原生支持遍历 `dynamic_pointer` 关系！
   - **真实提问效果**：用户问“*查一下昨天告警过的华东设备，把它们最近 2 小时在 IoTDB 里的温度峰值和对应 ES 日志里的 ERROR 条数拉出来对比*”，AI 自动先查达梦设备 → 动态路由 IoTDB 算峰值 & 动态路由各设备专属 ES 索引统计 ERROR → 融合展示对比表与曲线，全程在 `AgentTracePanel` 透明可见具体路由到了哪几个索引/路径！
2. **Python 本体函数 & 模型中心（与专案 4 联动）**：
   - `OntologySdk` 新增 `ont.query_timeseries(object_type, object_id, prop_or_link, start=..., end=..., mode="downsample", interval="5m")`；
   - `ont.get_links(object_type, object_id, relation_code)` 自动支持动态指针关系，直接拿到该设备对应 ES 索引的日志列表；
   - 在预测性维护场景中：Python 函数或 Logic Flow 一行代码拉出 IoTDB 降采样波形 + ES 报错计数 → 传给模型中心注册的异常检测/剩余寿命预测（RUL）ML 模型 → 输出 `ont.edit` 维保工单提案！
3. **业务条件与告警规则**：
   - 业务条件支持引用时序属性聚合（如 `avg(spindle_temp, last 10m) > 85`）与动态指针关系计数（如 `count(error_logs, last 1h) >= 5`），自动驱动持续监测、告警与 Saga 自动化流程。
4. **前端对象详情、实例图谱与构建助手**：
   - **对象详情页**：自动多出「时序监测」面板（ECharts 双主题趋势曲线 + 时间范围快捷切换 `15m / 1h / 24h / 7d` + 降采样粒度）及动态指针关联记录列表（顶部展示当前解析到的真实 ES 索引名 / IoTDB 路径，可点击溯源）；
   - **构建助手自动识别**：内省 MySQL / 达梦样本行时，若识别到某列值符合当前空间已配 ES 索引模式或 `root.*` IoTDB 路径，主动向用户推荐建立“动态指针关系”或“时序属性绑定”。

---

## 6. 数据库增量设计、安全门禁与分阶段实施计划

### 6.1 数据库增量（合并入总蓝图迁移 `M-5`，全表强 RLS）
- **扩展 `datasource`**：`DsType` 枚举新增 `iotdb`；新增可空列 `tsdb_config_json`（保存 `iotdb_model: "tree"|"table"`、协议 `rest_v2|native_rpc`、默认路径/库范围、默认最大时间窗与点数上限）。
- **扩展 `external_read_binding`**：新增可空列 `binding_mode`（默认 `'static'`，新增 `'dynamic_template'`）与 `template_spec_json`（`allowedTargetPattern`、`sampleTarget`、`timeField`、`allowDynamicFields`）。
- **扩展 `link_type`**：新增可空列 `link_mode`（默认 `'value_join'`，新增 `'dynamic_pointer'`）与 `pointer_spec_json`（指针类型、源列、模板、白名单、附加过滤键、默认时间窗与扇出上限）。
- **扩展 `property`**：复用 `derivation_json` 或新增 `timeseries_spec_json` 支撑对象一等时序属性（支持静态路径或引用本对象动态路径列）。

### 6.2 分阶段实施计划（纳入总蓝图，低风险渐进落地）

| 阶段 | 核心交付 | 验收要点（获授权后经真实前端界面验证） |
|---|---|---|
| **Phase TS-1 · IoTDB 连接器与原生受控查询（约 1 周）** | `DsType.iotdb` 注册、测试连接、树模型/表模型元数据内省；`iotdb_source.py` + `iotdb_native.py`（REST v2 + 可选 Native RPC、DNS Pinning、防注入校验、`latest`/`aggregate`/`downsample`/`raw_points` 四原语）；前端数据连接页新增 IoTDB 配置表单 | 在「数据连接」页可视化接入真实 IoTDB，测试连接通过，内省出设备/测点或表结构，且越界路径/非只读语句被拦截 |
| **Phase TS-2 · 动态索引/路径指针绑定与关系引擎（约 1–1.5 周）** | 模板型动态对象 `binding_mode="dynamic_template"`（同时放通 ES 与 IoTDB）；`LinkType` 新增 `link_mode="dynamic_pointer"`（含单值/多值/模板/附加过滤键/白名单门禁/扇出熔断/404 优雅降级）；两阶段动态路由引擎（正向 + 反向）+ ES `_msearch` 合并优化；前端「关系类型」页可视化创建指针关系并即时试跑验证 | 在 MySQL/达梦主对象（某列存 ES 索引名、另一列存 IoTDB 路径）上通过前端成功创建两条动态指针关系；打开不同主对象详情，自动路由拉取各自专属 ES 索引日志与 IoTDB 曲线；测试受限行权限用户无法越权查到未授权设备的索引/路径 |
| **Phase TS-3 · 时序属性、AI 助手与函数全链路打通（约 1 周）** | 对象时序属性（TSP）与详情页双主题 ECharts 趋势图；AI 助手新增 `query_timeseries` 工具与 `query_relation` 动态指针透明支持（在 `AgentTracePanel` 展示解析到的具体索引/路径）；Python SDK 新增 `ont.query_timeseries()` 与 `ont.get_links()` 透传；构建助手支持自动识别指针列 | 在智能助手直接提问某设备的实时温度曲线与对应专属 ES 报错日志，核验无需手输索引名即准确作答并附轨迹；在 Python 函数中调用 `ont.query_timeseries()` 喂给模型中心预测模型并跑通 |
