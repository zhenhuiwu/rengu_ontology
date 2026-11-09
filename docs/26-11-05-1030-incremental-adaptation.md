# 1030 本体增量适配记录

- 本体：`6 / a1030 / 1030`
- 平台代码迁移：`data_0056_mirror_composition`
- 改动前正式发布：`v2026.11.43`
- 改动后正式发布：`v2026.11.47`（`v2026.11.45` 为上一轮基线，`v2026.11.46` 为函数修正的工作版本）
- 适配原则：保留对象身份、业务主键、连接、镜像、CDC 游标、动作历史和发布证据；不重建本体，不直接改源表。

## 本次范围

| 模块 | 处理 | 结果 |
| --- | --- | --- |
| 问数评测 | 7 个已发布指标题转为 v2 `expectedPlan` | 6 题通过，0 失败，6 题不可判定 |
| 问数评测 | 5 个草稿指标题保留旧期望 | 标记不可判定，待指标引擎支持 |
| 规则 R-005 | 去重从 `action_id / 10分钟` 改为 `规则+stage_no / 1小时` | 已发布 v4 |
| 规则 R-005 | 自动暂存确认人从 `王敏` 改为 `admin` | 已发布 v4 |
| 历史外部读取绑定 | 移除 6 条与当前对象来源不一致的旧 DM 授权 | 仅保留 `public.sim_*` 受控绑定 |
| 待确认动作 | 撤回 13 条 2026-11-02 演示遗留动作 | 保留动作记录和撤回原因 |
| 函数运行 | 调用 `FN-1030-001` 受控试跑 | 产生 `fn_invocation` 证据 |
| 函数修正 | `FN-1030-004 mag_confirm` 深度阈值从 45~62m 修正为 450~620m | 发布 v1.0.1，550m 样例返回 `confirmed=1` |
| 函数接线 | 新增 `FLOW-1030-001`，串联 4 个函数、分支和 `dispatch_destroyer` | 实际运行成功，动作回执 `ACT-20261105-0005` |
| 演示执行限制 | 移除推演后端的阶段门槛，保留想定生命周期保护 | 可在任意阶段演示动作，阶段只前进不回退 |
| 导出前复核 | 清理 6 个已删除外部绑定对应的残留镜像状态 | 本地受控表恢复可执行，动作派发恢复 |
| 生命周期 / 持久流程 | 生命周期仍未启用；持久流程已用于函数接线演示 | `FLOW-1030-001` 手动启动，未绑定事件触发器 |

## 改动明细

### 1. 问数评测题 v2

已转换的 7 题：

- `EQ6-001` 目标发现距离 / `first_detect_km`
- `EQ6-003` 虚警率 / `false_alarm_rate`
- `EQ6-004` 平均定位精度 / `mean_cep_km`
- `EQ6-005` 链路可用率 / `link_avail_rate`
- `EQ6-006` 交叉定位次数 / `cross_fix_count`
- `EQ6-008` 能量余量 / `energy_margin_pct`
- `EQ6-011` 指挥流转时长 / `command_flow_min`

未转换的 5 题（指标当前为草稿、不在能力目录）：

- `EQ6-002` `first_detect_time_min`
- `EQ6-007` `multistatic_gain_km`
- `EQ6-009` `coverage_pct`
- `EQ6-010` `stage_flow_min`
- `EQ6-012` `mag_confirm_boost`

这 5 题按指南记录为“不可判定”，没有伪造通过，也没有把自然语言公式当作已执行口径。

当前真实评测（`ER-0006`，`v2026.11.43`）：

- 通过 6
- 失败 0
- 不可判定 6（5 个草稿指标 + `EQ6-008` 走 SQL 路径无法证明指标身份）

### 2. R-005 去重与确认人

原配置：

- `dedupe = action_id`
- `cooldown = 10 分钟`
- `autoStage.confirmer = 王敏`

新配置：

- `dedupe = 规则+stage_no`
- `cooldown = 1 小时`
- `autoStage.confirmer = admin`

说明：`SimActionExecuted` 事件载荷包含 `stage_no`；同一规则同一阶段一小时内不再重复暂存。该去重是规则命中级去重，不改变既有命中/动作历史。

### 3. 历史外部读取绑定

移除以下 6 条旧 DM 外部读取绑定（对象当前来源均为 `DS-002 + public.sim_*`，且没有 CDC 订阅）：

- `ActActionLog`
- `EvtDetection`
- `MsgMessage`
- `PltPlatform`
- `ScnScenario`
- `TrkTrack`

保留的原读取授权（5 个 DM 对象，CDC 仍为 streaming）：

- `DepDeployPoint`
- `EqpEquipment`
- `EvalAssessment`
- `ObjRelation`
- `RelType`

6 个 `public.sim_*` 对象的受控绑定、镜像历史和对象身份保持不变。

导出前复核又发现：上述 6 条外部读取绑定删除后，`external_mirror_state` / `external_mirror_row` 仍保留这 6 个对象的旧镜像记录。平台装载绑定时会把这 6 个对象判定为“外部镜像对象”，从而排除同名本地受控表，动作执行报 `ACTION_EDITS_UNAVAILABLE`（对象没有唯一的受控业务表映射）。

处置：删除 6 个对象（`ActActionLog`、`EvtDetection`、`MsgMessage`、`PltPlatform`、`ScnScenario`、`TrkTrack`）的残留镜像状态与镜像行，保留 5 个仍有外部读取绑定的达梦对象镜像（`DepDeployPoint`、`EqpEquipment`、`EvalAssessment`、`ObjRelation`、`RelType`）及游标/历史。清理后重新装载受控表为 11 个（5 个达梦镜像 + 6 个本地 `public.sim_*` 表），动作派发恢复；这是一次运行时数据清理，不是对象定义变更。

### 4. 待确认动作

撤回 13 条 2026-11-02 的演示遗留待确认动作：

- 11 条 `track_uav_release`（规则 R-005）
- 2 条 `dispatch_destroyer`（admin）

其中 1 条通过动作中心 API 撤回，12 条因源动作对象已不在当前镜像、动作中心不可见，按运行时数据处理撤回；动作记录、执行历史和撤回原因保留。

### 5. 函数运行证据

调用 `FN-1030-001`（cross_locate）受控试跑：

- 输入：`range_m=39300, bearing_mdeg=135200, passive_cep_dm=700, sensor_lon_udeg=118950000, sensor_lat_udeg=15080000`
- 输出：`lon_udeg=118950036, lat_udeg=15079997, cep_dm=301, confidence_pct=62`
- `invocationId`：`FI-4ceb505235ec4596a088cdff7e1d389d`
- 状态：`succeeded`
- 来源：`test`（受控试跑，不冒充生产调用）

### 6. 函数修正与流程接线

`FN-1030-004 mag_confirm` 原代码把深度窗口写成 `4500~6200`（45~62m），与函数说明和 550m 样例不一致。已改为 `45000~62000`（450~620m），并补中文判性原因；发布为 `v1.0.1`（变更单 `CR-0309`）。550m / 1800m / 72% 的样例现在返回：

```json
{"confirmed": 1, "confidence_pct": 90, "reason": "磁异常与声学航迹一致"}
```

新增持久流程 `FLOW-1030-001`「1030 探测融合与应招判定」，版本 1，手动启动，步骤为：

1. `FN-1030-001 v1.0.3` 交叉定位融合；
2. `FN-1030-002 v1.0.0` 磁探无人机释放判定；
3. `FN-1030-003 v1.0.0` 应招到位时间估算；
4. `FN-1030-004 v1.0.1` 磁探复核判性；
5. 分支：释放判定 `ok=1` 才进入动作步骤；
6. `dispatch_destroyer v4` 驱逐舰前出处置，动作策略 `auto`。

实际运行 `FLOW-fc3f7ddd4611443ca84c`：前 4 个函数步骤和分支全部成功，动作步骤收到回执 `ACT-20261105-0005`（推演系统接收 `DDG-101`），流程最终 `succeeded`。逐步骤结果和 `fn_invocation` 证据可在流程运行详情中查看。

注意：当前函数详情的 `usedBy` 只扫描动作参数/编辑规则/规则表达式，不扫描 `automation.definition`；流程对函数的实际调用已体现在 `fn_invocation` 和 `calls7d`，`usedBy` 为空不代表函数未被流程使用。

演示入口：平台“规则与自动化 → 流程编排”打开 `FLOW-1030-001`，按表单填写后启动。也可调用：

```http
POST /api/ontology/v1/automations/FLOW-1030-001:start
X-Ontology-Id: 6
Idempotency-Key: demo-flow-日期-序号
Content-Type: application/json

{"version":1,"inputs":{
  "bearing_mdeg":135200,"sensor_lon_udeg":118950000,"sensor_lat_udeg":15080000,
  "range_m":39300,"passive_cep_dm":700,"carrier_range_m":24500,"uav_energy_pct":92,
  "distance_m":18000,"depth_m_x100":55000,"acoustic_confidence_pct":72,
  "ddg_id":"DDG-101","target_pos":"118.6,14.75"
}}
```

`dispatch_destroyer` 仍要求推演系统里有最新融合航迹且目标驱逐舰可用；阶段不再拦截。演练结束后不能执行动作，需要重新启动推演用例重置想定。

该流程当前是**手动启动**，没有绑定 `SubmarineDetected` 等事件触发器；原因是流程需要 12 个检测/参数输入，事件载荷不能稳定提供全部字段。需要自动触发时，应先把输入裁剪为事件实际提供的字段，再绑定规则。

### 7. 演示阶段限制

推演后端 `app/sim/actions.py` 的 `_check_stage` 不再按最小/最大阶段拦截动作，只保留：

- 想定未初始化不能执行；
- 演练状态为 `DONE`/`FAILED` 不能执行。

`STAGE_BOUNDS` 仍作为动作元数据保留，但不再阻止提前或延后演示。`app/sim/engine.py` 的 `set_stage` 增加“阶段只前进”保护，避免乱序执行早期动作把已经推进的阶段回退。

最终实测：在阶段 3 执行 `FLOW-1030-001` 的 `dispatch_destroyer` 步骤成功，证明阶段门槛已移除；`ScnScenario` 仍为 `RUNNING`，未绕过生命周期保护。

## 保持不变

- 11 个对象、9 条关系、对象 ID/API/主键/标题属性
- 24 个动作及固定版本（R-005 仅升到 v4）
- 8 个事件（含 `ActionExecuted`、`ActionOutcomeUnknown`）
- 16 个指标、16 个维度、58 条知识、7 个质量检查
- 5 个达梦对象 CDC streaming 及游标
- 6 个 `public.sim_*` 受控绑定及镜像历史
- 既有动作运行、告警、事件和发布历史

## 未完成与恢复方式

1. 5 个草稿指标需要指标引擎支持跨快照/几何/派生公式后再转 v2；在此之前保持不可判定。
2. `EQ6-008` 需要平台层“滑翔机/平台编号”过滤维度或 SQL 指标身份证明，当前走 SQL 路径无法严格评分。
3. `ScnScenario` 生命周期仍未启用；`FLOW-1030-001` 是手动启动的持久流程，未绑定事件触发器。
4. 评测 worker 必须加载 `RENGU_DS_SECRET_KEY`；本次使用 `dotenv` 加载 `.env` 后运行。打包启动脚本应统一加载 `.env`。
5. `FN-1030-001 cross_locate` 仍是演示近似算法：`bearing_mdeg` 入参未参与计算，使用固定经纬度比例；不能当作真实大地测量/方位交叉算法。
6. 本记录不包含密码、密钥、内部事件令牌或敏感业务载荷。

## 证据

- 正式发布：`v2026.11.47`（函数修正工作版本 `v2026.11.46`）
- 评测运行：`ER-0006`（本体 6，v2026.11.43 基线；v2 转换后结果）
- 函数调用：`FI-4ceb505235ec4596a088cdff7e1d389d`（最初试跑）；`FN-1030-004` 修正后 `FI-3be571340ce6439088748926df00ccb0`
- R-005：v4，`dedupe=规则+stage_no`，`cooldown=1 小时`，`confirmer=admin`
- 剩余待确认动作：0
- 流程运行：`FLOW-fc3f7ddd4611443ca84c` 成功；函数步骤 4 个全部成功，动作回执 `ACT-20261105-0005`
- 导出复核：残留镜像状态清理后，动作 `ACT-20261105-0002` 已由 worker 实际派发到推演系统并收到 HTTP 200 回执；推演系统按业务状态拒绝“驱逐舰已在前出机动中”，属于真实业务结果，不是连接或定义错误。
- 最终平台数据转储：`database/postgres/rengu_ontology.dump`（已移除队列 schema，启动时自动安装；其余工作空间后台任务默认暂停，仅 1030 运行）
- 最终达梦数据转储：`database/dm/smrw.dmp`（模式 `SMRW`，含 11 个 CDC 触发器）
