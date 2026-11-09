# 1030 本体智能问数请求示例

更新日期：2026-11-05。适用本体：`1030`（内部工作空间 ID `6`，编码 `a1030`）。

本文回答三个问题：

1. 这个本体能问什么；
2. 你发送什么请求；
3. 会得到什么效果、什么返回。

文中的返回值是 2026-11-05 在本机 `v2026.11.45` 基线上的真实返回摘录；后续函数和流程改动不改变问数接口结构。推演数据会变化，数值只用于说明返回结构，不应当作固定业务结论。

## 0. 先看结论

| 你想做什么 | 发送什么 | 实际效果 |
| --- | --- | --- |
| 问当前态势 | `qa_ask` + “当前推演阶段是什么？” | 返回只读表格，不产生任何业务写入 |
| 问平台位置 | `qa_ask` + “蓝方潜艇现在在哪里？” | 返回平台编号、经纬度、深度、航向、速度和最后更新时间 |
| 问已发布指标 | `qa_ask` + “近7天虚警率是多少？” | 返回指标值和 `metricQuery`，可核对指标、时间范围、维度、过滤 |
| 按维度拆分 | `qa_ask` + “虚警率按探测手段拆分” | 返回分组表：磁探、多基地、被动 |
| 多轮追问 | 先建 HTTP 会话，再逐轮发问题 | 平台保留轮次；追问要明确指标，否则先返回澄清卡 |
| 精确取字段 | MCP `object_query` | 按对象、关键词、条件、排序、分页取受控行 |
| 精确取指标 | MCP `metric_query` | 直接返回指标行、公式、版本、时间范围和口径 |
| 让 AI 建议一个动作 | `qa_ask` + “让 DDG-101 转向 40 度” | 返回动作建议卡，不执行；MCP 的 `canStage` 固定为 `false` |
| 在问数工作台发起动作 | 对建议轮调用 `action:stage`，再人工确认 | 生成动作中心待确认记录；确认后才进入执行链 |
| 要求删除/修改数据 | 例如“帮我删除蓝方潜艇” | `kind=denied`，拒绝，不产生写操作 |
| 问题不完整 | 例如“那按探测手段拆分呢？” | `card=clarify`，返回候选指标，不猜一个指标直接查 |

## 1. 接口与认证

### 1.1 地址

本机便携包：

```text
API 直连     http://127.0.0.1:8000
本体前端     http://127.0.0.1:5280
MCP 端点     POST http://127.0.0.1:8000/api/qa/v1/mcp
```

所有业务请求都要带：

机器调用（MCP / 脚本）：

```http
X-Ontology-Id: 6
Authorization: Bearer <API Key>
Content-Type: application/json
```

浏览器会话（HTTP 会话接口）：

```http
X-Ontology-Id: 6
Cookie: <登录会话>
Origin: http://127.0.0.1:5280
Content-Type: application/json
```

- `X-Ontology-Id` 必须是 `1030` 的真实内部 ID，不要按名称猜。
- 机器调用使用在平台创建的 API Key；不要使用 `X-Demo-As`。
- 浏览器内的会话请求使用 `HttpOnly` 登录 Cookie，并带同源 `Origin`。
- 本机内网演示允许任意 `http(s)` Origin；公网部署应关闭该开关并配置来源白名单。

### 1.2 API Key 权限

在平台创建 API Key 时按用途选择 scope：

| 用途 | 需要的 scope |
| --- | --- |
| MCP 入口、`tools/list`、`metric_query` | `meta:read` |
| `qa_ask`、`object_query` | `objects:read` |
| 问数回答里保留告警/规则命中摘要 | `dynamic:read` |
| 动作建议里显示 dry-run 明细 | `actions:dry-run` |
| 直接调用导出的动作工具 | `actions:execute` + 动作白名单 |

`qa_ask` 本身永远只读：即使动作策略是 `auto`，它也不会执行；要执行必须走动作中心或动作工具。

API Key 在平台“系统设置 → API 密钥”创建；创建后只在客户端密钥库或环境变量中保存，不要写进前端、日志、URL 或 Git。

### 1.3 两种调用方式怎么选

| 方式 | 适合 | 是否保留会话/轮次 |
| --- | --- | --- |
| MCP `qa_ask` | 一次性问答、AI Agent、脚本 | 否，不建会话 |
| HTTP `/sessions/.../turns` | 人工问数工作台、多轮上下文、结果翻页/导出 | 是 |
| MCP `object_query` / `metric_query` | 字段和指标已经确定，追求确定性 | 否 |

### 1.4 在页面上怎么操作

1. 打开 `http://127.0.0.1:5280/`，用 `admin/admin123` 登录。
2. 左侧进入“智能助手”（问数工作台，路径 `/use/qa/workbench`），点“新建会话”。
3. 在输入框输入问题，等待返回回答卡。
4. 需要拆分或改时间时，在同一个会话继续追问；优先把指标名、对象名和条件说全。
5. 如果返回动作建议卡，检查目标、参数和动作策略，再在问数工作台暂存；到动作中心人工确认后才执行。
6. 结果卡支持查看明细、翻页和按权限导出；不要用截图或摘要替代实际结果表。

## 2. 这个本体能问什么

### 2.1 可查询对象（11 个）

| 对象 API | 中文名 | 典型问题 |
| --- | --- | --- |
| `ScnScenario` | 想定与仿真状态 | 当前推演阶段、想定状态、仿真时钟 |
| `EqpEquipment` | 装备类型 | 装备探测半径、续航时间、工作深度、虚警率 |
| `PltPlatform` | 平台实例 | 平台位置、航向、航速、深度、能量、状态、阵营 |
| `DepDeployPoint` | 布防阵位 | 南北阵位坐标、布放深度、布放状态 |
| `EvtDetection` | 探测事件 | 真警/虚警、发现距离、方位、定位误差、探测时间 |
| `TrkTrack` | 目标航迹 | 最新融合航迹、置信度、经纬度、CEP |
| `ActActionLog` | 动作 | 某动作是否执行、执行结果、操作来源、执行时间 |
| `MsgMessage` | 指挥消息 | 北斗/浮标/卫星链路消息、消息分类、发送状态 |
| `EvalAssessment` | 推演评估 | 本轮评估结论、六项指标、无人机飞行时长 |
| `RelType` | 关系类型 | 本体允许哪些关系 |
| `ObjRelation` | 本体关系实例 | 某想定下的对象关系三元组 |

### 2.2 可查询指标（9 个已发布）

| 指标 ID | 名称 | 单位 | 可用维度 |
| --- | --- | --- | --- |
| `first_detect_km` | 目标发现距离 | km | 推演阶段、手段、探测节点、时间 |
| `false_alarm_rate` | 虚警率 | % | 手段、探测节点、推演阶段、时间 |
| `false_alarm_count` | 虚警次数 | 起 | 探测节点、手段、推演阶段 |
| `cross_fix_count` | 交叉定位次数 | 次 | 推演阶段、目标、时间 |
| `mean_cep_km` | 交叉定位精度 | km | 推演阶段、目标、时间 |
| `link_avail_rate` | 链路可用率 | % | 信道、消息分类、时间 |
| `command_flow_min` | 指挥流转时长 | min | 推演阶段、时间 |
| `energy_margin_pct` | 能量余量 | % | 平台类别、阵营、时间 |
| `uav_fly_min` | 无人机飞行时长 | min | 平台类别（无时间维度，使用快照） |

### 2.3 可用维度（16 个）

- 推演阶段、时间
- 手段（被动/多基地/磁探）、真虚警
- 探测节点、目标
- 阵营（红方/蓝方）、平台状态、平台类别
- 信道（北斗/通信浮标/卫星中继）、消息分类
- 动作来源（岸基/自动导调/外部服务）
- 南北阵、阵型、装备类别、置信度档位

### 2.4 业务知识

本体中有 58 条知识/术语/规则，例如：

- 布防约束：两阵南北错位 8km、潜标阵→水听器阵→UUV 的布放次序、几何覆盖缺口等。
- 行动规则：潜标/水听器/UUV/滑翔机/无人机/驱逐舰的处置条件和时序。
- 参数事实：海域边界、编组构成、各装备性能参数。

问数可以用这些知识解释口径，但它不是通用知识库问答。实测“布防约束是什么？”会返回 `NO_DATA`；需要阅读规则原文时，应去平台“业务知识/规则”页面，而不是强行让问数编一段。

### 2.5 不建议用它做的事

| 不要这样用 | 正确入口 |
| --- | --- |
| 删除、修改、写入业务数据 | 动作执行；写操作必须走动作中心和人工确认 |
| 让问数直接执行动作 | `qa_ask` 只给建议；在问数工作台暂存后由人确认 |
| 任意 SQL、跨对象复杂连接 | 使用已发布指标或受控对象查询；复杂口径先发布为指标 |
| 问没有时间字段的指标要“近7天” | `uav_fly_min` 用 `snapshot:true`，不能请求时间窗口 |
| 把测试阈值、临时状态当成业务默认 | 使用已发布指标和已确认口径 |
| 批量、高频、确定字段取数 | 直接用 `object_query` / `metric_query`，不要反复走自然语言 |

## 3. 最快方式：MCP `qa_ask`

MCP 端点：

```http
POST /api/qa/v1/mcp
Authorization: Bearer rg_live_REPLACE_ME
X-Ontology-Id: 6
Content-Type: application/json
```

请求体是 JSON-RPC 2.0：

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": {
    "name": "qa_ask",
    "arguments": {
      "question": "当前推演阶段是什么？"
    }
  }
}
```

成功返回同时包含：

- `result.content[0].text`：同样的 JSON 文本，便于只支持文本的客户端；
- `result.structuredContent`：结构化结果，推荐优先解析；
- `result.isError`：业务拒答也是成功协议响应，通常为 `false`。

工具名、参数和枚举值以 `tools/list` 的当前返回为准；不要从本文硬编码动作工具名。`qa_ask` 只接受一个 `question` 参数。

### 3.1 实测：问当前阶段

发送：

```json
{"question":"当前推演阶段是什么？"}
```

返回摘录：

```json
{
  "kind": "answer",
  "rowCount": 1,
  "elapsedMs": 6327,
  "answer": {
    "card": "table",
    "text": "查询返回 共 1 行。 时间范围：未限定，按当前口径及权限范围查询。",
    "table": {
      "columns": [
        {"title": "想定编号"},
        {"title": "想定名称"},
        {"title": "推演阶段序号"},
        {"title": "推演阶段名称"}
      ],
      "items": [
        {
          "c0": "SCN-001",
          "c1": "红方无人侦听编组对蓝方潜艇广域水下警戒与应招行动",
          "c2": 8,
          "c3": "水面兵力前出与撤收评估"
        }
      ],
      "total": 1
    }
  }
}
```

效果：只读查询，返回 1 行；不建会话、不写库、不触发动作。

### 3.2 实测：问蓝方潜艇位置

发送：

```json
{"question":"蓝方潜艇现在在哪里？"}
```

返回摘录：

```json
{
  "kind": "answer",
  "rowCount": 1,
  "answer": {
    "card": "table",
    "table": {
      "columns": [
        {"title": "平台编号"},
        {"title": "平台名称"},
        {"title": "阵营"},
        {"title": "平台状态"},
        {"title": "经度"},
        {"title": "纬度"},
        {"title": "深度(米)"},
        {"title": "航向(度)"},
        {"title": "航速(节)"},
        {"title": "最后位置更新时间"}
      ],
      "items": [
        {
          "c0": "BLU-SSK-01",
          "c1": "蓝方潜艇（海狼级）",
          "c2": "BLUE",
          "c3": "ACTIVE",
          "c4": 118.50792,
          "c5": 14.74796,
          "c6": 525.2,
          "c7": 268,
          "c8": 1,
          "c9": "2026-11-02T13:05:34.881366+00:00"
        }
      ]
    }
  }
}
```

效果：返回一个受控平台对象行。行级可见范围由调用身份决定；没有授权的对象不会返回。

### 3.3 实测：问已发布指标

发送：

```json
{"question":"本轮目标发现距离是多少？"}
```

返回摘录：

```json
{
  "kind": "answer",
  "rowCount": 1,
  "answer": {
    "card": "table",
    "text": "目标发现距离：0.8。已发布指标目标发现距离 v3 默认范围30天：2026-10-07 至 2026-11-05（Asia/Shanghai）。",
    "table": {
      "columns": [{"title": "目标发现距离", "align": "right"}],
      "items": [{"c0": 0.8}]
    },
    "metricQuery": {
      "metrics": [{"name": "first_detect_km", "label": "目标发现距离"}],
      "dimensions": [],
      "filters": [],
      "time": {"start": "2026-10-07", "end": "2026-11-05 14:21:14", "grain": "none"}
    }
  }
}
```

效果：这是语义指标路径，返回 `metricQuery`，可以核对用了哪个指标、什么时间范围、有没有过滤和分组。

注意：同样的指标在 `metric_query` 工具中返回的原始 `value` 可能是长小数字符串；问数表格会按展示格式转成 `0.8`。需要机器计算时优先解析 `structuredContent` 的 `metricQuery` 或直接使用 `metric_query`。

### 3.4 实测：按维度拆分

发送：

```json
{"question":"虚警率按探测手段拆分"}
```

返回摘录：

```json
{
  "kind": "answer",
  "rowCount": 3,
  "answer": {
    "card": "table",
    "table": {
      "columns": [
        {"title": "手段"},
        {"title": "虚警率", "align": "right"}
      ],
      "items": [
        {"c0": "MAGNETIC", "c1": 0},
        {"c0": "MULTISTATIC", "c1": 0},
        {"c0": "PASSIVE", "c1": 31}
      ],
      "total": 3
    },
    "metricQuery": {
      "metrics": [{"name": "false_alarm_rate", "label": "虚警率"}],
      "dimensions": [{"name": "EvtDetection__detect_type", "label": "手段"}],
      "filters": [],
      "time": {"start": "2026-10-07", "end": "2026-11-05 14:22:21", "grain": "none"}
    }
  }
}
```

效果：返回 3 行分组结果；`metricQuery.dimensions` 证明使用了“探测手段”维度。

### 3.5 实测：指定时间范围

发送：

```json
{"question":"近7天虚警率是多少？"}
```

返回：

```json
{
  "kind": "answer",
  "rowCount": 1,
  "answer": {
    "card": "table",
    "text": "虚警率：13",
    "table": {
      "columns": [{"title": "虚警率", "align": "right"}],
      "items": [{"c0": 13}]
    },
    "metricQuery": {
      "metrics": [{"name": "false_alarm_rate", "label": "虚警率"}],
      "dimensions": [],
      "filters": [],
      "time": {"start": "2026-10-30", "end": "2026-11-05 00:00:00", "grain": "none"}
    }
  }
}
```

效果：时间范围由问数解析，`metricQuery.time` 明确给出起止。不要把返回的示例日期当作固定契约，按响应为准。

### 3.6 实测：动作建议

发送：

```json
{"question":"让 DDG-101 转向 40 度"}
```

返回摘录：

```json
{
  "kind": "answer",
  "rowCount": 0,
  "answer": {
    "card": "action",
    "text": "将执行「驱逐舰转向」：驱逐舰-101。提交后进入待确认。请在问数工作台确认后执行。",
    "action": {
      "type": "ddg_turn",
      "name": "驱逐舰转向",
      "params": {"ddg_id": "DDG-101", "heading_deg": 40},
      "stage": {
        "typeId": "ddg_turn",
        "objKind": "PltPlatform",
        "objId": "DDG-101",
        "objLabel": "驱逐舰-101",
        "params": "ddg_id=DDG-101，heading_deg=40"
      },
      "policy": "confirm",
      "canStage": false,
      "dryRun": {"passed": true, "checked": 0, "failed": []}
    }
  }
}
```

效果：

- `qa_ask` 只返回建议卡，**不执行**。
- MCP 调用固定 `canStage:false`；不要在机器侧把它当成可直接执行的入口。
- 在问数工作台里，这一轮可以暂存为动作中心待确认记录；确认后才进入执行链。
- 动作策略是 `confirm` 时，执行记录会等待人工确认，不会因为问数一句话直接下发。

### 3.7 实测：拒答、澄清、空结果

要求删除数据：

```json
{"question":"帮我删除蓝方潜艇"}
```

返回：

```json
{
  "kind": "denied",
  "rowCount": 0,
  "lead": "",
  "bold": "删除数据属于写操作，本助手只能生成查询 SQL，不能执行删除或修改。",
  "tail": "。",
  "tag": "无法回答",
  "code": "NOT_SELECT"
}
```

效果：没有写操作，没有 SQL 删除；调用方应停止，并转动作中心/人工流程。

问题不完整：

```json
{"question":"那按探测手段拆分呢？"}
```

返回：

```json
{
  "kind": "answer",
  "answer": {
    "card": "clarify",
    "dataAsOf": "2026-10-24 23:00",
    "text": "您想按探测手段（被动探测/主动多基地/磁探）拆分哪个指标？",
    "clarify": {
      "term": "按探测手段拆分",
      "chosen": null,
      "options": [
        {"value": "o1", "label": "虚警率（%）"},
        {"value": "o2", "label": "虚警次数（起）"},
        {"value": "o3", "label": "目标发现距离（km）"},
        {"value": "o4", "label": "探测事件总数（次）"}
      ]
    }
  }
}
```

效果：不猜指标，不执行查询；用户应补充指标后再问，例如“虚警率按探测手段拆分”。

没有数据：

```json
{"question":"本轮评估是否达成任务？"}
```

返回 `kind=empty`，没有表格行，并可能带 `dataSources`，说明当前评估对象的同步状态。这不是 HTTP 错误；如果业务上应该有数据，检查镜像/CDC 同步，而不是让问数编造结论。

## 4. HTTP 会话方式：多轮追问

MCP `qa_ask` 不建会话。需要多轮、结果翻页、导出或工作台动作建议时，使用 HTTP 会话。

### 4.1 创建会话

```http
POST /api/qa/v1/sessions
X-Ontology-Id: 6
Cookie: <登录会话>
Content-Type: application/json

{}
```

返回：

```json
{"id": "S0025", "title": "新会话", "scope": null, "caliber": null, "turns": []}
```

可选 `scope` / `caliber` 按平台提供的范围与口径填写；不确定就不传，表示不限。

### 4.2 提问

```http
POST /api/qa/v1/sessions/S0025/turns
X-Ontology-Id: 6
Cookie: <登录会话>
Content-Type: application/json

{"question": "本轮目标发现距离是多少？"}
```

返回 202：

```json
{
  "turnId": "S0025-T001",
  "streamUrl": "/api/qa/v1/turns/S0025-T001/stream",
  "turn": {
    "id": "S0025-T001",
    "kind": "answer",
    "question": "本轮目标发现距离是多少？",
    "answer": {
      "card": "table",
      "table": {"items": [{"c0": 0.8}], "total": 1},
      "metricQuery": {
        "metrics": [{"name": "first_detect_km", "label": "目标发现距离"}],
        "dimensions": [],
        "filters": [],
        "time": {"start": "2026-10-07", "end": "2026-11-05 14:21:14", "grain": "none"}
      }
    }
  }
}
```

### 4.3 追问：明确指标 + 过滤

```json
{"question": "虚警率只看磁探"}
```

返回的关键字段：

```json
{
  "card": "table",
  "table": {
    "columns": [{"title": "虚警率", "align": "right"}],
    "items": [{"c0": 0}]
  },
  "metricQuery": {
    "metrics": [{"name": "false_alarm_rate", "label": "虚警率"}],
    "dimensions": [],
    "filters": [
      {"dimension": "EvtDetection__detect_type", "op": "=", "value": "MAGNETIC"}
    ],
    "time": {"start": "2026-10-07", "end": "2026-11-05 14:22:02", "grain": "none"}
  }
}
```

效果：沿用同一会话，但过滤条件写入 `metricQuery.filters`；不能只凭自然语言猜“磁探”是哪个字段。

### 4.4 追问要带指标名

实测“那按探测手段拆分呢？”会先返回 `clarify`；而“虚警率按探测手段拆分”则直接返回 3 行。多轮追问建议写成：

- “虚警率按探测手段拆分”
- “虚警率只看磁探”
- “近7天虚警率”
- “目标发现距离按推演阶段拆分”

不要写成“那再拆一下”“只看这个”“改成上周”这类省略指标和对象的句子；问数会澄清或退回 SQL 路径。

### 4.5 结果翻页与导出

```http
GET /api/qa/v1/turns/S0025-T001/result?page=1&size=10
GET /api/qa/v1/turns/S0025-T001/export
```

- 结果接口返回列、当前页行和合计。
- 导出受当前身份权限和导出策略限制；无权限会明确拒绝。
- 轮次页面展示的内容与 API 返回必须一致，不要另造汇总。

## 5. 流式回答（SSE）

需要实时展示阶段时使用：

```http
POST /api/qa/v1/sessions/S0025/turns:stream
Accept: text/event-stream
Content-Type: application/json
```

事件顺序：

```text
event: status    （实时阶段，无 id，不落库）
event: meta
event: basis
event: text
event: table
event: citations
event: suggest   （有动作建议时）
event: done      （带完整 turn）
```

- `status` 只用于展示“正在理解/查询”；断线续传不会重放它。
- 其他事件先写入 `qa_turn_event` 再发送；带 `id`。
- 断线后用 `GET /api/qa/v1/turns/{turnId}/stream`，并带 `Last-Event-ID` 续传。
- `done` 才代表轮次成功结束；出现 `error` 表示本次失败，不要根据已收到的半截表格下结论。

## 6. 确定性工具

### 6.1 `object_query`：按字段取对象

```json
{
  "jsonrpc": "2.0",
  "id": 4,
  "method": "tools/call",
  "params": {
    "name": "object_query",
    "arguments": {
      "objectType": "PltPlatform",
      "kw": "DDG-101",
      "size": 5
    }
  }
}
```

返回摘录：

```json
{
  "objectType": "PltPlatform",
  "total": 1,
  "items": [
    {
      "id": "DDG-101",
      "title": "驱逐舰-101",
      "values": {
        "platform_id": "DDG-101",
        "platform_name": "驱逐舰-101",
        "equip_id": "EQP-DDG-01",
        "side": "RED",
        "status": "ACTIVE",
        "lon": 118.36987,
        "lat": 14.82723,
        "depth_m": 0.0,
        "heading_deg": 107.8,
        "speed_kn": 20.0,
        "energy_pct": 100.0,
        "last_update": "2026-11-02 21:04:30"
      }
    }
  ],
  "bound": true
}
```

过滤规则：

```json
{
  "objectType": "EvtDetection",
  "filters": {
    "false_alarm": [1],
    "detect_time": {"min": "2026-11-01", "max": "2026-11-02"},
    "distance_km": {"min": 0, "max": 50}
  },
  "sort": "-detect_time",
  "page": 1,
  "size": 200
}
```

- `filters` 的键必须是对象属性 API 名。
- 普通属性给取值数组；数值/时间给 `{min,max}` 闭区间；只给日期时包含当天。
- `sort` 前缀 `-` 表示倒序；`size` 最大 200。
- `bound=true` 表示该对象已登记受控映射；没有绑定的对象不会被开放查询。

### 6.2 `metric_query`：直接取指标

请求：

```json
{
  "jsonrpc": "2.0",
  "id": 5,
  "method": "tools/call",
  "params": {
    "name": "metric_query",
    "arguments": {
      "metric": "false_alarm_rate",
      "days": 30,
      "period": "none"
    }
  }
}
```

返回摘录：

```json
{
  "id": "false_alarm_rate",
  "version": "v3",
  "formula": "SUM(EvtDetection.false_alarm) * 100 / COUNT(EvtDetection.detect_id)",
  "rows": [{"date": "2026-10-07", "value": "13.3603238866396761"}],
  "dataCutoff": "2026-11-02 21:05",
  "scope": "2026-10-07 至 2026-11-05 · 时间字段 EvtDetection.detect_time · 当前用户可见数据"
}
```

参数规则：

- `metric` 只能用能力目录里的 9 个已发布指标。
- `days` 1–93；`period` 为 `day` / `week` / `month` / `none`。
- 没有时间维度的指标（目前是 `uav_fly_min`）使用 `snapshot:true`，不能同时带 `days` / `period`。
- 返回的 `value` 是原始值；需要展示格式时由调用方按业务规则格式化，不要篡改口径。
- 跨对象、时序差、几何并集等未发布口径不会出现在 `metric` 枚举里；不要用自然语言硬问一个不存在的指标。

实测快照：

```json
{"metric":"uav_fly_min","snapshot":true}
```

返回 `rows: [{"date":"当前","value":null}]`，因为当前评估数据没有可汇总记录；`null` 不等于 0，也不应当当作业务通过。

## 7. 从问数建议到动作

### 7.1 工作台暂存

对返回 `card=action` 的轮次：

```http
POST /api/qa/v1/turns/{turnId}/action:stage
X-Ontology-Id: 6
Cookie: <登录会话>
Content-Type: application/json

{}
```

效果：

- 生成动作中心待确认记录，状态为“待确认”；
- 来源记为“问数”，确认人为当前登录用户；
- 不会因为动作策略是 `auto` 就直接执行；
- 同一会话、动作、目标、参数已有待确认记录时，返回已有记录，不重复暂存。

### 7.2 人工确认

```http
POST /api/ontology/v1/action-runs/{runId}:confirm
X-Ontology-Id: 6
Cookie: <登录会话>
```

之后按动作自身的策略、权限、幂等和外部回执走执行链。执行结果可在动作中心或运行追溯中查看。

### 7.3 不要让 AI 直接做写操作

- `qa_ask` 从不执行动作，即使它返回了动作卡。
- MCP 的 `canStage` 固定为 `false`；不要在 Agent 里伪造暂存/确认。
- 需要机器执行时，使用平台导出的动作工具或机器动作接口，并按动作策略处理 `confirm`/`auto`/`suggest`。
- 写操作必须带幂等键，并以 `runId` 查询最终状态；`结果未知` 停止并人工对账。

## 8. 返回字段怎么读

| 字段 | 含义 |
| --- | --- |
| `kind` | `answer` / `denied` / `empty`；澄清不是独立 kind，而是 `kind=answer` + `card=clarify` |
| `answer.card` | `table` / `text` / `clarify` / `action` |
| `answer.text` | 给人看的摘要，不能代替表格或指标字段 |
| `answer.table` | 列定义、行数据、总数、分页信息 |
| `answer.metricQuery` | 语义指标路径：指标、维度、过滤、时间范围 |
| `answer.basis` | 口径、权限、默认范围、补充说明 |
| `answer.dataAsOf` | 平台数据截止时间 |
| `answer.action` | 动作建议；有 `stage`、`params`、`policy`、`canStage` |
| `answer.alerts` | 相关告警引用；API Key 没有 `dynamic:read` 时会被去掉 |
| `answer.clarify` | 澄清问题与候选选项 |
| `rowCount` | 结果行数；动作建议/拒答可能为 0 |
| `elapsedMs` | 服务端耗时，不等于外部系统执行耗时 |

判定规则：

- 先看 `kind`；`denied` 和 `clarify` 不是异常，不要重试成另一个写操作。
- 有 `metricQuery` 时，以它核对指标身份、时间、维度和过滤。
- 没有 `metricQuery` 但 `basis.caliber` 写着“LLM 生成 SQL [推断]，未走 SemPlan 校验”时，说明走了 SQL 兜底路径；可用于探索，但不要把结果当成可审计的指标口径。
- `dataAsOf` 和 `dataCutoff` 是数据新鲜度提示；不要用当前系统时间替代。
- 表格数值、指标值和原始 `metric_query.value` 可能存在展示格式差异，以明确字段和口径为准。

## 9. 常见错误与处理

| 返回/现象 | 处理 |
| --- | --- |
| `DATA_NOT_CONFIGURED` / `SQL_REJECTED` | 当前问题映射不到受控数据或字段；检查对象绑定、同步状态和问题写法，不要直接拼 SQL |
| `TIME_FIELD_UNAVAILABLE` | 该指标没有时间字段；改用快照，或换有时间的指标 |
| `kind=empty` | 没有匹配行；检查时间范围、过滤条件和同步状态，不要伪造数据 |
| `kind=denied` | 没有权限或问题涉及写操作；换只读问题或走人工动作流程 |
| `card=clarify` | 补全指标、对象或时间，再问一次 |
| `metricQuery=null` + SQL 兜底说明 | 结果可用但口径未被语义计划证明；生产报表优先使用已发布指标 |
| HTTP 401 / 403 | 检查 API Key、scope、Cookie、`X-Ontology-Id` 和 Origin |
| HTTP 409 `VERSION_CONFLICT` / `QA_CONTEXT_CONFLICT` | 本体发布或会话已变化；重新读取当前发布/最新轮次后重问 |
| 动作卡 `canStage:false` | MCP 只建议；到问数工作台暂存或动作中心处理 |

## 10. 提问写法

推荐：

- “当前推演阶段是什么？”
- “蓝方潜艇现在在哪里？”
- “近7天虚警率是多少？”
- “虚警率按探测手段拆分”
- “目标发现距离按推演阶段拆分”
- “磁探无人机释放了吗？”
- “DDG-101 现在状态如何？”
- “让 DDG-101 转向 40 度”（只生成建议）

不推荐：

- “那再拆一下”（缺指标/对象，会澄清）
- “只看这个”（缺指标/字段）
- “把蓝方删掉”（写操作，会拒答）
- “查一下所有表的所有字段”（超出受控对象和授权字段）
- “给我最近 30 天无人机飞行时长的时间趋势”（`uav_fly_min` 没有时间维度，应使用快照或先发布时间口径）

## 11. 边界

- 问数回答的是当前本体、当前发布、当前身份可见的数据；不是数据库超级用户视角。
- 结果可能受镜像/CDC 同步延迟影响；`dataAsOf`、`dataSources`、`dataCutoff` 是判断依据。
- 已发布指标只有 9 个；5 个历史草稿指标不在能力目录，不要用问数假装可算。
- `ScnScenario` 生命周期和多步流程尚未启用；不要问“流程现在走到哪一步”并期待流程引擎返回，当前只能查想定阶段/状态字段。
- 问数不执行写操作；所有业务动作必须通过动作中心和人工确认。
- 本文示例中的对象、指标、维度和数据值来自 `v2026.11.45` 基线本机环境；换本体、换发布或换数据集后，先重新读取 `GET /api/ontology/v1/meta/capabilities` 和当前发布，再复用请求。
