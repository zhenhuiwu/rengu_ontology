# 复杂指标与既有本体适配

指标支持三种计算方式。普通公式用于单个对象的受控聚合，关系明细聚合用于沿已发布关系计算明细口径，指标引用用于组合固定版本口径及时间窗口。

业务读取通过平台 HTTP API 或 MCP 完成。集成前读取能力目录，取得当前本体真实的对象、属性、指标和关系编码。定义或发布变化后重新读取能力目录和 `releases/current`。接入要求见[本体平台 AI 集成指南](AI-INTEGRATION.md)。

## 1. 在页面创建和查询

1. 进入“构建 → 本体 → 指标”，选择“新建指标”或编辑已有指标，填写名称、API、单位和口径版本。
2. 将“计算方式”设为“关系明细聚合”，在“起始对象”选择已发布对象。根对象默认别名为 `base`。
3. 在“关系路径”选择父对象、已发布关系及正反方向，再选择“保留未关联对象”或“只保留匹配对象”。前者保存为 `left`，后者保存为 `inner`。同一对象类型可沿不同分支出现，通过不同别名区分角色。
4. 在“度量与贡献粒度”添加度量，填写唯一度量编码，选择聚合方式、贡献对象和跨组归属。度量字段可从真实属性中选择，也可展开“高级行表达式”填写受限计算。`count` 留空按贡献身份计数。
5. 在“可查询分组”配置维度编码、名称和真实字段。查询接口的 `groupBy`、`filters` 使用这里的维度编码。通用“允许维度”标签不会自动建立关系明细字段映射。
6. “最终公式”引用裸度量编码，例如 `COALESCE(lineAmount, 0) - COALESCE(refundAmount, 0)`。支持四则运算、`COALESCE`、`ABS` 和 `ROUND`。对象字段放在各度量行表达式中。
7. 需要按日期范围计算时，在“时间字段”选择关系图中的日期或日期时间字段。默认过滤使用 `alias.prop` 引用，与查询筛选同时生效。“缺少时间时”的默认范围用于问数补全，直接查询仍按请求参数执行。
8. 经原定义保存流程保存口径。保存后的实际版本在指标详情和版本记录中查看。“查询”抽屉可以选择当前或历史口径，选择当前快照或最近若干天，再选择分组和筛选。

切换口径版本后，查询抽屉先清空分组与筛选。先执行整体查询，再从该次响应返回的 `dimensions` 选择历史口径真正允许的维度。查询分页、时间设置和来源信息均在同一抽屉内展示。

未配置时间字段的指标可查询当前快照。日期范围、日周月分桶及窗口计算需要明确时间字段。

## 2. 贡献粒度和一对多关系

每项度量的 `grain` 是贡献对象别名数组。平台将这些别名对应的真实业务主键组成身份元组，在结果分组内按该身份确定贡献，再执行聚合。

例如订单同时关联订单明细与退款记录。明细金额的贡献粒度选择明细对象，退款金额的贡献粒度选择退款对象。两项度量分别计算，再按相同分组键对齐。订单下有两条金额均为 10 的真实明细时，两条身份均保留，金额合计为 20。用 `SUM(DISTINCT amount)` 会错误合并相同金额，不能代替身份粒度去重。

未使用的 `left` 分支可裁剪。已保存的 `inner` 分支继续约束匹配对象集合，省略分支通过相关存在性条件保留语义。同一父对象下多个必需子分支必须由该父对象共同满足。

### 跨组归属

| 设置 | 页面名称 | 计算约束 |
|---|---|---|
| `exclusive` | 禁止跨组 | 同一贡献身份只能落入一个结果分组，分组包含日期桶及所选维度 |
| `per_group` | 每组独立 | 同一贡献身份可在多个组分别计入，每组内仍按身份校验和去重 |

例如按订单状态分组统计门店贡献，同一门店可能关联多个状态。若业务含义是“每种状态涉及的门店”，门店度量需要显式选择 `per_group`。各组之和可能超过整体值。若业务要求唯一归属，则保留 `exclusive` 并修正分组或贡献口径。

`COUNT` 和 `count_distinct` 在度量对齐后缺少该组贡献时返回零。`SUM`、`AVG` 等空聚合保留 NULL，需要补零时由最终公式显式使用 `COALESCE`。左关联没有子对象时跳过该子对象的贡献身份。

### 数据和粒度错误

关系指标业务错误使用 `METRIC_RELATION_INVALID`，具体原因位于 `details.reason`。

| 原因 | 含义 | 处理 |
|---|---|---|
| `RELATION_IDENTITY_INVALID` | 本次请求涉及的来源主键为空或重复 | 核对来源真实身份和绑定，修正数据或选择业务上合理的干净范围 |
| `RELATION_CARDINALITY_VIOLATION` | 关系声明为唯一的一侧实际不唯一 | 核对关系键、声明基数和来源数据 |
| `RELATION_GRAIN_VALUE_CONFLICT` | 同一贡献身份和分组出现不同表达式值，NULL 与非 NULL 并存也属于冲突 | 补全贡献对象身份，或修正行表达式和关系口径 |
| `RELATION_GRAIN_MULTIPLE_GROUPS` | `exclusive` 身份跨多个结果分组 | 明确唯一归属，或按业务含义选择 `per_group` |
| `RELATION_SOURCE_INCOMPLETE` | 镜像同步或删除对齐不足 | 完成受控同步后重新读取 |
| `RELATION_RESULT_INCOMPLETE` | 结果超过分组上限 | 缩小日期或维度筛选范围 |

身份和唯一侧基数检查使用本次筛选、时间和对象范围。某个主键只要有一条记录进入范围，平台仍会检查原授权来源中该主键的全部记录，防止过滤掉重复项后把业务主键误当唯一身份。关联展开造成的重复不会被当成原来源重复计数。

## 3. 从普通公式升级为关系明细口径

普通公式仍要求聚合、时间字段和过滤属于同一对象。跨对象明细口径应保存 `execDef.relationPlan`。跨独立指标的算术组合可使用固定版本 `METRIC` 引用。

以下对象、属性和关系编码均为结构示例，使用前须替换为当前本体能力目录及关系目录中的真实编码。示例假定订单具有唯一主键，订单到明细和退款均为明确的 `1 : N` 关系。

原普通口径的定义片段如下。

```json
{
  "formula": "SUM(SalesOrder.total_amount)",
  "execDef": {
    "timeField": "SalesOrder.ordered_at",
    "defaultFilter": "SalesOrder.status <> 'cancelled'",
    "defaultRange": null,
    "relationPlan": null
  }
}
```

新口径改为订单明细金额减退款额。下面给出完整关系计划及其外层定义形状。定义保存仍使用页面或原变更单流程，该结构不作为查询请求体。执行合同由平台生成。

```json
{
  "id": "order_net_amount",
  "name": "订单明细净额",
  "api": "OrderNetAmount",
  "group": "经营",
  "unit": "元",
  "owner": "业务负责人",
  "version": "v2",
  "status": "已发布",
  "formula": "COALESCE(lineAmount, 0) - COALESCE(refundAmount, 0)",
  "dims": [],
  "variants": [],
  "execDef": {
    "timeField": "base.ordered_at",
    "defaultFilter": "base.status <> 'cancelled'",
    "defaultRange": null,
    "relationPlan": {
      "schema": 1,
      "root": {
        "alias": "base",
        "objectType": "SalesOrder"
      },
      "joins": [
        {
          "alias": "line",
          "parent": "base",
          "relation": "OrderHasLines",
          "direction": "forward",
          "kind": "left"
        },
        {
          "alias": "refund",
          "parent": "base",
          "relation": "OrderHasRefunds",
          "direction": "forward",
          "kind": "left"
        }
      ],
      "measures": [
        {
          "id": "lineAmount",
          "aggregation": "sum",
          "expression": "line.quantity * line.unit_price",
          "grain": ["line"],
          "allocation": "exclusive"
        },
        {
          "id": "refundAmount",
          "aggregation": "sum",
          "expression": "refund.amount",
          "grain": ["refund"],
          "allocation": "exclusive"
        }
      ],
      "dimensions": [
        {
          "id": "city",
          "label": "城市",
          "field": "base.city"
        },
        {
          "id": "status",
          "label": "订单状态",
          "field": "base.status"
        }
      ]
    }
  }
}
```

时间字段取 `base.ordered_at` 时，退款度量按其所属订单的下单时间进入范围。若业务要求按退款发生时间统计，应另行定义对应时间口径，并通过固定版本指标组合。页面选择时间字段时需要明确该业务含义。

`count` 的 `expression` 可为 `null`，表示按 `grain` 身份计数。其他聚合需要表达式。`count_distinct` 对身份去重后的表达式值再去重，例如每组不同客户编号数量。

行表达式支持受控属性引用、数值运算、显式 `CASE WHEN`、`COALESCE`、`ABS` 和 `ROUND`，保留类型检查及除零保护。度量字段的实际类型必须符合聚合与最终数值公式。表达式接口不接收任意 SQL 查询或子查询。

## 4. HTTP 查询

使用 `POST /api/qa/v1/metrics/{id}/query`。机器调用使用 Bearer API Key，要求 `meta:read` 和 `objects:read` scope，并显式携带 `X-Ontology-Id`。角色还需指标查看权限、对象读取权限，以及所用属性的当前治理授权。配置了用途策略时同时携带真实授权的 `X-Data-Purpose`。

请求头示意如下，密钥占位符应在调用端安全注入。

```http
POST /api/qa/v1/metrics/order_net_amount/query
Authorization: Bearer <API_KEY>
X-Ontology-Id: <ONTOLOGY_ID>
Content-Type: application/json
```

当前快照按城市查询如下。

```json
{
  "metricVersion": "v2",
  "snapshot": true,
  "period": "none",
  "groupBy": ["city"],
  "filters": {
    "status": ["completed"]
  },
  "page": 1,
  "size": 20
}
```

最近 30 个自然日按天和城市查询如下。

```json
{
  "metricVersion": "v2",
  "snapshot": false,
  "days": 30,
  "period": "day",
  "at": "2026-11-07T12:00:00+08:00",
  "groupBy": ["city"],
  "page": 1,
  "size": 20
}
```

| 参数 | 规则 |
|---|---|
| `metricVersion` | 可选，固定指标口径版本，如 `v2`，省略时使用所选上下文中的口径 |
| `releaseVersion` | 可选，指定真实本体发布版本，须与页面历史上下文及指定口径一致 |
| `snapshot` | 默认 `true`，查询当前快照时不传 `days` 和 `at`，`period` 使用 `none` |
| `days` | 日期范围模式下为 1 至 93 的 JSON 整数，默认 30，包含截止日期当天 |
| `period` | `none`、`day`、`week` 或 `month`，HTTP 默认 `none` |
| `at` | 可选的带时区 ISO 时间，日期时间字段会按此截止值限制现有记录 |
| `groupBy` | 维度编码数组，`[]` 表示整体汇总，关系口径省略时使用其全部已定义维度 |
| `filters` | 维度编码到标量数组的映射，最多 6 项，每项 1 至 100 个值 |
| `page` | 从 1 开始的 JSON 整数，默认 1 |
| `size` | 每页 1 至 200 条，默认 10 |

同一维度的多个筛选值取并集，不同维度的筛选同时成立。数值使用 JSON number，布尔使用 `true` 或 `false`，空值使用 `null`，日期使用对应 ISO 文本。默认过滤继续与请求筛选共同生效。

自然日和周月桶按平台显示时区计算。`at` 作用于当前数据的业务时间字段。日期类型按自然日范围计算。

响应 `rows` 中包含 `date`、`value` 和可选的 `dimensions`，指标值可能为数值文本或 NULL。顶层 `dimensions` 返回该精确口径可用的维度定义，包含 `id`、`label`、`field` 和类型信息。`definitionVersion`、`dataMode`、`dataCutoff`、`dataSources` 和执行合同摘要用于识别本次计算口径与数据来源。

`total` 为本次完整结果的分组数，`page`、`size` 只切分计算后的结果。超过结果分组上限时返回错误，不通过分页绕过上限。每页请求按当次当前数据重新计算。

## 5. 固定版本组合和窗口

在“公式或引用指标”模式选择已发布指标，使用页面的固定版本引用与窗口插入器。公式示例如下，引用编号与版本仍须来自当前本体的真实版本记录。

```text
METRIC('order_net_amount', 'v2')
METRIC('order_net_amount', 'v2') - PREV(METRIC('order_net_amount', 'v2'), 1)
MOVING_SUM(METRIC('order_net_amount', 'v2'), 7)
```

`PREV` 按查询粒度取前若干期，`MOVING_SUM` 按该粒度计算包含本期的滚动窗口。按日查询时参数 7 对应 7 个日桶，按周查询时对应 7 个周桶。窗口需要日期范围模式和日、周或月粒度，全部被引用口径均需明确时间字段。

组合层的时间字段与默认过滤由被引用口径定义。组合层不能覆盖这些条件，也不能再附加关系计划。组合指标可分组和筛选的维度取各引用口径完全一致的共同维度。

## 6. 历史口径和执行合同

固定版本引用绑定保存的真实定义与依赖合同。被引用指标后来升级后，旧版仍按其已保存版本解析。查询历史口径使用当前调用者获准读取的当前数据，响应的 `dataMode` 为 `current`。

口径历史不提供业务库历史状态恢复。`metricVersion` 和 `releaseVersion` 选择定义，`at` 限制现有记录的业务时间。源数据已修改、删除或尚未同步的状态不会由这些参数重建。

执行合同保存规范化定义、指标与对象身份、被使用属性的实际映射及类型、来源绑定、关系键和基数、固定版本依赖及摘要。执行前重新检查当前映射和授权。对象或指标重新创建、使用字段映射或类型变化、来源绑定变化、关系定义变化等导致合同不一致时，返回 `METRIC_EXECUTION_MAPPING_CHANGED` 等错误。

映射变化后应核对业务含义，在现有指标定义流程保存新的口径版本。平台生成新的执行合同后再查询，并刷新能力目录及当前发布信息。

缺少真实旧版定义或完整旧执行合同会返回 `METRIC_VERSION_UNAVAILABLE`。同版存在冲突定义或合同会返回 `METRIC_VERSION_AMBIGUOUS`。旧说明行、示例版本号和当前映射均不能用来补造历史合同。当前指标已删除或未发布时，旧合同也不能恢复其读取权限。

## 7. 既有本体适配和存储

本轮复用指标现有 JSON 存储。`execDef.relationPlan` 对应 `def_rows` 中标签为“关系聚合”的结构化值，真实版本定义及执行合同保存于现有版本账本和发布快照。本轮能力无需新增平台表、业务列或执行新增 DDL。

已有普通公式继续使用原单对象聚合路径。需要跨对象明细时，在原指标上保存关系计划和新口径版本。新增关联必须来自本体已发布关系，不能按同名字段自动连接。

受控本地表与完整镜像使用既有 SQL 守卫，每个逻辑来源均注入当前行级范围。已配置的本地 `Bound` 来源使用其真实 API 字段映射、固定过滤和 `Bound.stmt(user)` 行权限，然后在同一受控语句中计算。配置式 API 映射可能与属性的静态源列说明不同，应使用平台已解析的真实读取映射。

对象、关联键、贡献主键、时间字段、筛选字段、分组字段及聚合字段均保留当前治理检查。选择历史口径不会授予过去的权限，也不会解锁隐藏、敏感或需要掩码处理的字段。

## 8. 当前边界

| 项目 | 范围 |
|---|---|
| 关系图 | 根对象与关联合计最多 8 个对象角色，路径最多 4 跳 |
| 关系定义 | 明确等值键及 `1 : 1`、`1 : N`、`N : 1` 基数，唯一侧按实际请求范围验证 |
| 多对多 | 通过明确中间对象逐跳建模，直接 `via` 多对多及自关系不在当前支持范围 |
| 度量 | 1 至 16 项，每项贡献粒度包含 1 至 4 个不重复对象别名 |
| 维度 | 最多 6 项，分组与筛选使用合同声明的维度编码 |
| 编码 | 对象别名、度量和维度编码以字母开头，使用字母、数字和下划线，后端上限 64 字符 |
| 结果 | 完整结果最多 10000 个分组，不截断明细后继续聚合 |
| 日期和窗口 | 外部日期范围最多 93 天，窗口参数 1 至 93 期，依赖补算历史最多 731 天 |
| 指标依赖 | 最多 8 层、32 次求值，单个组合公式最多 16 个固定版本引用 |
| 执行预算 | 指标求值使用 30 秒预算，超时后缩小计算范围 |
| 镜像完整性 | 需要完整同步并对齐删除，组合来源也校验其内部镜像状态 |
| ES | Elasticsearch 原生来源参与关系 JOIN 当前不可用 |
| 配置式来源 | 本地 `Bound` 组合要求所有来源均为 `source=None` 的本地来源，与远程或其他来源混合当前不可用 |

## 实现入口

- 定义与查询页面见 [RelationMetricEditor.vue](../frontend/src/pages/ontology/parts/RelationMetricEditor.vue) 和 [MetricsQueryDrawer.vue](../frontend/src/pages/ontology/parts/MetricsQueryDrawer.vue)。
- 关系粒度执行与错误原因见 [metric_relation.py](../backend/app/modules/static/metric_relation.py)。
- HTTP 参数和结果分页见 [metric_query.py](../backend/app/modules/qa/metric_query.py)。
- 历史定义解析、来源兼容校验与执行合同见 [metric_execution_contract.py](../backend/app/modules/static/metric_execution_contract.py)。
- 固定版本组合和时间窗口见 [metric_program.py](../backend/app/modules/static/metric_program.py)。
