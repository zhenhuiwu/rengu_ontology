# RuoYi 仿真管理系统本体建模与集成方案

> **适用范围**：基于仁谷本体平台（`d:\项目\rengu_ontology`）为 RuoYi 仿真管理系统（`D:\内网优化\ruoyi`）构建独立本体工作空间，覆盖**核心推演全链路、模型中心 v2 与行为树、教学班组与兵力分配**三大核心域，并通过 **达梦 DM8 受控绑定/CDC + HTTP 外部动作回写 + 实时事件入站 + ES 过程帧连接器** 形成完整闭环。
>
> **边界声明**：本方案与配套交付物全部属于显式配置与目标系统集成，不向仁谷平台通用引擎硬编码业务分支；所有密钥、数据源密码与签名秘钥仅以环境变量占位符管理，不写入代码或提交仓库。

---

## 1. 总体接入架构

```mermaid
flowchart LR
    subgraph RUOYI["RuoYi 仿真管理系统 (D:\\内网优化\\ruoyi)"]
        DM["达梦 DM8<br/>HYHJ_TY_DT_JC<br/>(simu_* / MC_* / BT_* / TEACH_*)"]
        REDIS["Redis Pub/Sub<br/>(RT_ASSIGN / RT_SIMU_EVENT /<br/>RT_DECUTION_CALC_RESULT / TRACK)"]
        ES["Elasticsearch 8.19<br/>动态索引 sim-{roomId}<br/>(15 类过程帧)"]
        ONTMOD["ruoyi-ontology 模块<br/>/ontology/external/*<br/>+ OntologyRedisEventBridge"]
    end

    subgraph RENGU["仁谷本体平台 (d:\\项目\\rengu_ontology)"]
        DS["达梦 DM8 数据源<br/>受控只读绑定 + 镜像 / CDC v2"]
        EXT["外部系统 EXT-RUOYI<br/>1 探活 + 14 动作 + 3 ES/态势读端点"]
        EVT["事件入站<br/>POST /internal/v1/events"]
        MODEL["独立工作空间 ruoyi-simulation<br/>17 对象 / 19 关系 / 10 指标 / 5 函数 /<br/>14 动作 / 5 事件 / 5 规则 / 3 条件 / 1 流程"]
        AI["智能助手 / MCP / 沙盘 / 动作中心"]
    end

    DM -->|"只读授权 + 镜像/CDC v2"| DS
    DS --> MODEL
    MODEL -->|"HTTP 动作 + Idempotency-Key + HMAC"| EXT
    EXT -->|"POST 写回 + GET 幂等对账"| ONTMOD
    ONTMOD -->|"控制指令 / 想定 / 回放 / 教学"| DM
    ONTMOD -->|"JDControl / LaunchControl / Control"| REDIS
    ONTMOD -->|"按 roomId 代理读取"| ES
    REDIS -->|"异步队列 + 节流"| ONTMOD
    ONTMOD -->|"POST /internal/v1/events (Bearer Key)"| EVT
    EVT --> MODEL
    MODEL --> AI
```

### 关键架构决策（基于双仓源码实证）

1. **达梦 DM8 主表走平台原生受控绑定与 CDC v2**：
   - RuoYi 活跃库为达梦 DM8（`application-dm.yml` 当前指向 schema `HYHJ_TY_DT_JC`，历史脚本含 `HYHJ_TY_DT`，构建脚本支持通过 `--dm-schema` 参数切换）。
   - 达梦连接必须配置 `ssl: false`、`compatMode: "Oracle"`、`mode: "实时（CDC）"`（或先以全量镜像验证，再按需对高频变更表 `SIMU_ROOM_RUNTIME`、`SIMU_PLAN_HISTORY`、`SIMU_REPLAY_INFO`、`TEACH_GROUP`、`TEACH_FORCE_BIND` 安装触发器 CDC v2）。
2. **Elasticsearch 动态索引 `sim-{roomId}` 走受控连接器读取而非静态单索引绑定**：
   - RuoYi 每场推演创建一个独立索引 `sim-{roomId}`，且模板中 `payload` 为 `enabled: false`（不建子字段倒排索引）。
   - 仁谷平台原生 ES 绑定要求固定单索引 + `_id` 主键；因此将 `SIMU_REPLAY_INFO`、`SIMU_ROOM_RUNTIME` 建为本体对象（达梦主表），过程帧与抽稀轨迹通过 `ruoyi-ontology` 新增的只读端点 `/ontology/external/es/frames`、`/es/trajectory`、`/room/live-state` 供外部系统连接器（`fetch` 操作）按 `roomId` 按需读取，避免动态建表/索引爆炸。
3. **实时事件与 10Hz 高频态势分离**：
   - `RT_UPDATE_SITUATION` 为 10Hz 全兵力高频帧，**禁止**逐帧推入 `/internal/v1/events`；需要实时位置时由 `/ontology/external/room/live-state` 或 `/route/analysis` 按需读取 Redis `state:{roomId}` 尾部帧。
   - 仅将低中频高语义事件（房间分配、战术事件过滤 `classify=6`、推演结束结算、节流后的战争迷雾发现、回放归档就绪）通过有界异步队列推送到 `/internal/v1/events`。
4. **教学班组写操作解耦 Web 登录上下文**：
   - RuoYi 原 `TeachGroupService` 的 `setRunning` / `setWaiting` / `bindForce` / `unbindForce` 强依赖 `SecurityUtils.getLoginUser()`，机器调用会触发未登录异常。
   - `ruoyi-ontology` 在独立模块内直接复用 `TeachGroupMapper` / `TeachForceBindMapper` / `RedisMessageSubscriber.invalidateTeachCache(...)` 执行事务写回，并通过独立的 Bearer Token + HMAC-SHA256 签名校验保护入站安全。

---

## 2. 语义模型全景（88 节点，`rengu.definition-package.v2`）

### 2.1 对象类型（17 个，按三大业务域划分）

| 域 | 对象编码 (`id/api`) | 显示名称 | 达梦表 (`HYHJ_TY_DT_JC`) | 主键 (`pk`) | 标题属性 | 推荐同步策略 |
|---|---|---|---|---|---|---|
| 仿真推演 | `SimuExercise` | 演习任务 | `SIMU_EXERCISE` | `id` | `name` | 镜像 / CDC |
| 仿真推演 | `SimuPlan` | 想定方案 | `SIMU_PLAN` | `id` | `scenario_name` | 镜像 / CDC |
| 仿真推演 | `SimuPlanForce` | 想定兵力 | `SIMU_PLAN_MODEL` | `id` | `name` | 镜像 / CDC |
| 仿真推演 | `SimuPlanHistory` | 推演实例 | `SIMU_PLAN_HISTORY` | `id` | `scenario_name` | **实时 CDC v2** |
| 仿真推演 | `SimuRoomRuntime` | 推演运行房间 | `SIMU_ROOM_RUNTIME` | `id` | `scenario_name` | **实时 CDC v2** |
| 仿真推演 | `SimuReplayInfo` | 回放归档记录 | `SIMU_REPLAY_INFO` | `id` | `scenario_name` | **实时 CDC v2** |
| 仿真推演 | `SimuPlanTask` | 大样本仿真任务 | `SIMU_PLAN_TASK` | `id` | `name` | 镜像 |
| 模型中心 | `McModelType` | 模型编目类型 | `MC_MODEL_TYPE` | `id` | `name` | 镜像 |
| 模型中心 | `McTypeSchema` | 模型类型 Schema | `MC_TYPE_SCHEMA` | `id` | `status` | 镜像 |
| 模型中心 | `McModelAsset` | 模型视景资源 | `MC_MODEL_ASSET` | `id` | `name` | 镜像 |
| 模型中心 | `McEquipment` | 装备能力型号 | `MC_EQUIPMENT` | `id` | `name` | 镜像 |
| 模型中心 | `McModelInstance` | 模型装备实例 | `MC_MODEL_INSTANCE` | `id` | `name` | 镜像 |
| 行为树 | `BtBehaviorEntry` | 行为库节点 | `BT_BEHAVIOR_ENTRY` | `id` | `name` | 镜像 |
| 行为树 | `BtTreeTemplate` | 行为树模板 | `BT_TREE_TEMPLATE` | `id` | `name` | 镜像 |
| 教学班组 | `TeachClass` | 教学班组 | `TEACH_CLASS` | `id` | `class_name` | 镜像 / CDC |
| 教学班组 | `TeachGroup` | 教学分组 | `TEACH_GROUP` | `id` | `group_name` | **实时 CDC v2** |
| 教学班组 | `TeachForceBind` | 学员兵力绑定 | `TEACH_FORCE_BIND` | `id` | `force_name` | **实时 CDC v2** |

> 注：以上对象全部包含 `deleted`（或对应业务键）字段，所有指标与业务条件默认叠加 `deleted = 0` 过滤，避免逻辑删除数据污染统计。

### 2.2 核心关系图谱（19 条 `LinkType`）

```mermaid
flowchart TB
    EX["SimuExercise<br/>演习任务"] -->|"1:N ExerciseHasPlans"| PL["SimuPlan<br/>想定方案"]
    PL -->|"N:1 PlanClonedFrom"| PL
    PL -->|"1:N PlanHasForces"| FO["SimuPlanForce<br/>想定兵力"]
    PL -->|"1:N PlanHasHistories"| HI["SimuPlanHistory<br/>推演实例"]
    PL -->|"1:N PlanHasTasks"| TK["SimuPlanTask<br/>大样本任务"]
    HI -->|"1:N HistoryHasRooms"| RM["SimuRoomRuntime<br/>推演运行房间"]
    PL -->|"1:N PlanHasRooms"| RM
    HI -->|"1:N HistoryHasReplays"| RP["SimuReplayInfo<br/>回放归档记录"]
    PL -->|"1:N PlanHasReplays"| RP

    FO -->|"N:1 ForceUsesModelType"| MT["McModelType<br/>模型编目类型"]
    MT -->|"1:N ModelTypeHasSchemas"| MS["McTypeSchema<br/>模型类型Schema"]
    MT -->|"1:N ModelTypeHasInstances"| MI["McModelInstance<br/>模型装备实例"]
    MI -->|"N:1 InstanceUsesAsset"| MA["McModelAsset<br/>模型视景资源"]

    TC["TeachClass<br/>教学班组"] -->|"1:N ClassHasGroups"| TG["TeachGroup<br/>教学分组"]
    TC -->|"1:N ClassHasPlans"| PL
    TG -->|"1:N GroupHasPlans"| PL
    TG -->|"1:N GroupHasForceBinds"| FB["TeachForceBind<br/>学员兵力绑定"]
    PL -->|"1:N PlanHasForceBinds"| FB
    TC -->|"1:N ClassHasReplays"| RP
```

### 2.3 码表字典（5 个）、指标（10 个）与本地本体函数（5 个）

- **码表字典 (`dictionary`)**：`dict_simu_camp`（红/蓝阵营）、`dict_simu_biz_type`（`system`/`import`）、`dict_room_status`（1运行中/2正常结束/3异常结束）、`dict_replay_source`（`engine`/`csv`/`csvrun`）、`dict_teach_group_status`（0等待/1运行）。
- **指标 (`metric`)**：
  1. `active_simu_rooms`：运行中推演房间数（`COUNT(SimuRoomRuntime)`，`status = 1 AND deleted = 0`）
  2. `abnormal_simu_rooms`：异常结束推演房间数（`COUNT(SimuRoomRuntime)`，`status = 3 AND deleted = 0`）
  3. `total_simu_plans`：有效想定方案总数（`COUNT(SimuPlan)`，`deleted = 0`）
  4. `csv_copy_plans`：CSV 副本想定数（`COUNT(SimuPlan)`，`copy_source_id IS NOT NULL AND deleted = 0`）
  5. `scenario_force_count`：有效想定兵力总数（`COUNT(SimuPlanForce)`，`deleted = 0`）
  6. `force_behavior_bound_count`：已绑定行为树兵力数（`COUNT(SimuPlanForce)`，`behavior_status = 1 AND deleted = 0`）
  7. `replay_archive_count`：回放归档记录总数（`COUNT(SimuReplayInfo)`，`deleted = 0`）
  8. `avg_replay_duration_sec`：平均回放仿真时长（`AVG(SimuReplayInfo.sim_finish_time)`，`deleted = 0 AND sim_finish_time > 0`）
  9. `mc_published_instances`：模型中心有效实例数（`COUNT(McModelInstance)`，`deleted = 0`）
  10. `running_teach_groups`：运行中教学分组数（`COUNT(TeachGroup)`，`status = 1 AND deleted = 0`）
- **本地 Python 本体函数 (`function`, `runtimeMode="local"`)**：
  1. `simu_route_haversine`：球面距离（km/海里）、初始真北航向与预计耗时测算
  2. `simu_room_is_stale`：基于最后态势上报时间戳判定运行中房间是否疑似失联（默认阈值 30000 ms）
  3. `simu_end_type_label`：引擎 `endType` (0–11) 战术语义解码与异常标记
  4. `simu_event_classify_label`：仿真事件 `classify` (0–5) 与 `eventType` (100–369) 战术分类解码
  5. `simu_replay_record_type`：按 `csvrun > csv > class > engine` 优先级派生回放显示类型

### 2.4 外部动作契约（14 个 HTTP 动作 + 4 个读/探活端点）

所有 POST 动作均走 `EXT-RUOYI` 同源路径 `/ontology/external/*`，统一遵循仁谷平台 `httpMapping.response`（`"status":"code","success":"200","failed":"500","unknown":"202","receiptId":"data","reason":"msg","code":"code"`），并在同一路径提供 `GET ?idemKey=...` 对账及统一对账 `/ontology/external/action/query?idemKey=...`（严格返回 `{"extStatus":"查到·成功"|"查到·未执行"|"查无","extRef":"..."}`）。

| 动作编码 (`action`) | 目标对象 | 默认策略 | HTTP 路径 (`POST` / `GET` 对账) | 业务作用 |
|---|---|---|---|---|
| `ruoyi_platform_maneuver` | `SimuRoomRuntime` | `confirm` | `/ontology/external/platform/maneuver` | 兵力综合机动（航向/航速/深度） |
| `ruoyi_platform_turn` | `SimuRoomRuntime` | `confirm` | `/ontology/external/platform/turn` | 单改航向（JDControl） |
| `ruoyi_platform_speed` | `SimuRoomRuntime` | `confirm` | `/ontology/external/platform/speed` | 单改航速（JDControl） |
| `ruoyi_terminate_task` | `SimuRoomRuntime` | `confirm` | `/ontology/external/simulation/terminate-task` | 终止推演房间任务（orderType=7） |
| `ruoyi_route_analysis` | `SimuRoomRuntime` | `confirm`（导入后可改 `auto`） | `/ontology/external/route/analysis` | 结合实时态势的纯计算航线分析 |
| `ruoyi_simu_control` | `SimuRoomRuntime` | `confirm` | `/ontology/external/simulation/control` | 通用推演控制（初始化/开始/暂停/加减速/终止/重做/清除） |
| `ruoyi_plan_launch` | `SimuPlan` | `confirm` | `/ontology/external/plan/launch` | 实例化想定并生成推演实例（支持 `replayStartOffsetSec`） |
| `ruoyi_plan_copy` | `SimuPlan` | `confirm` | `/ontology/external/plan/copy` | 深拷贝想定（支持按 CSV 时刻切出副本） |
| `ruoyi_replay_start` | `SimuReplayInfo` | `confirm` | `/ontology/external/replay/start` | 启动 ES 归档回放（支持迷雾阵营与 `multiSession`） |
| `ruoyi_replay_control` | `SimuReplayInfo` | `confirm` | `/ontology/external/replay/control` | 回放控制（暂停/恢复/倍速/跳转/快进快退/停止） |
| `ruoyi_teach_group_state` | `TeachGroup` | `confirm` | `/ontology/external/teaching/group/state` | 教学分组运行/等待状态切换（自动清迷雾缓存） |
| `ruoyi_teach_force_bind` | `TeachGroup` | `confirm` | `/ontology/external/teaching/force/bind` | 教学分组学员-兵力绑定/解绑（自动清迷雾缓存） |

> **只读探活与过程帧连接器端点**（供 `EXT-RUOYI` `probe` 及连接器 `fetch` 操作使用）：
> - `GET /ontology/external/health`：探活（检查 Redis、ES 归档器、回执持久化仓库状态）
> - `GET /ontology/external/es/frames?roomId=&type=&from=&to=&pageNum=&pageSize=`：按房间读取 ES 归档帧
> - `GET /ontology/external/es/trajectory?roomId=&fromTime=&toTime=&includeSnapshot=&includeSensors=`：读取抽稀轨迹与快照
> - `GET /ontology/external/room/live-state?roomId=&entityId=`：读取房间实时态势最新帧与运行态

### 2.5 外部事件（5 个）、业务条件（3 个）、规则（5 条）与编排流程（1 条）

- **外部事件 (`event`, `source="外部系统"`)**：
  1. `SimuRoomAssigned`（绑定 `SimuRoomRuntime`，来源 `RT_ASSIGN_SCENARIO_RESP`）
  2. `SimuTacticalEvent`（绑定 `SimuRoomRuntime`，来源 `RT_SIMU_EVENT`，自动过滤 `classify=6`）
  3. `SimuRunFinished`（绑定 `SimuRoomRuntime`，来源 `RT_DECUTION_CALC_RESULT`）
  4. `SimuTrackDetected`（绑定 `SimuRoomRuntime`，来源 `RG_SIMU_PLATFROM_TRACK`，按 `(roomId, side, entityId)` 节流）
  5. `SimuReplayReady`（绑定 `SimuReplayInfo`，来源 `RG_SCENARIO_REPLAY_INFO`）
- **统一业务条件 (`condition`)**：
  1. `cond_room_running`：推演房间处于运行中（`status == 1 && deleted == 0`）
  2. `cond_plan_ready_for_teaching`：想定已绑定教学班组与分组（`class_id != null && group_id != null && deleted == 0`）
  3. `cond_force_has_behavior`：兵力已装配行为树（`behavior_status == 1 && deleted == 0`）
- **规则 (`rule`)**：
  1. `rule_room_abnormal_finish`（事件 `SimuRunFinished`：异常结束或对抗失败高优告警）
  2. `rule_tactical_torpedo_alarm`（事件 `SimuTacticalEvent`：鱼雷发射/报警/命中/战损高优告警）
  3. `rule_track_enemy_detected`（事件 `SimuTrackDetected`：红/蓝战争迷雾目标发现中优告警）
  4. `rule_force_missing_model_type`（定时巡检 `SimuPlanForce`：未绑定模型编目类型的数据质量告警）
  5. `rule_replay_ready_notice`（事件 `SimuReplayReady`：回放归档就绪通知）
- **可视化 Saga 流程 (`automation`)**：
  - `flow_tactical_alert_response`：调用 `simu_end_type_label` 研判 → 分支判定是否异常/紧急 → 指挥员人工审批（`approval`，超时 300 秒）→ 执行 `ruoyi_terminate_task`（配审批护栏）。

---

## 3. 交付物清单与标准落地步骤

### 3.1 仓库交付物

| 仓库 | 文件 | 说明 |
|---|---|---|
| `rengu_ontology` | `docs/ruoyi-simulation-ontology-design.md` | 本文档：全景建模与集成方案 |
| `rengu_ontology` | `scripts/build_ruoyi_simulation_package.py` | 离线包生成器（经平台 `validate_manifest` + `run` + `compile_conditions` 校验） |
| `rengu_ontology` | `docs/ruoyi-simulation-ontology-package.v2.json` | 可直接导入的 `rengu.definition-package.v2` 定义包（88 节点） |
| `rengu_ontology` | `scripts/provision_ruoyi_ontology.py` | 一键落地/演练脚本（支持 `--dry-run`、MCP `ontology:build` 建空间、DM8/EXT-RUOYI 注册、定义包安装及 `.env` 配置片段生成） |
| `rengu_ontology` | `docs/ai/ruoyi-integration-config.example.json` | `RENGU_INTEGRATION_ADAPTERS`、`http-endpoints`、`action-authorizations` 与 RuoYi 配置样例 |
| `ruoyi` | `sql/ontology_action_receipt_dm.sql` | 达梦 DM8 动作幂等回执持久化表 `ONTOLOGY_ACTION_RECEIPT` 增量 DDL |
| `ruoyi` | `ruoyi-ontology/.../config/OntologyIntegrationProperties.java` | 统一配置绑定（`ontology.*`，无硬编码密钥） |
| `ruoyi` | `ruoyi-ontology/.../service/OntologyInboundAuthHelper.java` | Bearer Token + HMAC-SHA256 (`X-Signature-Timestamp`/`X-Signature-256`) 验签 |
| `ruoyi` | `ruoyi-ontology/.../service/OntologyActionRegistry.java` | 内存 + DM8 双层持久化幂等回执仓（支持短路与 `查到·成功`/`查到·未执行`/`查无` 三态对账） |
| `ruoyi` | `ruoyi-ontology/.../service/OntologyActionService.java` | 保留原 7 动作 + 新增推演控制/想定启停复制/回放启停/教学班组与兵力绑定/ES 与实时态势读服务 |
| `ruoyi` | `ruoyi-ontology/.../controller/OntologyActionController.java` | 14 动作 POST + 14 同路径 GET 对账 + 统一 `/action/query` + `/health` + `/es/*` + `/room/live-state` |
| `ruoyi` | `ruoyi-ontology/.../service/OntologyEventPublisher.java` & `OntologyRedisEventBridge.java` | 独立 Redis 订阅 + 有界异步队列推送至 `POST /internal/v1/events` |
| `ruoyi` | `ruoyi-admin/src/main/resources/application.yml` | 追加默认关闭且无明文密钥的 `ontology:` 配置块 |

### 3.2 生产/联调上线顺序（获测试授权后执行）

1. **RuoYi 侧准备**：
   - 在达梦 `HYHJ_TY_DT_JC` 执行 `D:\内网优化\ruoyi\sql\ontology_action_receipt_dm.sql`；
   - 通过环境变量注入 `RENGU_ONTOLOGY_INBOUND_TOKEN`、`RENGU_ONTOLOGY_SIGNING_SECRET`、`RENGU_ONTOLOGY_API_KEY`、`RENGU_ONTOLOGY_ID`，按需开启 `ontology.auth.enabled=true`、`ontology.receipt.persist-to-db=true`、`ontology.events.enabled=true`；
   - 使用 JDK 8 执行 `mvn clean package -Dmaven.test.skip=true` 并启动 `ruoyi-admin`（默认 `:8081`）。
2. **仁谷本体平台侧环境变量准备**：
   - 参考 `docs/ai/ruoyi-integration-config.example.json` 配置 `RENGU_DS_REAL_CONNECT=1`、`RENGU_DS_ALLOWED_HOSTS`（含达梦主机）、`RENGU_INTEGRATION_REAL_CONNECT=true`、`RENGU_INTEGRATION_ADAPTERS`（键 `<ontologyId>/EXT-RUOYI`）及 `RENGU_INTEGRATION_PROBE_NETWORKS` 后重启平台 API/Worker。
3. **创建工作空间、注册源与导入定义包**：
   - 运行 `python scripts/provision_ruoyi_ontology.py --dry-run` 预检全部动作清单与配置片段；
   - 创建独立工作空间 `ruoyi-simulation`，注册达梦数据源 `DS-RUOYI-DM8` 与外部系统 `EXT-RUOYI`（含 1 个探活 + 14 个动作端点）；
   - 通过平台前端「交付与包管理 → 导入交付包」或 `provision_ruoyi_ontology.py` 导入 `docs/ruoyi-simulation-ontology-package.v2.json`，完成 17 个对象的达梦表绑定（或先选托管表演练）与 14 个动作接口映射，保存外部动作授权（`/action-authorizations`）；
   - 对高频表启用镜像或 CDC v2（`plan → install → enable`），并在工作空间签发最小权限 API Key（`events:ingest` 给 RuoYi 事件桥，`meta:read` + `objects:read` + `actions:execute` 给 AI/MCP）；
   - 通过平台前端真实验收：能力目录、对象查询、指标计算、智能助手问答、动作确认/对账、事件入站触发告警。
