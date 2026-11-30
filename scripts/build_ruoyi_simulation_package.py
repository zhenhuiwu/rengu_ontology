"""Build the RuoYi Simulation Ontology v2 definition package offline.

Does not touch any database, HTTP endpoint, or runtime service.
Validates every node against the platform's own delivery/rule/function contracts
and writes docs/ruoyi-simulation-ontology-package.v2.json.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.modules.delivery import logic_assets  # noqa: E402
from app.modules.delivery.contracts import manifest_digest, portable, references  # noqa: E402
from app.modules.delivery.object_bindings import _requirement  # noqa: E402
from app.modules.delivery.service import validate_manifest  # noqa: E402
from app.modules.dynamic.rule_editor import compile_conditions  # noqa: E402
from app.modules.functions.runtime import run as run_local_function  # noqa: E402
from app.modules.integration.adapters import AdapterConfig  # noqa: E402
from app.modules.integration.http_endpoints import HttpEndpointsIn, validate_endpoint_params  # noqa: E402
from app.modules.static.release_readiness import object_structure  # noqa: E402


DEFAULT_DM_SCHEMA = "hyhj_ty_dt_jc"
EXT_SYSTEM_CODE = "EXT-RUOYI"


def _prop(
    api: str,
    name: str,
    typ: str,
    source: str,
    *,
    pk: bool = False,
    title: bool = False,
    dim: bool = False,
    desc: str = "",
    unit: str = "",
    enum_name: str = "",
) -> dict:
    item = {
        "api": api,
        "name": name,
        "type": typ,
        "source": source.lower(),
        "pk": pk,
        "title": title,
        "dim": dim,
        "searchable": pk or title or typ == "string",
        "filterable": pk or dim or typ in {"string", "integer", "enum", "boolean", "timestamp"},
        "sortable": typ in {"integer", "decimal", "timestamp", "date"} or pk,
        "listed": True,
    }
    if desc:
        item["desc"] = desc
    if unit:
        item["unit"] = unit
    if enum_name:
        item["enumName"] = enum_name
    return item


def _object_specs() -> list[tuple[str, str, str, str, str, str, list[dict]]]:
    """(code, name, group, table, pk, desc, properties)"""
    return [
        (
            "SimuExercise",
            "演习任务",
            "仿真推演",
            "SIMU_EXERCISE",
            "id",
            "顶层演习任务容器，关联下属想定方案与参演单位（达梦 SIMU_EXERCISE）。",
            [
                _prop("id", "演习编号", "string", "ID", pk=True),
                _prop("name", "演习名称", "string", "NAME", title=True),
                _prop("exercise_describe", "演习描述", "string", "EXERCISE_DESCRIBE"),
                _prop("unit_id", "组织单位编号", "string", "UNIT_ID"),
                _prop("unit_name", "组织单位", "string", "UNIT_NAME", dim=True),
                _prop("start_time", "开始时间", "timestamp", "START_TIME"),
                _prop("end_time", "结束时间", "timestamp", "END_TIME"),
                _prop("model_type", "流程模式", "string", "MODEL_TYPE", dim=True, desc="1自主/2大样本/3引导"),
                _prop("process_id", "流程编号", "string", "PROCESS_ID"),
                _prop("biz_type", "业务来源", "string", "BIZ_TYPE", dim=True, desc="system/import", enum_name="dict_simu_biz_type"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "SimuPlan",
            "想定方案",
            "仿真推演",
            "SIMU_PLAN",
            "id",
            "仿真想定方案核心定义，支持原生创建、CSV 轨迹导入与带时间偏移副本复制（达梦 SIMU_PLAN）。",
            [
                _prop("id", "想定编号", "string", "ID", pk=True),
                _prop("scenario_name", "想定名称", "string", "SCENARIO_NAME", title=True),
                _prop("plan_id", "演习任务编号", "string", "PLAN_ID", dim=True, desc="关联 SIMU_EXERCISE.ID"),
                _prop("simulation_duration", "仿真时长", "integer", "SIMULATION_DURATION", unit="秒"),
                _prop("env_model_id", "环境模型编号", "integer", "ENV_MODEL_ID"),
                _prop("description", "想定描述", "string", "DESCRIPTION"),
                _prop("type", "仿真模式", "integer", "TYPE", dim=True, desc="1实时推演/2大样本"),
                _prop("start_time", "开始时间", "timestamp", "START_TIME"),
                _prop("end_time", "结束时间", "timestamp", "END_TIME"),
                _prop("simulation_count", "大样本次数", "integer", "SIMULATION_COUNT"),
                _prop("record_count", "大样本记录次数", "integer", "RECORD_COUNT"),
                _prop("biz_type", "业务来源", "string", "BIZ_TYPE", dim=True, desc="system/import", enum_name="dict_simu_biz_type"),
                _prop("copy_source_id", "副本源想定编号", "string", "COPY_SOURCE_ID"),
                _prop("replay_start_offset", "回放起点偏移", "integer", "REPLAY_START_OFFSET", unit="秒"),
                _prop("class_id", "关联教学班组", "integer", "CLASS_ID", dim=True),
                _prop("group_id", "关联教学分组", "integer", "GROUP_ID", dim=True),
                _prop("design_status", "实验设计状态", "integer", "DESIGN_STATUS", dim=True),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "SimuPlanForce",
            "想定兵力",
            "仿真推演",
            "SIMU_PLAN_MODEL",
            "id",
            "想定方案中的红蓝兵力实例及初始位姿、模型与行为树装配（达梦 SIMU_PLAN_MODEL）。",
            [
                _prop("id", "兵力行主键", "string", "ID", pk=True),
                _prop("plan_id", "所属想定编号", "string", "PLAN_ID", dim=True),
                _prop("entity_id", "引擎兵力批号", "string", "ENTITY_ID", dim=True),
                _prop("name", "兵力名称", "string", "NAME", title=True),
                _prop("camp", "所属阵营", "integer", "CAMP", dim=True, desc="1红方/2蓝方", enum_name="dict_simu_camp"),
                _prop("init_x", "初始经度", "decimal", "INIT_X", unit="°"),
                _prop("init_y", "初始纬度", "decimal", "INIT_Y", unit="°"),
                _prop("init_z", "初始高度深度", "decimal", "INIT_Z", unit="m"),
                _prop("init_angle", "初始航向", "decimal", "INIT_ANGLE", unit="°"),
                _prop("init_speed", "初始航速", "decimal", "INIT_SPEED"),
                _prop("monad", "速度单位", "string", "MONAD", dim=True),
                _prop("platform_id", "平台编号", "integer", "PLATFORM_ID"),
                _prop("type", "兵力细分类型", "integer", "TYPE", dim=True),
                _prop("mark", "兵力分组标记", "string", "MARK", dim=True),
                _prop("valid", "是否有效", "integer", "VALID", dim=True),
                _prop("run_time", "启动时间", "integer", "RUN_TIME", unit="秒"),
                _prop("equipment_id", "挂载装备编码", "string", "EQUIPMENT_ID"),
                _prop("model_init", "关联模型实例编号", "string", "MODEL_INIT", dim=True, desc="关联 MC_MODEL_INSTANCE.ID"),
                _prop("carry_info", "平台实例参数JSON", "string", "CARRY_INFO", desc="由模型实例 PROPS 继承的业务参数"),
                _prop("terrace", "挂载装备明细JSON", "string", "TERRACE", desc="关联 MC_EQUIPMENT 的装备列表与参数"),
                _prop("behavior_status", "行为树绑定状态", "integer", "BEHAVIOR_STATUS", dim=True, desc="0未绑定/1已绑定"),
                _prop("config_tree_id", "模型编目节点", "string", "CONFIG_TREE_ID", dim=True),
                _prop("config_tree_name", "模型编目名称", "string", "CONFIG_TREE_NAME", dim=True),
                _prop("biz_type", "业务来源", "string", "BIZ_TYPE", dim=True, enum_name="dict_simu_biz_type"),
                _prop("is_shadow", "影子轨迹推送开关", "integer", "IS_SHADOW", dim=True),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "SimuPlanHistory",
            "推演实例",
            "仿真推演",
            "SIMU_PLAN_HISTORY",
            "id",
            "一次想定发起的仿真推演运行实例（下发引擎时作为 reqUUID，达梦 SIMU_PLAN_HISTORY）。",
            [
                _prop("id", "推演实例编号", "string", "ID", pk=True),
                _prop("history_id", "源想定编号", "string", "HISTORY_ID", dim=True),
                _prop("plan_id", "演习任务编号", "string", "PLAN_ID", dim=True),
                _prop("scenario_name", "想定名称", "string", "SCENARIO_NAME", title=True),
                _prop("simulation_duration", "仿真时长", "integer", "SIMULATION_DURATION", unit="秒"),
                _prop("type", "仿真模式", "integer", "TYPE", dim=True, desc="1实时推演/2大样本"),
                _prop("status", "推演状态", "integer", "STATUS", dim=True, desc="0推演中/1推演完成/2未开始"),
                _prop("room_id", "引擎房间号", "integer", "ROOM_ID"),
                _prop("biz_type", "业务来源", "string", "BIZ_TYPE", dim=True, enum_name="dict_simu_biz_type"),
                _prop("replay_start_offset", "回放起点偏移", "integer", "REPLAY_START_OFFSET", unit="秒"),
                _prop("simulation_count", "大样本次数", "integer", "SIMULATION_COUNT"),
                _prop("record_count", "记录次数", "integer", "RECORD_COUNT"),
                _prop("run_times", "已运行次数", "integer", "RUN_TIMES"),
                _prop("total_run_times", "总运行次数", "integer", "TOTAL_RUN_TIMES"),
                _prop("assess", "评估报告状态", "integer", "ASSESS", dim=True),
                _prop("start_time", "开始时间", "timestamp", "START_TIME"),
                _prop("end_time", "结束时间", "timestamp", "END_TIME"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "SimuRoomRuntime",
            "推演运行房间",
            "仿真推演",
            "SIMU_ROOM_RUNTIME",
            "id",
            "引擎分配房间号后的实时运行态登记表，记录步长与心跳水位（达梦 SIMU_ROOM_RUNTIME）。",
            [
                _prop("id", "房间登记主键", "string", "ID", pk=True),
                _prop("room_id", "引擎房间号", "integer", "ROOM_ID", dim=True),
                _prop("history_id", "源想定编号", "string", "HISTORY_ID", dim=True),
                _prop("plan_history_id", "推演实例编号", "string", "PLAN_HISTORY_ID", dim=True),
                _prop("scenario_name", "想定名称", "string", "SCENARIO_NAME", title=True),
                _prop("simu_type", "仿真类型", "string", "SIMU_TYPE", dim=True, desc="real/dyb"),
                _prop("simu_seq", "大样本序号", "integer", "SIMU_SEQ"),
                _prop("status", "运行状态", "integer", "STATUS", dim=True, desc="1运行中/2正常结束/3异常结束", enum_name="dict_room_status"),
                _prop("start_time", "开始时间", "timestamp", "START_TIME"),
                _prop("end_time", "结束时间", "timestamp", "END_TIME"),
                _prop("latest_step", "最新作战步长", "integer", "LATEST_STEP", unit="ms"),
                _prop("latest_report_ms", "最后心跳时间戳", "integer", "LATEST_REPORT_MS", unit="ms"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
                _prop("edit_time", "更新时间", "timestamp", "EDIT_TIME"),
            ],
        ),
        (
            "SimuReplayInfo",
            "回放归档记录",
            "复盘回放",
            "SIMU_REPLAY_INFO",
            "id",
            "推演或 CSV 导入生成的回放归档元数据，指向 ES 索引 sim-{roomId}（达梦 SIMU_REPLAY_INFO）。",
            [
                _prop("id", "回放编号", "string", "ID", pk=True),
                _prop("simu_room_id", "推演房间号", "integer", "SIMU_ROOM_ID"),
                _prop("room_id", "C端房间号", "integer", "ROOM_ID"),
                _prop("simu_type", "仿真类型", "string", "SIMU_TYPE", dim=True),
                _prop("scenario_name", "想定名称", "string", "SCENARIO_NAME", title=True),
                _prop("plan_history_id", "推演实例编号", "string", "PLAN_HISTORY_ID", dim=True),
                _prop("history_id", "源想定编号", "string", "HISTORY_ID", dim=True),
                _prop("sim_finish_time", "仿真结束时长", "decimal", "SIM_FINISH_TIME", unit="秒"),
                _prop("replay_data_count", "归档帧总数", "integer", "REPLAY_DATA_COUNT", unit="帧"),
                _prop("simu_start_time", "推演开始时间", "timestamp", "SIMU_START_TIME"),
                _prop("receive_time", "归档登记时间", "timestamp", "RECEIVE_TIME"),
                _prop("source_type", "回放来源", "string", "SOURCE_TYPE", dim=True, desc="engine/csv/csvrun", enum_name="dict_replay_source"),
                _prop("owner_type", "归属类型", "string", "OWNER_TYPE", dim=True, desc="personal/class"),
                _prop("owner_user_id", "归属用户编号", "integer", "OWNER_USER_ID"),
                _prop("user_id", "生成者用户编号", "integer", "USER_ID"),
                _prop("class_id", "关联教学班组", "integer", "CLASS_ID", dim=True),
                _prop("replay_start_offset", "回放起点偏移", "integer", "REPLAY_START_OFFSET", unit="秒"),
                _prop("replay_file_name", "回放文件名", "string", "REPLAY_FILE_NAME"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
            ],
        ),
        (
            "SimuPlanTask",
            "大样本仿真任务",
            "仿真推演",
            "SIMU_PLAN_TASK",
            "id",
            "想定下的仿真/大样本撒点运行任务配置（达梦 SIMU_PLAN_TASK）。",
            [
                _prop("id", "任务编号", "string", "ID", pk=True),
                _prop("name", "任务名称", "string", "NAME", title=True),
                _prop("simu_plan_id", "所属想定编号", "string", "SIMU_PLAN_ID", dim=True),
                _prop("simu_mode", "仿真模式", "integer", "SIMU_MODE", dim=True, desc="1推演/2大样本"),
                _prop("simu_times", "仿真次数", "integer", "SIMU_TIMES"),
                _prop("record_times", "记录次数", "integer", "RECORD_TIMES"),
                _prop("hui_ju_qu_flag", "会聚区开关", "integer", "HUI_JU_QU_FLAG", dim=True, desc="0关闭/1开启"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "McModelType",
            "模型编目类型",
            "模型中心",
            "MC_MODEL_TYPE",
            "id",
            "模型中心 v2 唯一分类编目树节点，挂载 Schema 与实例（达梦 MC_MODEL_TYPE）。",
            [
                _prop("id", "编目节点编号", "string", "ID", pk=True),
                _prop("parent_id", "父节点编号", "string", "PARENT_ID", dim=True),
                _prop("name", "类型名称", "string", "NAME", title=True),
                _prop("mark", "类型唯一标识", "string", "MARK", dim=True),
                _prop("sort", "排序号", "integer", "SORT"),
                _prop("remark", "备注", "string", "REMARK"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "McTypeSchema",
            "模型类型Schema",
            "模型中心",
            "MC_TYPE_SCHEMA",
            "id",
            "编目类型节点下版本只增不改的参数 Schema 定义（达梦 MC_TYPE_SCHEMA）。",
            [
                _prop("id", "Schema编号", "string", "ID", pk=True),
                _prop("type_id", "编目类型编号", "string", "TYPE_ID", dim=True),
                _prop("schema_version", "版本号", "integer", "SCHEMA_VERSION"),
                _prop("status", "发布状态", "string", "STATUS", title=True, dim=True, desc="draft/published/deprecated"),
                _prop("publish_time", "发布时间", "timestamp", "PUBLISH_TIME"),
                _prop("remark", "备注", "string", "REMARK"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "McModelAsset",
            "模型视景资源",
            "模型中心",
            "MC_MODEL_ASSET",
            "id",
            "模型中心全局 2D/3D 视景资源池，受 ref_count 删除保护（达梦 MC_MODEL_ASSET）。",
            [
                _prop("id", "资源编号", "string", "ID", pk=True),
                _prop("name", "资源名称", "string", "NAME", title=True),
                _prop("category", "资源分类", "string", "CATEGORY", dim=True),
                _prop("model_type", "平台模型大类", "integer", "MODEL_TYPE", dim=True),
                _prop("ref_count", "被引用次数", "integer", "REF_COUNT"),
                _prop("remark", "备注", "string", "REMARK"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "McFieldDef",
            "参数字段字典",
            "模型中心",
            "MC_FIELD_DEF",
            "id",
            "模型中心平台与装备参数字段字典，定义中文名、数据类型、单位与取值上下限（达梦 MC_FIELD_DEF）。",
            [
                _prop("id", "字段定义编号", "string", "ID", pk=True),
                _prop("field_domain", "字段归属域", "string", "FIELD_DOMAIN", dim=True, desc="platform/equipment"),
                _prop("field_key", "参数英文键", "string", "FIELD_KEY", dim=True),
                _prop("label", "参数中文名称", "string", "LABEL", title=True),
                _prop("data_type", "数据类型", "string", "DATA_TYPE", dim=True),
                _prop("ui_type", "控件类型", "string", "UI_TYPE", dim=True),
                _prop("unit", "物理量纲单位", "string", "UNIT", dim=True),
                _prop("min_value", "最小允许值", "decimal", "MIN_VALUE"),
                _prop("max_value", "最大允许值", "decimal", "MAX_VALUE"),
                _prop("required", "是否必填", "integer", "REQUIRED", dim=True),
                _prop("status", "状态", "string", "STATUS", dim=True),
                _prop("remark", "说明", "string", "REMARK"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "McEquipment",
            "装备能力型号",
            "模型中心",
            "MC_EQUIPMENT",
            "id",
            "模型中心全局装备能力池（雷达/声呐/电子战/指挥/武器，含装备参数 PARAMS，达梦 MC_EQUIPMENT）。",
            [
                _prop("id", "装备编号", "string", "ID", pk=True),
                _prop("name", "装备名称", "string", "NAME", title=True),
                _prop("category", "装备分类", "string", "CATEGORY", dim=True),
                _prop("params", "装备参数JSON", "string", "PARAMS", desc="装备自身参数键值对 JSON，键含义可对照 McFieldDef"),
                _prop("ref_count", "被绑定次数", "integer", "REF_COUNT"),
                _prop("remark", "备注", "string", "REMARK"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "McModelInstance",
            "模型装备实例",
            "模型中心",
            "MC_MODEL_INSTANCE",
            "id",
            "编目类型、版本化 Schema、视景资源与装备绑定的交汇实例，含平台参数 PROPS 与挂载装备清单 BINDINGS（达梦 MC_MODEL_INSTANCE）。",
            [
                _prop("id", "实例编号", "string", "ID", pk=True),
                _prop("type_id", "编目类型编号", "string", "TYPE_ID", dim=True),
                _prop("schema_version", "钉住Schema版本", "integer", "SCHEMA_VERSION"),
                _prop("asset_id", "绑定视景资源编号", "string", "ASSET_ID", dim=True),
                _prop("name", "实例名称", "string", "NAME", title=True),
                _prop("category", "实例类别", "string", "CATEGORY", dim=True),
                _prop("props", "平台参数JSON", "string", "PROPS", desc="平台实例业务参数 JSON（如最大航速/排水量/潜深等）"),
                _prop("bindings", "挂载装备清单JSON", "string", "BINDINGS", desc="实例绑定装备数组 JSON [{equipmentId,slot,params}]"),
                _prop("remark", "备注", "string", "REMARK"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "BtBehaviorEntry",
            "行为库节点",
            "行为树",
            "BT_BEHAVIOR_ENTRY",
            "id",
            "行为树编辑器可复用的战术动作与条件节点库（达梦 BT_BEHAVIOR_ENTRY）。",
            [
                _prop("id", "行为条目主键", "string", "ID", pk=True),
                _prop("type", "节点类型标识", "string", "TYPE", dim=True),
                _prop("name", "节点名称", "string", "NAME", title=True),
                _prop("category", "节点分类", "string", "CATEGORY", dim=True),
                _prop("kind", "动作或条件", "string", "KIND", dim=True, desc="action/condition"),
                _prop("can_have_children", "允许子节点", "integer", "CAN_HAVE_CHILDREN"),
                _prop("is_condition", "是否条件节点", "integer", "IS_CONDITION", dim=True),
                _prop("description", "节点说明", "string", "DESCRIPTION"),
                _prop("version", "条目版本", "string", "VERSION"),
                _prop("author", "作者", "string", "AUTHOR", dim=True),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("created_at", "创建时间", "timestamp", "CREATED_AT"),
            ],
        ),
        (
            "BtTreeTemplate",
            "行为树模板",
            "行为树",
            "BT_TREE_TEMPLATE",
            "id",
            "按潜艇/水面舰/飞机/无人机等平台分类的战术行为树模板（达梦 BT_TREE_TEMPLATE）。",
            [
                _prop("id", "模板主键", "string", "ID", pk=True),
                _prop("code", "模板编码", "string", "CODE", dim=True),
                _prop("name", "模板名称", "string", "NAME", title=True),
                _prop("description", "模板说明", "string", "DESCRIPTION"),
                _prop("platform", "适用平台", "string", "PLATFORM", dim=True),
                _prop("node_count", "节点数量", "integer", "NODE_COUNT"),
                _prop("visible", "是否可见", "integer", "VISIBLE", dim=True),
                _prop("source", "模板来源", "string", "SOURCE", dim=True, desc="builtin/user"),
                _prop("created_by", "创建人", "string", "CREATED_BY", dim=True),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("created_at", "创建时间", "timestamp", "CREATED_AT"),
            ],
        ),
        (
            "TeachClass",
            "教学班组",
            "教学实训",
            "TEACH_CLASS",
            "id",
            "实训教学班组，维护教员归属、学员集合与班组级回放隔离（达梦 TEACH_CLASS）。",
            [
                _prop("id", "班组编号", "integer", "ID", pk=True),
                _prop("class_name", "班组名称", "string", "CLASS_NAME", title=True),
                _prop("teacher_id", "教员用户编号", "integer", "TEACHER_ID"),
                _prop("teacher_name", "教员姓名", "string", "TEACHER_NAME", dim=True),
                _prop("description", "班组说明", "string", "DESCRIPTION"),
                _prop("status", "启用状态", "integer", "STATUS", dim=True, desc="0停用/1启用"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "TeachGroup",
            "教学分组",
            "教学实训",
            "TEACH_GROUP",
            "id",
            "班组下属对抗分组，同班同时仅允许一个运行组以驱动红蓝战争迷雾分发（达梦 TEACH_GROUP）。",
            [
                _prop("id", "分组编号", "integer", "ID", pk=True),
                _prop("class_id", "所属班组编号", "integer", "CLASS_ID", dim=True),
                _prop("group_name", "分组名称", "string", "GROUP_NAME", title=True),
                _prop("description", "分组说明", "string", "DESCRIPTION"),
                _prop("status", "运行状态", "integer", "STATUS", dim=True, desc="0等待/1运行", enum_name="dict_teach_group_status"),
                _prop("deleted", "逻辑删除", "integer", "DELETED", dim=True),
                _prop("create_time", "创建时间", "timestamp", "CREATE_TIME"),
            ],
        ),
        (
            "TeachForceBind",
            "学员兵力绑定",
            "教学实训",
            "TEACH_FORCE_BIND",
            "id",
            "教学分组内学员与想定兵力的唯一绑定记录，决定战争迷雾红蓝视角（达梦 TEACH_FORCE_BIND）。",
            [
                _prop("id", "绑定记录主键", "integer", "ID", pk=True),
                _prop("user_id", "学员用户编号", "integer", "USER_ID", dim=True),
                _prop("user_name", "学员姓名", "string", "USER_NAME", dim=True),
                _prop("group_id", "分组编号", "integer", "GROUP_ID", dim=True),
                _prop("plan_id", "想定编号", "string", "PLAN_ID", dim=True),
                _prop("plan_name", "想定名称", "string", "PLAN_NAME"),
                _prop("entity_id", "兵力实体批号", "string", "ENTITY_ID", dim=True),
                _prop("force_name", "兵力名称", "string", "FORCE_NAME", title=True),
                _prop("camp", "兵力阵营", "integer", "CAMP", dim=True, desc="1红方/2蓝方", enum_name="dict_simu_camp"),
                _prop("create_time", "绑定时间", "timestamp", "CREATE_TIME"),
            ],
        ),
    ]


def _relation_specs() -> list[tuple[str, str, str, str, str, str, str, str, str]]:
    """(code, name, from_obj, to_obj, card, from_prop, to_prop, reverse, desc)"""
    return [
        ("ExerciseHasPlans", "演习包含想定", "SimuExercise", "SimuPlan", "1 : N", "id", "plan_id", "所属演习任务", "一个演习任务下挂载多个想定方案。"),
        ("ExerciseHasHistories", "演习包含推演实例", "SimuExercise", "SimuPlanHistory", "1 : N", "id", "plan_id", "所属演习任务", "直接从顶层演习任务穿透查询下属全部推演运行实例（SIMU_PLAN_HISTORY.PLAN_ID）。"),
        ("PlanHasForces", "想定部署兵力", "SimuPlan", "SimuPlanForce", "1 : N", "id", "plan_id", "所属想定方案", "想定方案包含多条红蓝兵力实例配置。"),
        ("PlanHasHistories", "想定产生推演实例", "SimuPlan", "SimuPlanHistory", "1 : N", "id", "history_id", "来源想定方案", "一次想定可发起多轮仿真推演运行实例。"),
        ("PlanHasTasks", "想定包含大样本任务", "SimuPlan", "SimuPlanTask", "1 : N", "id", "simu_plan_id", "所属想定方案", "想定关联的参数撒点与大样本运行任务。"),
        ("PlanClonedFrom", "副本想定溯源", "SimuPlan", "SimuPlan", "N : 1", "copy_source_id", "id", "衍生副本想定", "副本想定指向被复制的源想定（含 CSV 时刻副本）。"),
        ("HistoryHasRooms", "推演实例分配房间", "SimuPlanHistory", "SimuRoomRuntime", "1 : N", "id", "plan_history_id", "所属推演实例", "推演实例与引擎运行房间的关联（大样本一对多房间）。"),
        ("PlanHasRooms", "想定关联运行房间", "SimuPlan", "SimuRoomRuntime", "1 : N", "id", "history_id", "所属想定方案", "直接从想定方案穿透查询历史或当前推演房间。"),
        ("HistoryHasReplays", "推演实例归档回放", "SimuPlanHistory", "SimuReplayInfo", "1 : N", "id", "plan_history_id", "来源推演实例", "推演运行结束后生成的 ES 回放归档记录。"),
        ("PlanHasReplays", "想定关联回放归档", "SimuPlan", "SimuReplayInfo", "1 : N", "id", "history_id", "来源想定方案", "想定下全部回放归档记录（含 engine/csv/csvrun）。"),
        ("RoomHasReplays", "推演房间关联回放归档", "SimuRoomRuntime", "SimuReplayInfo", "1 : N", "room_id", "simu_room_id", "对应推演房间", "按引擎房间号直接打通实时运行房间记录与 ES 复盘回放归档记录。"),
        ("ForceUsesModelType", "兵力引用模型编目", "SimuPlanForce", "McModelType", "N : 1", "config_tree_id", "id", "使用该编目的兵力", "兵力装配关联的模型中心编目节点。"),
        ("ForceUsesModelInstance", "兵力关联模型中心实例", "SimuPlanForce", "McModelInstance", "N : 1", "model_init", "id", "采用该模型实例的兵力", "新契约兵力通过 model_init 直接指向模型中心平台实例（MC_MODEL_INSTANCE.ID）。"),
        ("ForceBindsEquipment", "想定兵力主挂载装备", "SimuPlanForce", "McEquipment", "N : 1", "equipment_id", "id", "挂载该装备的兵力", "想定兵力通过 equipment_id 关联模型中心全局装备能力池（多装备明细存于 terrace JSON）。"),
        ("ModelTypeParentOf", "模型编目父子层级", "McModelType", "McModelType", "N : 1", "parent_id", "id", "下级子编目", "模型中心 v2 分类编目树的上下级父子关系（如水面舰艇 → 导弹驱逐舰/导弹护卫舰）。"),
        ("ModelTypeHasSchemas", "编目类型拥有Schema", "McModelType", "McTypeSchema", "1 : N", "id", "type_id", "所属编目类型", "编目节点下按版本号演进的参数 Schema。"),
        ("ModelTypeHasInstances", "编目类型拥有实例", "McModelType", "McModelInstance", "1 : N", "id", "type_id", "所属编目类型", "挂接在编目类型下的具体装备模型实例。"),
        ("InstanceUsesAsset", "模型实例使用视景资源", "McModelInstance", "McModelAsset", "N : 1", "asset_id", "id", "引用该视景资源的实例", "模型实例绑定的 2D/3D 视景资源池条目。"),
        ("ClassHasGroups", "教学班组包含分组", "TeachClass", "TeachGroup", "1 : N", "id", "class_id", "所属教学班组", "一个教学班组可划分多个对抗分组。"),
        ("ClassHasPlans", "教学班组关联想定", "TeachClass", "SimuPlan", "1 : N", "id", "class_id", "关联教学班组", "教学班组绑定的实训想定方案。"),
        ("GroupHasPlans", "教学分组关联想定", "TeachGroup", "SimuPlan", "1 : N", "id", "group_id", "关联教学分组", "教学分组当前关联推演的想定方案。"),
        ("GroupHasForceBinds", "教学分组分配兵力", "TeachGroup", "TeachForceBind", "1 : N", "id", "group_id", "所属教学分组", "分组内的学员-兵力绑定明细。"),
        ("PlanHasForceBinds", "想定兵力教学分配", "SimuPlan", "TeachForceBind", "1 : N", "id", "plan_id", "所属想定方案", "想定方案中各兵力在教学场景下的学员分配关系。"),
        ("ClassHasReplays", "教学班组归档回放", "TeachClass", "SimuReplayInfo", "1 : N", "id", "class_id", "归属教学班组", "归属于教学班组的实训复盘回放记录。"),
    ]


def _dictionary_specs() -> list[tuple[str, str, str, list[tuple[str, str, str]]]]:
    return [
        (
            "dict_simu_camp",
            "兵力阵营码表",
            "仿真与战争迷雾红蓝方阵营编码（SIMU_PLAN_MODEL.CAMP / TEACH_FORCE_BIND.CAMP）。",
            [("1", "1", "红方"), ("2", "2", "蓝方")],
        ),
        (
            "dict_simu_biz_type",
            "想定业务来源码表",
            "区分系统原生创建想定与 CSV 外部轨迹导入想定。",
            [("system", "system", "系统原生创建"), ("import", "import", "外部CSV轨迹导入")],
        ),
        (
            "dict_room_status",
            "推演房间运行状态码表",
            "SIMU_ROOM_RUNTIME.STATUS 状态枚举。",
            [("1", "1", "运行中"), ("2", "2", "正常结束"), ("3", "3", "异常结束")],
        ),
        (
            "dict_replay_source",
            "回放归档来源码表",
            "SIMU_REPLAY_INFO.SOURCE_TYPE 来源分类。",
            [("engine", "engine", "原生推演回放"), ("csv", "csv", "CSV轨迹导入回放"), ("csvrun", "csvrun", "CSV副本引擎推演回放")],
        ),
        (
            "dict_teach_group_status",
            "教学分组状态码表",
            "TEACH_GROUP.STATUS 状态枚举（同班至多一个运行组）。",
            [("0", "0", "等待中"), ("1", "1", "运行中")],
        ),
    ]


def _function_specs() -> list[tuple[str, str, str, str, dict, object, str, str, str]]:
    """(name, title, args_sig, ret_sig, sample_in, expected_out, prefix, body, desc)"""
    return [
        (
            "simu_route_haversine",
            "仿真球面航线与耗时测算",
            "start_lon: float, start_lat: float, end_lon: float, end_lat: float, speed_kn: float = 12.0",
            "dict",
            {"start_lon": 121.0, "start_lat": 14.5, "end_lon": 122.0, "end_lat": 14.5, "speed_kn": 12.0},
            {
                "distanceKm": 107.65,
                "distanceNm": 58.13,
                "initialBearingDeg": 89.9,
                "speedKn": 12.0,
                "etaMinutes": 291,
            },
            "import math\n\n",
            (
                "r = 6371.0\n"
                "    lat1 = math.radians(start_lat)\n"
                "    lat2 = math.radians(end_lat)\n"
                "    d_lat = math.radians(end_lat - start_lat)\n"
                "    d_lon = math.radians(end_lon - start_lon)\n"
                "    a = math.sin(d_lat / 2.0) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(d_lon / 2.0) ** 2\n"
                "    dist_km = r * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))\n"
                "    y = math.sin(d_lon) * math.cos(lat2)\n"
                "    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(d_lon)\n"
                "    bearing = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0\n"
                "    spd = speed_kn if speed_kn > 0 else 12.0\n"
                "    dist_nm = dist_km / 1.852\n"
                "    eta_min = round((dist_nm / spd) * 60.0)\n"
                "    return {\n"
                "        'distanceKm': round(dist_km, 2),\n"
                "        'distanceNm': round(dist_nm, 2),\n"
                "        'initialBearingDeg': round(bearing, 1),\n"
                "        'speedKn': round(spd, 2),\n"
                "        'etaMinutes': int(eta_min),\n"
                "    }"
            ),
            "与 RuoYi OntologyActionService.routeAnalysis 同口径的离线球面航程、初始真北航向与预计耗时计算。",
        ),
        (
            "simu_room_is_stale",
            "推演房间心跳失联判定",
            "status: int | None, latest_report_ms: int | None, now_ms: int, threshold_ms: int = 30000",
            "bool",
            {"status": 1, "latest_report_ms": 1700000000000, "now_ms": 1700000045000, "threshold_ms": 30000},
            True,
            "",
            (
                "if status != 1:\n"
                "        return False\n"
                "    if latest_report_ms == None:\n"
                "        return True\n"
                "    return (now_ms - latest_report_ms) > threshold_ms"
            ),
            "与 SimuRoomRuntimeService 30 秒心跳窗口一致：仅对 status=1（运行中）房间判定是否超时失联。",
        ),
        (
            "simu_end_type_label",
            "推演结束原因语义解码",
            "end_type: int",
            "dict",
            {"end_type": 2},
            {"code": 2, "label": "对抗失败（本艇被击中）", "abnormal": True},
            "",
            (
                "labels = {\n"
                "        '0': '结束原因未知',\n"
                "        '1': '手动正常结束',\n"
                "        '2': '对抗失败（本艇被击中）',\n"
                "        '3': '对抗胜利（敌方全部被摧毁）',\n"
                "        '4': '到达设定仿真时长',\n"
                "        '5': '异常：未设置海洋环境',\n"
                "        '6': '异常：未找到海洋环境模型',\n"
                "        '7': '异常：想定没有兵力',\n"
                "        '8': '异常：无效想定',\n"
                "        '9': '异常：创建兵力失败',\n"
                "        '10': '异常：未找到兵力模型',\n"
                "        '11': '异常：初始化兵力失败',\n"
                "    }\n"
                "    label = labels.get(str(end_type), '未知结束码')\n"
                "    abnormal = end_type == 0 or end_type == 2 or end_type >= 5\n"
                "    return {'code': end_type, 'label': label, 'abnormal': abnormal}"
            ),
            "将引擎 RT_DECUTION_CALC_RESULT.endType（0-11）解码为中文战术结论与异常标记。",
        ),
        (
            "simu_event_classify_label",
            "仿真战术事件分类与高危判定",
            "classify: int, event_type: int",
            "dict",
            {"classify": 1, "event_type": 204},
            {"category": "武器发控", "eventName": "鱼雷报警", "highRisk": True},
            "",
            (
                "cats = {'0': '初始化/无', '1': '武器发控', '2': '机动控制', '3': '通信', '4': '探测', '5': '交战'}\n"
                "    names = {\n"
                "        '100': '仿真初始化', '101': '仿真开始', '102': '仿真停止',\n"
                "        '200': '发射鱼雷', '201': '鱼雷命中目标', '204': '鱼雷报警',\n"
                "        '205': '发现目标', '206': '丢失目标', '207': '确认目标',\n"
                "        '253': '发射声抗器材', '300': '布放水雷', '351': '目标被摧毁', '354': '启动防御决策',\n"
                "    }\n"
                "    high = event_type in (200, 201, 204, 351, 354, 355)\n"
                "    return {'category': cats.get(str(classify), '其他'), 'eventName': names.get(str(event_type), '事件' + str(event_type)), 'highRisk': high}"
            ),
            "解码 RT_SIMU_EVENT 的 classify（0-5）与 KeyEventMsgTypeEnum 事件码，识别鱼雷/战损高危事件。",
        ),
        (
            "simu_replay_record_type",
            "回放显示类型派生",
            "source_type: str | None, owner_type: str | None",
            "str",
            {"source_type": "csvrun", "owner_type": "class"},
            "csvrun",
            "",
            (
                "if source_type == 'csvrun':\n"
                "        return 'csvrun'\n"
                "    if source_type == 'csv':\n"
                "        return 'csv'\n"
                "    if owner_type == 'class':\n"
                "        return 'class'\n"
                "    return 'engine'"
            ),
            "严格对齐 SimulationReplayInfoController.resolveRecordType 优先级：csvrun > csv > class > engine。",
        ),
    ]


def _metric_specs() -> list[tuple[str, str, str, str, str, str, str, str]]:
    """(code, name, group, unit, formula, default_filter, desc, obj_code)"""
    return [
        ("active_simu_rooms", "运行中推演房间数", "仿真运行", "个", "COUNT(SimuRoomRuntime)", "SimuRoomRuntime.status = 1 AND SimuRoomRuntime.deleted = 0", "当前处于运行中状态（status=1）且未删除的推演房间总数。", "SimuRoomRuntime"),
        ("abnormal_simu_rooms", "异常结束推演房间数", "仿真运行", "个", "COUNT(SimuRoomRuntime)", "SimuRoomRuntime.status = 3 AND SimuRoomRuntime.deleted = 0", "异常结束状态（status=3）且未删除的推演房间数。", "SimuRoomRuntime"),
        ("total_simu_plans", "有效想定方案总数", "想定规划", "个", "COUNT(SimuPlan)", "SimuPlan.deleted = 0", "当前未逻辑删除的全部想定方案数量（含系统原生与 CSV 导入）。", "SimuPlan"),
        ("csv_copy_plans", "CSV 副本想定数", "想定规划", "个", "COUNT(SimuPlan)", "SimuPlan.copy_source_id IS NOT NULL AND SimuPlan.deleted = 0", "通过复制/按时刻切分生成的副本想定总数。", "SimuPlan"),
        ("scenario_force_count", "有效想定兵力总数", "想定规划", "个", "COUNT(SimuPlanForce)", "SimuPlanForce.deleted = 0", "全部未删除想定中配置的红蓝兵力实例总数。", "SimuPlanForce"),
        ("force_behavior_bound_count", "已绑定行为树兵力数", "行为树", "个", "COUNT(SimuPlanForce)", "SimuPlanForce.behavior_status = 1 AND SimuPlanForce.deleted = 0", "已装配行为树（behavior_status=1）的兵力数量。", "SimuPlanForce"),
        ("replay_archive_count", "回放归档记录总数", "复盘回放", "条", "COUNT(SimuReplayInfo)", "SimuReplayInfo.deleted = 0", "已登记到 SIMU_REPLAY_INFO 的有效 ES/文件回放总数。", "SimuReplayInfo"),
        ("avg_replay_duration_sec", "平均回放仿真时长", "复盘回放", "秒", "AVG(SimuReplayInfo.sim_finish_time)", "SimuReplayInfo.deleted = 0 AND SimuReplayInfo.sim_finish_time > 0", "有效回放归档记录的平均作战结束时长（秒）。", "SimuReplayInfo"),
        ("mc_published_instances", "模型中心有效实例数", "模型中心", "个", "COUNT(McModelInstance)", "McModelInstance.deleted = 0", "模型中心 v2 中处于有效状态的平台装备实例总数。", "McModelInstance"),
        ("running_teach_groups", "运行中教学分组数", "教学实训", "个", "COUNT(TeachGroup)", "TeachGroup.status = 1 AND TeachGroup.deleted = 0", "当前处于运行态（status=1）驱动战争迷雾分发的教学分组数。", "TeachGroup"),
    ]


def _param(api: str, name: str, typ: str, required: bool, default_val: str = "", rule: str = "") -> dict:
    row = {"api": api, "name": name, "type": typ, "required": required}
    if default_val:
        row["def"] = default_val
    if rule:
        row["rule"] = rule
    return row


def _action_specs() -> list[tuple[str, str, str, str, str, str, list[dict]]]:
    """(code, name, group, target_kind, endpoint_id, desc, params)"""
    return [
        (
            "ruoyi_platform_maneuver",
            "兵力平台综合机动",
            "实时兵力操控",
            "SimuRoomRuntime",
            "platform_maneuver",
            "向指定推演房间与兵力批号下发 JDControl 机动指令（航向/航速/深度至少提供一项）。",
            [
                _param("roomId", "推演房间号", "整数", True),
                _param("entityId", "兵力批号", "整数", True),
                _param("direction", "目标航向（0-359°）", "整数", False),
                _param("speed", "期望航速（节）", "整数", False),
                _param("deep", "目标深度（米）", "整数", False),
                _param("move", "转向标识（0左/1右）", "整数", False),
                _param("reason", "处置原因说明", "字符串", False),
            ],
        ),
        (
            "ruoyi_platform_turn",
            "兵力平台转向",
            "实时兵力操控",
            "SimuRoomRuntime",
            "platform_turn",
            "仅调整目标兵力航向（0-359°），保持当前航速与深度不变。",
            [
                _param("roomId", "推演房间号", "整数", True),
                _param("entityId", "兵力批号", "字符串", True),
                _param("direction", "目标航向（0-359°）", "整数", True),
                _param("move", "转向标识（0左/1右）", "整数", False),
                _param("reason", "转向原因", "字符串", False),
            ],
        ),
        (
            "ruoyi_platform_speed",
            "兵力平台变速",
            "实时兵力操控",
            "SimuRoomRuntime",
            "platform_speed",
            "仅调整目标兵力航速（节），保持当前航向与深度不变。",
            [
                _param("roomId", "推演房间号", "整数", True),
                _param("entityId", "兵力批号", "字符串", True),
                _param("speed", "期望航速（节）", "整数", True),
                _param("reason", "变速原因", "字符串", False),
            ],
        ),
        (
            "ruoyi_terminate_task",
            "终止推演房间任务",
            "推演运行控制",
            "SimuRoomRuntime",
            "simulation_terminate_task",
            "向引擎下发 RT_SIMU_CONTROL orderType=7 终止当前房间推演并触发归档。",
            [
                _param("roomId", "推演房间号", "整数", True),
                _param("reason", "终止原因", "字符串", False),
            ],
        ),
        (
            "ruoyi_route_analysis",
            "结合实时态势航线分析",
            "推演辅助决策",
            "SimuRoomRuntime",
            "route_analysis",
            "读取房间最新实时态势（或显式起点）计算至目标点的球面航程、初始航向与预计耗时，不向引擎发控。",
            [
                _param("roomId", "推演房间号", "整数", False),
                _param("entityId", "兵力批号", "字符串", False),
                _param("startLon", "起点经度", "数值", False),
                _param("startLat", "起点纬度", "数值", False),
                _param("endLon", "终点经度", "数值", True),
                _param("endLat", "终点纬度", "数值", True),
                _param("speed", "巡航航速（节）", "数值", False, "12"),
                _param("reason", "分析说明", "字符串", False),
            ],
        ),
        (
            "ruoyi_simu_control",
            "仿真推演运行控制",
            "推演运行控制",
            "SimuRoomRuntime",
            "simulation_control",
            "统一下发仿真房间控制指令：1初始化 / 2开始 / 3暂停 / 5减速 / 6加速 / 7终止 / 8重做 / 9清除。",
            [
                _param("roomId", "推演房间号", "整数", True),
                _param("orderType", "控制指令码", "整数", True),
                _param("speed", "推演倍速", "数值", False),
                _param("reason", "操作说明", "字符串", False),
            ],
        ),
        (
            "ruoyi_plan_launch",
            "实例化并启动想定推演",
            "想定编排控制",
            "SimuPlan",
            "plan_launch",
            "调用 SimulationPlanService.savePlanHistory 固化想定快照并生成推演实例。",
            [
                _param("scenarioId", "想定方案编号", "字符串", True),
                _param("name", "本次推演名称", "字符串", True),
                _param("replayStartOffsetSec", "CSV起点偏移秒", "整数", False),
                _param("reason", "启动说明", "字符串", False),
            ],
        ),
        (
            "ruoyi_plan_copy",
            "复制想定方案（支持时刻切分）",
            "想定编排控制",
            "SimuPlan",
            "plan_copy",
            "整链深拷贝想定、兵力与科目区域；对 CSV 想定可按指定秒数提取该时刻真实位姿。",
            [
                _param("planId", "源想定编号", "字符串", True),
                _param("name", "副本名称", "字符串", False),
                _param("replayStartOffsetSec", "CSV切分时刻秒", "数值", False),
                _param("reason", "复制说明", "字符串", False),
            ],
        ),
        (
            "ruoyi_replay_start",
            "启动 ES 归档回放",
            "复盘回放控制",
            "SimuReplayInfo",
            "replay_start",
            "按回放记录编号启动 ES 归档回放会话，支持倍速、红蓝迷雾视角与班组多会话隔离。",
            [
                _param("replayId", "回放记录编号", "字符串", True),
                _param("roomId", "回放房间号", "整数", False),
                _param("speed", "回放倍速", "数值", False, "1"),
                _param("observerCamp", "观察阵营（1红/2蓝）", "整数", False),
                _param("multiSession", "开启多会话隔离", "布尔", False),
                _param("reason", "启动原因", "字符串", False),
            ],
        ),
        (
            "ruoyi_replay_control",
            "控制回放播放状态",
            "复盘回放控制",
            "SimuReplayInfo",
            "replay_control",
            "控制运行中的回放会话（pause/resume/speed/seek/seekRatio/seekTime/fastForward/rewind/stop）。",
            [
                _param("roomId", "回放房间号", "整数", True, rule="参数.roomId > 0"),
                _param("cmd", "控制命令", "枚举", True, rule="pause / resume / speed / seek / seekRatio / seekTime / fastForward / rewind / stop"),
                _param("value", "命令参数值", "数值", False),
                _param("sessionId", "多会话编号", "字符串", False),
                _param("reason", "操作说明", "字符串", False),
            ],
        ),
        (
            "ruoyi_teach_group_state",
            "切换教学分组运行状态",
            "教学实训控制",
            "TeachGroup",
            "teaching_group_state",
            "将教学分组置为 running（自动把同班其他运行组置为等待）或 waiting，并刷新战争迷雾缓存。",
            [
                _param("groupId", "教学分组编号", "整数", True, rule="参数.groupId > 0"),
                _param("state", "目标状态（running/waiting）", "枚举", True, rule="running / waiting"),
                _param("operator", "操作教员标识", "字符串", False),
                _param("reason", "操作说明", "字符串", False),
            ],
        ),
        (
            "ruoyi_teach_force_bind",
            "教学分组兵力绑定或解绑",
            "教学实训控制",
            "TeachGroup",
            "teaching_force_bind",
            "在教学分组内为学员绑定或解绑指定想定的兵力（单兵力独占校验，同步失效战争迷雾缓存）。",
            [
                _param("operation", "操作类型（bind/unbind）", "枚举", True, rule="bind / unbind"),
                _param("groupId", "教学分组编号", "整数", False, rule="参数.groupId > 0"),
                _param("userId", "学员用户编号", "整数", False),
                _param("planId", "想定方案编号", "字符串", False),
                _param("entityId", "兵力实体批号", "字符串", False),
                _param("forceName", "兵力名称", "字符串", False),
                _param("bindId", "解绑记录主键", "整数", False),
                _param("operator", "操作教员标识", "字符串", False),
                _param("reason", "操作说明", "字符串", False),
            ],
        ),
        (
            "ruoyi_launch_weapon",
            "武器与载荷通用发控",
            "实时兵力操控",
            "SimuRoomRuntime",
            "platform_launch_weapon",
            "向指定房间内兵力平台下发 LaunchControlInfo 发控指令，支持指定被攻击目标批号 dstEntityId 与武器/载荷型号编码 modelId。",
            [
                _param("roomId", "推演房间号", "整数", True),
                _param("entityId", "发射平台批号", "字符串", True),
                _param("dstEntityId", "目标兵力批号（无目标填0）", "整数", False, "0"),
                _param("modelId", "武器/载荷模型编码", "整数", True),
                _param("autoLaunch", "是否自动发射", "布尔", False),
                _param("extend", "扩展控制字", "整数", False),
                _param("simuTime", "仿真时间", "整数", False),
                _param("reason", "发控决策说明", "字符串", False),
            ],
        ),
        (
            "ruoyi_batch_control",
            "多兵力批量协同操控",
            "实时兵力操控",
            "SimuRoomRuntime",
            "platform_batch_control",
            "在同一推演房间内同时对多个兵力平台下发机动/转向/变速/武器发控指令（commandsJson 数组），逐兵力返回独立回执。commandsJson 每项必填 entityId 与 action：同时改航向/航速/高深必须用 action='maneuver'（传 direction/speed/deep）；action='turn' 仅改 direction（不支持 speed）；action='speed' 仅改 speed；action='launch_weapon' 传 modelId 与可选 dstEntityId。",
            [
                _param("roomId", "推演房间号", "整数", True),
                _param(
                    "commandsJson",
                    "多兵力指令数组JSON（maneuver同调航向航速；turn仅航向；speed仅航速）",
                    "文本",
                    True,
                ),
                _param("reason", "协同操控战术意图", "字符串", False),
            ],
        ),
        (
            "ruoyi_plan_compose",
            "组合创建想定并挂载现成兵力装备",
            "想定编排控制",
            "SimuPlan",
            "plan_compose_create",
            "依据自然语言文案推理出的想定结构，在单事务内创建想定并挂载模型中心现成平台实例（modelInstanceId）、装备（equipmentIds）与行为树模板（btTemplateId），可选直接实例化推演。",
            [
                _param("exerciseId", "归属演习编号（可选）", "字符串", False),
                _param("exerciseName", "新建演习名称（可选）", "字符串", False),
                _param("scenarioName", "想定方案名称", "字符串", True),
                _param("description", "想定背景与文案描述", "文本", False),
                _param("simulationDuration", "仿真时长（秒）", "整数", False, "3600"),
                _param("type", "仿真模式（1实时/2大样本）", "整数", False, "1"),
                _param("envModelId", "环境模型编号", "整数", False, "101"),
                _param("classId", "关联教学班组编号", "整数", False),
                _param("groupId", "关联教学分组编号", "整数", False),
                _param("forcesJson", "兵力部署数组JSON", "文本", True),
                _param("autoLaunch", "创建后是否立即实例化推演", "布尔", False),
                _param("reason", "生成依据说明", "字符串", False),
            ],
        ),
    ]


def _event_specs() -> list[tuple[str, str, str, str, str, str, list[dict]]]:
    """(code, name, obj_kind, dedup_key, dedup_window, desc, payload)"""
    return [
        (
            "SimuRoomAssigned",
            "推演房间已分配",
            "SimuRoomRuntime",
            "room_assign_key",
            "1 小时",
            "由 RuoYi 监听 RT_ASSIGN_SCENARIO_RESP 上报，标志引擎已为推演实例分配房间号并开启 sim-{roomId} 态势写入。",
            [
                {"api": "room_assign_key", "name": "分配去重键", "type": "字符串", "required": True, "desc": "房间分配幂等去重键（planHistoryId:roomId）", "sample": "PH-2026-001:88001"},
                {"api": "room_id", "name": "引擎房间号", "type": "整数", "required": True, "desc": "引擎分配的推演房间号，对应 ES 索引 sim-{room_id}", "sample": "88001"},
                {"api": "plan_history_id", "name": "推演实例编号", "type": "字符串", "required": True, "desc": "关联 SIMU_PLAN_HISTORY.ID（reqUUID）", "sample": "PH-2026-001"},
                {"api": "simu_type", "name": "仿真类型", "type": "字符串", "required": True, "desc": "real=实时推演 / dyb=大样本推演", "sample": "real"},
            ],
        ),
        (
            "SimuTacticalEvent",
            "仿真战术事件",
            "SimuRoomRuntime",
            "tactical_event_key",
            "1 小时",
            "由 RuoYi 监听 RT_SIMU_EVENT（过滤 classify=6 噪音）上报的武器发控、机动、通信、探测与交战事件。",
            [
                {"api": "tactical_event_key", "name": "事件去重键", "type": "字符串", "required": True, "desc": "战术事件去重键（roomId:stepMs:eventType:entityId）", "sample": "88001:1425000:200:1001"},
                {"api": "room_id", "name": "引擎房间号", "type": "整数", "required": True, "desc": "事件所属推演房间号", "sample": "88001"},
                {"api": "classify", "name": "事件分类码", "type": "整数", "required": True, "desc": "0初始化/1武器发控/2机动/3通信/4探测/5交战", "sample": "1"},
                {"api": "event_type", "name": "事件类型码", "type": "整数", "required": True, "desc": "KeyEventMsgTypeEnum（200发射鱼雷/204鱼雷报警/205发现目标/351摧毁等）", "sample": "204"},
                {"api": "entity_id", "name": "发起兵力批号", "type": "字符串", "required": False, "desc": "触发该战术事件的兵力实体批号", "sample": "1001"},
                {"api": "target_entity_id", "name": "目标兵力批号", "type": "字符串", "required": False, "desc": "被探测或被攻击的目标兵力批号", "sample": "2001"},
                {"api": "step_ms", "name": "作战步长毫秒", "type": "整数", "required": True, "desc": "事件发生时的仿真相对步长（ms）", "sample": "1425000"},
                {"api": "log_level", "name": "事件等级", "type": "整数", "required": False, "desc": "1信息/2警告/3严重", "sample": "3"},
                {"api": "description", "name": "事件描述", "type": "字符串", "required": False, "desc": "引擎或沙盘生成的战术事件可读摘要", "sample": "172号052D驱逐舰对2001号潜艇发射鱼-7反潜鱼雷"},
            ],
        ),
        (
            "SimuRunFinished",
            "推演结束结算",
            "SimuRoomRuntime",
            "run_finish_key",
            "24 小时",
            "由 RuoYi 监听 RT_DECUTION_CALC_RESULT 上报的推演结束结算结果与 end_type（0-11）。",
            [
                {"api": "run_finish_key", "name": "结束去重键", "type": "字符串", "required": True, "desc": "结算事件唯一去重键（roomId:simuSeq）", "sample": "88004:0"},
                {"api": "room_id", "name": "引擎房间号", "type": "整数", "required": True, "desc": "已结束推演房间号", "sample": "88004"},
                {"api": "end_type", "name": "结束类型码", "type": "整数", "required": True, "desc": "1正常/2对抗失败/3对抗胜利/4超时/>=5异常错误", "sample": "2"},
                {"api": "step_count", "name": "结束总步长", "type": "整数", "required": True, "desc": "推演结束时的总仿真步长（ms）", "sample": "720000"},
                {"api": "simu_seq", "name": "大样本序号", "type": "整数", "required": False, "desc": "大样本推演第 N 轮序号，实时推演为 0", "sample": "0"},
                {"api": "req_uuid", "name": "推演实例请求号", "type": "字符串", "required": False, "desc": "关联 SIMU_PLAN_HISTORY.ID", "sample": "PH-2026-004"},
                {"api": "entity_index_count", "name": "评估指标条目数", "type": "整数", "required": False, "desc": "结算上报的兵力效能评估指标条数", "sample": "12"},
            ],
        ),
        (
            "SimuTrackDetected",
            "迷雾目标情报发现",
            "SimuRoomRuntime",
            "track_dedup_key",
            "10 分钟",
            "由 RuoYi 监听 RG_SIMU_PLATFROM_TRACK 并按 (roomId, side, entityId) 节流后上报的战争迷雾新发现目标情报。",
            [
                {"api": "track_dedup_key", "name": "情报去重键", "type": "字符串", "required": True, "desc": "节流窗口去重键（roomId:side:entityId:bucket）", "sample": "88001:red:2001:142"},
                {"api": "room_id", "name": "引擎房间号", "type": "整数", "required": True, "desc": "所属推演房间号", "sample": "88001"},
                {"api": "platform_side", "name": "发现方阵营", "type": "字符串", "required": True, "desc": "发现目标的一方阵营（red / blue）", "sample": "red"},
                {"api": "entity_id", "name": "目标实体批号", "type": "字符串", "required": True, "desc": "被发现的敌方目标实体批号", "sample": "2001"},
                {"api": "sim_time_ms", "name": "作战时间毫秒", "type": "整数", "required": True, "desc": "发现目标时刻的仿真步长（ms）", "sample": "1425000"},
                {"api": "lon", "name": "目标经度", "type": "小数", "required": False, "desc": "探测到的目标估算经度（°）", "sample": "114.78"},
                {"api": "lat", "name": "目标纬度", "type": "小数", "required": False, "desc": "探测到的目标估算纬度（°）", "sample": "16.45"},
            ],
        ),
        (
            "SimuReplayReady",
            "推演回放归档就绪",
            "SimuReplayInfo",
            "replay_ready_key",
            "24 小时",
            "由 RuoYi 监听 RG_SCENARIO_REPLAY_INFO 上报的 ES 归档回放就绪事件。",
            [
                {"api": "replay_ready_key", "name": "回放去重键", "type": "字符串", "required": True, "desc": "归档就绪唯一去重键（replayId:roomId）", "sample": "RPL-2026-001:88003"},
                {"api": "room_id", "name": "引擎房间号", "type": "整数", "required": True, "desc": "对应回放索引 sim-{room_id}", "sample": "88003"},
                {"api": "replay_data_count", "name": "归档帧总数", "type": "整数", "required": True, "desc": "ES 索引中可回放的有效帧总数", "sample": "18420"},
                {"api": "sim_finish_time", "name": "仿真结束秒", "type": "小数", "required": False, "desc": "本次推演回放总时长（秒）", "sample": "2880.0"},
                {"api": "scenario_name", "name": "想定名称", "type": "字符串", "required": False, "desc": "关联想定方案名称", "sample": "南海双舰协同搜潜想定-第1轮完成"},
            ],
        ),
        (
            "SimuRoomHeartbeatStale",
            "推演房间心跳失联",
            "SimuRoomRuntime",
            "stale_room_key",
            "10 分钟",
            "运行中推演房间（status=1）超过 30 秒未收到引擎态势帧上报时发出的异常失联事件，驱动自动研判与审批终止。",
            [
                {"api": "stale_room_key", "name": "失联去重键", "type": "字符串", "required": True, "desc": "失联事件去重键（roomId:window）", "sample": "88002:2026112918"},
                {"api": "room_id", "name": "引擎房间号", "type": "整数", "required": True, "desc": "失联的推演房间号", "sample": "88002"},
                {"api": "plan_history_id", "name": "推演实例编号", "type": "字符串", "required": True, "desc": "关联推演实例编号", "sample": "PH-2026-002"},
                {"api": "last_step_ms", "name": "最后上报步长", "type": "整数", "required": True, "desc": "失联前最后一次收到的仿真步长（ms）", "sample": "620000"},
                {"api": "stale_seconds", "name": "已失联秒数", "type": "整数", "required": True, "desc": "距离最后心跳已过去的秒数（>=30 判定失联）", "sample": "45"},
                {"api": "scenario_name", "name": "想定名称", "type": "字符串", "required": False, "desc": "关联想定名称", "sample": "深海声道伏击对抗想定-失联演练"},
            ],
        ),
        (
            "SimuPlanComposed",
            "想定组合创建完成",
            "SimuPlan",
            "plan_compose_key",
            "1 小时",
            "通过自然语言文案调用 ruoyi_plan_compose 事务化创建想定并挂载现成平台实例与装备后触发的里程碑事件。",
            [
                {"api": "plan_compose_key", "name": "想定创建去重键", "type": "字符串", "required": True, "desc": "创建去重键（planId）", "sample": "PL-2026-099"},
                {"api": "plan_id", "name": "新想定编号", "type": "字符串", "required": True, "desc": "新落库的 SIMU_PLAN.ID", "sample": "PL-2026-099"},
                {"api": "exercise_id", "name": "归属演习编号", "type": "字符串", "required": False, "desc": "挂载或新建的 SIMU_EXERCISE.ID", "sample": "EX-2026-001"},
                {"api": "scenario_name", "name": "想定方案名称", "type": "字符串", "required": True, "desc": "新创建的想定名称", "sample": "南海联合反潜演练想定"},
                {"api": "force_count", "name": "部署兵力数量", "type": "整数", "required": True, "desc": "本次挂载到想定的红蓝兵力总数", "sample": "3"},
                {"api": "auto_launched", "name": "是否已自动启动", "type": "布尔", "required": True, "desc": "是否在创建后立即实例化并发起推演", "sample": "true"},
                {"api": "room_id", "name": "启动房间号", "type": "整数", "required": False, "desc": "若 auto_launched=true 则为新分配房间号", "sample": "88007"},
            ],
        ),
        (
            "SimuBatchControlDispatched",
            "多兵力协同指令回执",
            "SimuRoomRuntime",
            "batch_dispatch_key",
            "10 分钟",
            "调用 ruoyi_batch_control 在同一房间对多个兵力并发下发指令后生成的汇总回执事件，便于部分失败告警与对账。",
            [
                {"api": "batch_dispatch_key", "name": "批量派发去重键", "type": "字符串", "required": True, "desc": "批量派发幂等键", "sample": "batch-88001-20261129-01"},
                {"api": "room_id", "name": "引擎房间号", "type": "整数", "required": True, "desc": "所属推演房间号", "sample": "88001"},
                {"api": "total_count", "name": "总指令数", "type": "整数", "required": True, "desc": "本次协同下发的总兵力指令数", "sample": "3"},
                {"api": "succeeded_count", "name": "成功指令数", "type": "整数", "required": True, "desc": "成功送达引擎的兵力指令数", "sample": "2"},
                {"api": "failed_count", "name": "失败指令数", "type": "整数", "required": True, "desc": "校验失败或送达失败的指令数（>0 触发告警）", "sample": "1"},
                {"api": "reason", "name": "协同战术意图", "type": "字符串", "required": False, "desc": "本次多兵力协同操控的任务描述", "sample": "红方双舰向东合围并释放声呐浮标"},
            ],
        ),
        (
            "TeachGroupStateChanged",
            "教学分组运行态切换",
            "TeachGroup",
            "teach_state_key",
            "10 分钟",
            "教员或助手切换教学分组运行/等待状态并刷新红蓝战争迷雾缓存后触发的状态事件。",
            [
                {"api": "teach_state_key", "name": "状态切换去重键", "type": "字符串", "required": True, "desc": "切换去重键（groupId:newStatus:ts）", "sample": "201:running:1795943400"},
                {"api": "group_id", "name": "教学分组编号", "type": "整数", "required": True, "desc": "TEACH_GROUP.ID", "sample": "201"},
                {"api": "class_id", "name": "教学班组编号", "type": "整数", "required": False, "desc": "所属 TEACH_CLASS.ID", "sample": "101"},
                {"api": "new_status", "name": "目标运行态", "type": "字符串", "required": True, "desc": "running（运行中）或 waiting（等待中）", "sample": "running"},
                {"api": "operator", "name": "操作教员", "type": "字符串", "required": False, "desc": "触发状态切换的操作员标识", "sample": "admin"},
                {"api": "reason", "name": "切换原因", "type": "字符串", "required": False, "desc": "教学分组切换说明", "sample": "开启一班红蓝对抗A组迷雾推演"},
            ],
        ),
    ]


def build_package(dm_schema: str = DEFAULT_DM_SCHEMA, output_path: Path | None = None) -> dict:
    raw_nodes: dict[str, dict] = {}

    # 1. Objects (17)
    for code, name, group, table, pk, desc, properties in _object_specs():
        draft = {
            "name": name,
            "api": code,
            "group": group,
            "domain": "仿真推演",
            "desc": desc,
            "pk": pk,
            "properties": properties,
        }
        prop_map = {p["api"]: p for p in properties}
        severity, note = object_structure(draft, prop_map)
        if severity == "阻断":
            raise ValueError(f"Object {code} failed readiness check: {note}")
        read_props = sorted(p["api"] for p in properties)
        requirement = {
            "kind": "dataBinding",
            "object": code,
            "mode": "external",
            "primaryKey": pk,
            "schema": dm_schema.lower(),
            "table": table.lower(),
            "readProperties": read_props,
            "writeProperties": [],
        }
        raw_nodes[f"object/{code}"] = {
            "target": "object",
            "id": code,
            "version": "v1",
            "draft": draft,
            "dependsOn": [],
            "requirements": [requirement],
        }
        _requirement(raw_nodes[f"object/{code}"])

    # 2. Relations (24 relational links; dynamic ES pointers RoomHasEsArchive / ReplayHasEsArchive bound per target datasource)
    for code, name, src, dst, card, from_prop, to_prop, reverse, desc in _relation_specs():
        raw_nodes[f"relation/{code}"] = {
            "target": "relation",
            "id": code,
            "version": "v1",
            "draft": {
                "name": name,
                "api": code,
                "from": src,
                "to": dst,
                "card": card,
                "fromProp": from_prop,
                "toProp": to_prop,
                "reverse": reverse,
                "nullable": True,
                "desc": desc,
            },
            "dependsOn": [],
            "requirements": [],
        }

    # 3. Dictionaries (5)
    for code, name, desc, rows in _dictionary_specs():
        raw_nodes[f"dictionary/{code}"] = {
            "target": "dictionary",
            "id": code,
            "version": "v1",
            "draft": {
                "name": name,
                "api": code,
                "group": "仿真枚举",
                "kind": "码表",
                "desc": desc,
                "values": [
                    {"key": k, "code": c, "name": label, "status": "启用"}
                    for k, c, label in rows
                ],
            },
            "dependsOn": [],
            "requirements": [],
        }

    # 4. Local Functions (5) — execute offline against platform sandbox runtime!
    for name, title, args_sig, ret_sig, sample_in, expected_out, prefix, body, desc in _function_specs():
        code_src = f"{prefix}def {name}({args_sig}) -> {ret_sig}:\n    {body}\n"
        actual_out = run_local_function(code_src, name, sample_in, 5, strict_types=True)
        if actual_out != expected_out:
            raise AssertionError(
                f"Function {name} sample output mismatch: got {actual_out!r}, expected {expected_out!r}"
            )
        raw_nodes[f"function/{name}"] = {
            "target": "function",
            "id": name,
            "version": "v1",
            "draft": {
                "name": name,
                "title": title,
                "desc": desc,
                "timeoutS": 5,
                "runtimeMode": "local",
                "code": code_src,
                "sampleIn": sample_in,
                "sampleOut": expected_out,
                "outputDescription": desc,
            },
            "dependsOn": [],
            "requirements": [],
        }

    # 5. Metrics (10)
    for code, name, group, unit, formula, default_filter, desc, _obj in _metric_specs():
        raw_nodes[f"metric/{code}"] = {
            "target": "metric",
            "id": code,
            "version": "v1",
            "draft": {
                "name": name,
                "api": code,
                "group": group,
                "unit": unit,
                "formula": formula,
                "defaultFilter": default_filter,
                "desc": desc,
                "timeField": "",
                "dims": [],
            },
            "dependsOn": [],
            "requirements": [],
        }

    # 6. External HTTP Actions (15)
    for code, name, group, target_kind, endpoint_id, desc, params in _action_specs():
        is_force_control = group == "实时兵力操控"
        is_auto_route = code == "ruoyi_route_analysis"
        is_auto_action = is_force_control or is_auto_route
        action_conds: list[dict[str, str]] = []
        if target_kind == "SimuRoomRuntime" and code != "ruoyi_route_analysis":
            action_conds.append({
                "kind": "上下文对象",
                "name": "推演房间必须处于运行中",
                "expr": "上下文对象.status == 1 and 上下文对象.deleted == 0",
                "fail": "仅允许对处于运行中（status=1）且未删除的推演房间下发实时操控或终止指令",
            })
        elif target_kind == "SimuPlan" and code != "ruoyi_plan_compose":
            action_conds.append({
                "kind": "上下文对象",
                "name": "想定方案未逻辑删除",
                "expr": "上下文对象.deleted == 0",
                "fail": "目标想定方案已删除，禁止启动或复制",
            })
        elif target_kind == "SimuReplayInfo":
            action_conds.append({
                "kind": "上下文对象",
                "name": "回放记录未逻辑删除",
                "expr": "上下文对象.deleted == 0",
                "fail": "目标回放记录已删除，无法启动或控制回放",
            })
        elif target_kind == "TeachGroup":
            action_conds.append({
                "kind": "上下文对象",
                "name": "教学分组未逻辑删除",
                "expr": "上下文对象.deleted == 0",
                "fail": "目标教学分组已删除，无法切换状态或绑定兵力",
            })
        action_draft = {
            "name": name,
            "api": code,
            "group": group,
            "targetKind": target_kind,
            "desc": desc,
            "approval": "免审" if is_auto_action else "默认需确认；自动模式按目标运行时白名单执行",
            "params": params,
            "conds": action_conds,
            "edits": [],
            "effects": [],
            "config": {"sysId": EXT_SYSTEM_CODE, "httpEndpointId": endpoint_id},
            "policy": (
                {"mode": "auto", "callers": ["人", "AI", "规则", "服务账号"], "overflow": "stage"}
                if is_force_control
                else (
                    {"mode": "auto", "callers": ["人", "AI", "规则"], "limits": {"dailyCount": 500}, "overflow": "stage"}
                    if is_auto_route
                    else {"mode": "confirm", "overflow": "stage"}
                )
            ),
        }
        p_draft, p_reqs = portable("action", action_draft)
        raw_nodes[f"action/{code}"] = {
            "target": "action",
            "id": code,
            "version": "v1",
            "draft": p_draft,
            "dependsOn": [],
            "requirements": p_reqs,
        }

    # 7. External Events (9) — keep subs empty in package to avoid event<->rule cycles
    for code, name, obj_kind, dedup_key, dedup_window, desc, payload in _event_specs():
        event_draft = {
            "name": name,
            "api": code,
            "source": "外部系统",
            "sourceRef": "ruoyi-simulation",
            "objKind": obj_kind,
            "desc": desc,
            "dedupKey": dedup_key,
            "dedupWindow": dedup_window,
            "delivery": "至少一次",
            "retention": "90天",
            "ordering": "同一目标对象有序",
            "payload": payload,
            "subs": [],
        }
        p_draft, p_reqs = portable("event", event_draft)
        raw_nodes[f"event/{code}"] = {
            "target": "event",
            "id": code,
            "version": "v1",
            "draft": p_draft,
            "dependsOn": [],
            "requirements": p_reqs,
        }

    # 8. Business Conditions (3, v2 target)
    condition_specs = [
        (
            "cond_room_running",
            {
                "name": "推演房间处于运行中",
                "description": "校验目标推演房间状态为运行中（status=1）且未逻辑删除。",
                "objectType": "SimuRoomRuntime",
                "freshnessSeconds": 30,
                "enabled": True,
                "expression": {
                    "kind": "all",
                    "children": [
                        {"kind": "field", "field": "status", "op": "eq", "value": 1},
                        {"kind": "field", "field": "deleted", "op": "eq", "value": 0},
                    ],
                },
            },
        ),
        (
            "cond_plan_ready_for_teaching",
            {
                "name": "想定已绑定教学班组与分组",
                "description": "校验想定已关联有效教学班组（class_id）和分组（group_id），可开展班组推演与迷雾分发。",
                "objectType": "SimuPlan",
                "freshnessSeconds": 120,
                "enabled": True,
                "expression": {
                    "kind": "all",
                    "children": [
                        {"kind": "field", "field": "class_id", "op": "notNull"},
                        {"kind": "field", "field": "group_id", "op": "notNull"},
                        {"kind": "field", "field": "deleted", "op": "eq", "value": 0},
                    ],
                },
            },
        ),
        (
            "cond_force_has_behavior",
            {
                "name": "兵力已装配行为树",
                "description": "校验想定兵力已完成行为树绑定（behavior_status=1）且未删除。",
                "objectType": "SimuPlanForce",
                "freshnessSeconds": 300,
                "enabled": True,
                "expression": {
                    "kind": "all",
                    "children": [
                        {"kind": "field", "field": "behavior_status", "op": "eq", "value": 1},
                        {"kind": "field", "field": "deleted", "op": "eq", "value": 0},
                    ],
                },
            },
        ),
    ]
    for code, cond_draft in condition_specs:
        p_draft, p_reqs = logic_assets.portable("condition", cond_draft)
        raw_nodes[f"condition/{code}"] = {
            "target": "condition",
            "id": code,
            "version": "v1",
            "draft": p_draft,
            "dependsOn": [],
            "requirements": p_reqs,
        }

    # 9. Rules (5)
    rule_specs = [
        (
            "rule_room_abnormal_finish",
            {
                "name": "推演异常结束或本艇被击中告警",
                "objKind": "SimuRoomRuntime",
                "level": "高",
                "desc": "当 SimuRunFinished 事件上报 end_type>=5（初始化/环境/兵力错误）或 end_type=2（对抗失败）时产生高优告警。",
                "conds": [
                    {"field": "event.end_type", "op": ">=", "value": "5", "expression": "event.end_type"},
                    {"field": "event.end_type", "op": "=", "value": "2", "expression": "event.end_type"},
                ],
                "logic": "或",
                "output": "告警",
                "dedupe": "规则+对象",
                "cooldown": "10 分钟",
                "trigger": {"kind": "事件", "enabled": False, "eventId": "SimuRunFinished", "timezone": "Asia/Shanghai"},
                "autoStage": {"enabled": False, "actionTypeId": "", "mapping": [], "confirmer": None, "executionMode": "confirm"},
            },
        ),
        (
            "rule_tactical_torpedo_alarm",
            {
                "name": "战术武器发控与交战高危告警",
                "objKind": "SimuRoomRuntime",
                "level": "高",
                "desc": "当 SimuTacticalEvent 上报武器发控（classify=1）或交战（classify=5）关键事件时触发告警。",
                "conds": [
                    {"field": "event.classify", "op": "=", "value": "1", "expression": "event.classify"},
                    {"field": "event.classify", "op": "=", "value": "5", "expression": "event.classify"},
                ],
                "logic": "或",
                "output": "告警",
                "dedupe": "规则+对象",
                "cooldown": "1 分钟",
                "trigger": {"kind": "事件", "enabled": False, "eventId": "SimuTacticalEvent", "timezone": "Asia/Shanghai"},
                "autoStage": {"enabled": False, "actionTypeId": "", "mapping": [], "confirmer": None, "executionMode": "confirm"},
            },
        ),
        (
            "rule_track_enemy_detected",
            {
                "name": "战争迷雾新增目标航迹告警",
                "objKind": "SimuRoomRuntime",
                "level": "中",
                "desc": "当 SimuTrackDetected 上报红方或蓝方新发现目标情报时触发态势告警。",
                "conds": [
                    {"field": "event.platform_side", "op": "=", "value": '"red"', "expression": "event.platform_side"},
                    {"field": "event.platform_side", "op": "=", "value": '"blue"', "expression": "event.platform_side"},
                ],
                "logic": "或",
                "output": "告警",
                "dedupe": "规则+对象",
                "cooldown": "5 分钟",
                "trigger": {"kind": "事件", "enabled": False, "eventId": "SimuTrackDetected", "timezone": "Asia/Shanghai"},
                "autoStage": {"enabled": False, "actionTypeId": "", "mapping": [], "confirmer": None, "executionMode": "confirm"},
            },
        ),
        (
            "rule_force_missing_model_type",
            {
                "name": "想定兵力缺失模型编目巡检",
                "objKind": "SimuPlanForce",
                "level": "中",
                "desc": "每日巡检有效想定兵力是否缺少模型中心编目节点（config_tree_id），预防下发引擎组包失败。",
                "conds": [
                    {"field": "SimuPlanForce.deleted", "op": "=", "value": "0", "expression": "SimuPlanForce.deleted"},
                    {"field": "SimuPlanForce.valid", "op": "=", "value": "0", "expression": "SimuPlanForce.valid"},
                ],
                "logic": "且",
                "output": "告警",
                "dedupe": "规则+对象",
                "cooldown": "1 小时",
                "trigger": {
                    "kind": "定时",
                    "enabled": False,
                    "cron": "0 8 * * *",
                    "timezone": "Asia/Shanghai",
                    "catchupMinutes": 0,
                    "text": "每日 08:00 巡检无效或装配未就绪的想定兵力",
                },
                "autoStage": {"enabled": False, "actionTypeId": "", "mapping": [], "confirmer": None, "executionMode": "confirm"},
            },
        ),
        (
            "rule_replay_ready_notice",
            {
                "name": "推演回放归档就绪提醒",
                "objKind": "SimuReplayInfo",
                "level": "低",
                "desc": "当 SimuReplayReady 上报有效归档帧数大于 0 时生成可复盘提醒告警。",
                "conds": [
                    {"field": "event.replay_data_count", "op": ">", "value": "0", "expression": "event.replay_data_count"},
                ],
                "logic": "且",
                "output": "告警",
                "dedupe": "规则+对象",
                "cooldown": "10 分钟",
                "trigger": {"kind": "事件", "enabled": False, "eventId": "SimuReplayReady", "timezone": "Asia/Shanghai"},
                "autoStage": {"enabled": False, "actionTypeId": "", "mapping": [], "confirmer": None, "executionMode": "confirm"},
            },
        ),
        (
            "rule_room_heartbeat_stale",
            {
                "name": "推演房间心跳失联审批终止告警",
                "objKind": "SimuRoomRuntime",
                "level": "高",
                "desc": "当 SimuRoomHeartbeatStale 上报运行中房间失联秒数 >= 30 秒时触发高优告警，驱动导演台审批终止。",
                "conds": [
                    {"field": "event.stale_seconds", "op": ">=", "value": "30", "expression": "event.stale_seconds"},
                ],
                "logic": "且",
                "output": "告警",
                "dedupe": "规则+对象",
                "cooldown": "10 分钟",
                "trigger": {"kind": "事件", "enabled": False, "eventId": "SimuRoomHeartbeatStale", "timezone": "Asia/Shanghai"},
                "autoStage": {"enabled": False, "actionTypeId": "", "mapping": [], "confirmer": None, "executionMode": "confirm"},
            },
        ),
        (
            "rule_batch_control_partial_fail",
            {
                "name": "多兵力协同操控部分失败对账告警",
                "objKind": "SimuRoomRuntime",
                "level": "高",
                "desc": "当 SimuBatchControlDispatched 上报 failed_count > 0 时触发高优告警，提醒逐兵力核查回执并定向重派。",
                "conds": [
                    {"field": "event.failed_count", "op": ">", "value": "0", "expression": "event.failed_count"},
                ],
                "logic": "且",
                "output": "告警",
                "dedupe": "规则+对象",
                "cooldown": "5 分钟",
                "trigger": {"kind": "事件", "enabled": False, "eventId": "SimuBatchControlDispatched", "timezone": "Asia/Shanghai"},
                "autoStage": {"enabled": False, "actionTypeId": "", "mapping": [], "confirmer": None, "executionMode": "confirm"},
            },
        ),
        (
            "rule_room_assigned_notice",
            {
                "name": "新推演房间上线态势接入提醒",
                "objKind": "SimuRoomRuntime",
                "level": "低",
                "desc": "当 SimuRoomAssigned 上报引擎分配有效房间号时发出提醒，标志 ES 索引 sim-{room_id} 可开始实时态势探索。",
                "conds": [
                    {"field": "event.room_id", "op": ">", "value": "0", "expression": "event.room_id"},
                ],
                "logic": "且",
                "output": "告警",
                "dedupe": "规则+对象",
                "cooldown": "10 分钟",
                "trigger": {"kind": "事件", "enabled": False, "eventId": "SimuRoomAssigned", "timezone": "Asia/Shanghai"},
                "autoStage": {"enabled": False, "actionTypeId": "", "mapping": [], "confirmer": None, "executionMode": "confirm"},
            },
        ),
        (
            "rule_plan_composed_launch_remind",
            {
                "name": "文案新建想定待启动审批提醒",
                "objKind": "SimuPlan",
                "level": "中",
                "desc": "当 SimuPlanComposed 完成文案想定创建且尚未自动启动时，提醒复核并启动推演。",
                "conds": [
                    {"field": "event.force_count", "op": ">=", "value": "1", "expression": "event.force_count"},
                    {"field": "event.auto_launched", "op": "=", "value": "false", "expression": "event.auto_launched"},
                ],
                "logic": "且",
                "output": "告警",
                "dedupe": "规则+对象",
                "cooldown": "10 分钟",
                "trigger": {"kind": "事件", "enabled": False, "eventId": "SimuPlanComposed", "timezone": "Asia/Shanghai"},
                "autoStage": {"enabled": False, "actionTypeId": "", "mapping": [], "confirmer": None, "executionMode": "confirm"},
            },
        ),
        (
            "rule_force_missing_bt",
            {
                "name": "有效想定兵力未绑定行为树巡检",
                "objKind": "SimuPlanForce",
                "level": "中",
                "desc": "每 6 小时巡检未删除且有效的想定兵力是否尚未装配行为树（behavior_status=0）。",
                "conds": [
                    {"field": "SimuPlanForce.deleted", "op": "=", "value": "0", "expression": "SimuPlanForce.deleted"},
                    {"field": "SimuPlanForce.valid", "op": "=", "value": "1", "expression": "SimuPlanForce.valid"},
                    {"field": "SimuPlanForce.behavior_status", "op": "=", "value": "0", "expression": "SimuPlanForce.behavior_status"},
                ],
                "logic": "且",
                "output": "告警",
                "dedupe": "规则+对象",
                "cooldown": "6 小时",
                "trigger": {
                    "kind": "定时",
                    "enabled": False,
                    "cron": "0 */6 * * *",
                    "timezone": "Asia/Shanghai",
                    "catchupMinutes": 0,
                    "text": "每 6 小时巡检未绑定行为树的有效兵力",
                },
                "autoStage": {"enabled": False, "actionTypeId": "", "mapping": [], "confirmer": None, "executionMode": "confirm"},
            },
        ),
        (
            "rule_abnormal_room_daily_patrol",
            {
                "name": "异常结束推演房间复盘巡检",
                "objKind": "SimuRoomRuntime",
                "level": "高",
                "desc": "每日 09:00 巡检处于异常结束状态（status=3）且未删除的推演房间，督促导演台排查异常。",
                "conds": [
                    {"field": "SimuRoomRuntime.deleted", "op": "=", "value": "0", "expression": "SimuRoomRuntime.deleted"},
                    {"field": "SimuRoomRuntime.status", "op": "=", "value": "3", "expression": "SimuRoomRuntime.status"},
                ],
                "logic": "且",
                "output": "告警",
                "dedupe": "规则+对象",
                "cooldown": "24 小时",
                "trigger": {
                    "kind": "定时",
                    "enabled": False,
                    "cron": "0 9 * * *",
                    "timezone": "Asia/Shanghai",
                    "catchupMinutes": 0,
                    "text": "每日 09:00 巡检异常结束推演房间",
                },
                "autoStage": {"enabled": False, "actionTypeId": "", "mapping": [], "confirmer": None, "executionMode": "confirm"},
            },
        ),
    ]
    for code, rule_draft in rule_specs:
        compiled = compile_conditions(rule_draft["conds"], rule_draft["logic"])
        rule_draft["condition"] = compiled
        ast.parse(compiled.replace(" AND ", " and ").replace(" OR ", " or "), mode="eval")
        p_draft, p_reqs = portable("rule", rule_draft)
        raw_nodes[f"rule/{code}"] = {
            "target": "rule",
            "id": code,
            "version": "v1",
            "draft": p_draft,
            "dependsOn": [],
            "requirements": p_reqs,
        }

    # 10. Knowledge Glossary (4)
    knowledge_specs = [
        (
            "term_simu_camp_fog",
            "红蓝阵营与战争迷雾隔离口径",
            "口径说明",
            "RuoYi 仿真采用 camp=1（红方）/ camp=2（蓝方）标识兵力阵营；教学场景以 TEACH_GROUP.STATUS=1 的运行组和 TEACH_FORCE_BIND 决定学员所属阵营，实时态势与 RG_SIMU_PLATFROM_TRACK 情报按教员全量、学员同阵营可见进行隔离。",
            "",
            ["战争迷雾", "红蓝方隔离", "班组视角"],
            [{"kind": "object-type", "id": "TeachForceBind"}, {"kind": "object-type", "id": "SimuPlanForce"}],
        ),
        (
            "term_csv_shadow_offset",
            "CSV 导入想定、影子兵力与起点偏移口径",
            "业务规则",
            "biz_type='import' 表示外部 CSV 轨迹导入的想定与推演；SIMU_PLAN_MODEL.IS_SHADOW=1 表示按 CSV 轨迹推送的影子兵力；按回放时刻切分副本时写入 REPLAY_START_OFFSET（秒），发起推演时自动继承并对齐回放时间轴（source_type='csvrun'）。",
            "",
            ["影子兵力", "副本切分", "csvrun"],
            [{"kind": "object-type", "id": "SimuPlan"}, {"kind": "object-type", "id": "SimuReplayInfo"}],
        ),
        (
            "term_es_room_archive",
            "ES 推演过程帧动态索引接入约定",
            "口径说明",
            "每场推演在 Elasticsearch 8.19 中独立建索引 sim-{roomId}（dynamic=strict，8 个顶层字段 + payload enabled=false），覆盖 6 类核心回放帧与 9 类扩展帧。本体平台通过达梦主表管理房间与回放元数据，通过 EXT-RUOYI 只读连接器按 roomId 按需查询过程帧与抽稀轨迹。",
            "",
            ["sim-roomId", "ES回放归档", "过程帧"],
            [{"kind": "object-type", "id": "SimuRoomRuntime"}, {"kind": "object-type", "id": "SimuReplayInfo"}],
        ),
        (
            "term_modelcenter_v2_schema",
            "模型中心 v2 编目树与版本化 Schema 约束",
            "术语",
            "模型中心 v2（MC_*）以 MC_MODEL_TYPE 为唯一分类编目树，MC_TYPE_SCHEMA 版本只增不改（同类型至多一个 published），MC_FIELD_DEF 定义参数中文名与单位，视景资源池 MC_MODEL_ASSET 与装备池 MC_EQUIPMENT（含 PARAMS）为全局共享池，在 MC_MODEL_INSTANCE（含 PROPS 与 BINDINGS）交汇绑定。",
            "",
            ["模型中心", "编目树", "Schema版本", "装备参数", "装备实例"],
            [{"kind": "object-type", "id": "McModelType"}, {"kind": "object-type", "id": "McModelInstance"}, {"kind": "object-type", "id": "McEquipment"}, {"kind": "object-type", "id": "McFieldDef"}],
        ),
        (
            "term_scenario_compose_guide",
            "文案生成想定与现成兵力装备组装规范",
            "业务规则",
            "当用户用自然语言描述想创建一场推演想定，必须先查询 McModelInstance、McEquipment、McFieldDef、BtTreeTemplate 与 SimuExercise 获取真实 ID，严禁编造 ID。随后调用 ruoyi_plan_compose，将 forcesJson 组织为 JSON 数组字符串，每条含 camp(1红/2蓝)、modelInstanceId(现成平台实例ID)、equipmentIds(可选追加装备ID数组，实例原有 BINDINGS 会自动继承)、lon、lat、alt(水面0/潜艇负深/航空正高)、angle(0-359)、speed(节)、name、btTemplateId(可选)；若要求立即运行则置 autoLaunch=true。",
            "",
            ["文案生成想定", "创建想定", "兵力编成", "forcesJson"],
            [{"kind": "object-type", "id": "SimuPlan"}, {"kind": "object-type", "id": "McModelInstance"}, {"kind": "object-type", "id": "McEquipment"}],
        ),
        (
            "term_multi_force_es_exploration",
            "推演态势 ES 探索与多兵力协同操控闭环规范",
            "业务规则",
            "操控推演完成目标时：1) 先查 SimuRoomRuntime 选定运行中房间 room_id 及关联 SimuPlanForce 兵力批号 entity_id；2) 经动态 ES 索引指针（sim-{roomId}）或 fetch_connector（EXT-RUOYI 的实时态势/ES过程帧/抽稀轨迹接口）持续探索世界状态（platform_info 实体位姿、event_info 战术事件、platform_track 目标情报、target_data 探测数据）；3) 单兵力操控调用 ruoyi_platform_maneuver / ruoyi_platform_turn / ruoyi_platform_speed / ruoyi_launch_weapon，同时操控多个兵力调用 ruoyi_batch_control（commandsJson 数组每项含 entityId/action 与对应参数：同时转向变速必须用 action='maneuver'，action='turn' 仅改航向，action='speed' 仅改航速，action='launch_weapon' 传 modelId）；4) 下发后再次观测 ES/实时态势，循环迭代直至完成既定目标。",
            "",
            ["多兵力操控", "ES探索", "协同作战", "commandsJson"],
            [{"kind": "object-type", "id": "SimuRoomRuntime"}, {"kind": "object-type", "id": "SimuPlanForce"}],
        ),
    ]
    for code, name, ktype, definition, calc, synonyms, applies in knowledge_specs:
        raw_nodes[f"knowledge/{code}"] = {
            "target": "knowledge",
            "id": code,
            "version": "v1",
            "draft": {
                "name": name,
                "type": ktype,
                "definition": definition,
                "calc": calc,
                "synonyms": synonyms,
                "period": "长期有效",
                "applies": applies,
            },
            "dependsOn": [],
            "requirements": [],
        }

    # 11. Automation Workflow (1, v2 target)
    flow_draft = {
        "name": "推演异常研判与人工审批终止流程",
        "api": "flow_tactical_alert_response",
        "enabled": True,
        "definition": {
            "inputs": [
                {"api": "roomRecordId", "name": "房间登记主键", "type": "string", "required": True},
                {"api": "roomId", "name": "引擎房间号", "type": "integer", "required": True},
                {"api": "endType", "name": "结束类型码", "type": "integer", "required": True},
                {"api": "reason", "name": "处置原因", "type": "string", "required": False},
            ],
            "steps": [
                {
                    "id": "decode_end",
                    "name": "解码推演结束原因",
                    "kind": "function",
                    "target": "simu_end_type_label",
                    "version": "v1",
                    "params": {"end_type": {"source": "input", "path": "endType"}},
                    "next": "check_abnormal",
                },
                {
                    "id": "check_abnormal",
                    "name": "判定是否异常或危急",
                    "kind": "branch",
                    "condition": {
                        "left": {"source": "step", "path": "decode_end.output.abnormal"},
                        "op": "eq",
                        "right": {"source": "literal", "value": True},
                    },
                    "next": "approve_terminate",
                    "otherwise": "__end__",
                },
                {
                    "id": "approve_terminate",
                    "name": "导演台指挥员审批",
                    "kind": "approval",
                    "approval": {"assigneeId": "target-approver", "timeoutSeconds": 300},
                    "next": "exec_terminate",
                },
                {
                    "id": "exec_terminate",
                    "name": "执行推演房间终止动作",
                    "kind": "action",
                    "target": "ruoyi_terminate_task",
                    "version": "v1",
                    "objectId": {"source": "input", "path": "roomRecordId"},
                    "params": {
                        "roomId": {"source": "input", "path": "roomId"},
                        "reason": {"source": "input", "path": "reason"},
                    },
                    "next": "__end__",
                },
            ],
            "failure": "stop",
            "validitySeconds": 3600,
        },
        "objectParameters": [],
    }
    p_flow_draft, p_flow_reqs = logic_assets.portable("automation", flow_draft)
    raw_nodes["automation/flow_tactical_alert_response"] = {
        "target": "automation",
        "id": "flow_tactical_alert_response",
        "version": "v1",
        "draft": p_flow_draft,
        "dependsOn": [],
        "requirements": p_flow_reqs,
    }

    # Split into Core Package (<=100 nodes) + Extension Package (additional relations/events/rules)
    # so every generated manifest strictly obeys the platform's 1..100 node package contract.
    ext_keys = {
        "relation/ExerciseHasHistories",
        "relation/RoomHasReplays",
        "relation/ForceBindsEquipment",
        "relation/ModelTypeParentOf",
        "event/SimuRoomHeartbeatStale",
        "event/SimuPlanComposed",
        "event/SimuBatchControlDispatched",
        "event/TeachGroupStateChanged",
        "rule/rule_room_heartbeat_stale",
        "rule/rule_batch_control_partial_fail",
        "rule/rule_room_assigned_notice",
        "rule/rule_plan_composed_launch_remind",
        "rule/rule_force_missing_bt",
        "rule/rule_abnormal_room_daily_patrol",
    }

    ext_anchors = {
        "object/SimuExercise",
        "object/SimuPlan",
        "object/SimuPlanForce",
        "object/SimuPlanHistory",
        "object/SimuRoomRuntime",
        "object/SimuReplayInfo",
        "object/McModelType",
        "object/McEquipment",
        "object/TeachGroup",
        "event/SimuRoomAssigned",
    }

    def _finalize(pkg_name: str, nodes_subset: dict[str, dict]) -> tuple[dict, list[str]]:
        copied = {k: json.loads(json.dumps(v)) for k, v in nodes_subset.items()}
        aliases: dict[tuple[str, str], set[str]] = {}
        for key, node in copied.items():
            for alias in (node["id"], node["draft"].get("api"), node["draft"].get("name")):
                if alias:
                    aliases.setdefault((node["target"], alias), set()).add(key)
        for key, node in copied.items():
            deps = references(node["target"], node["draft"], aliases, application=True) - {key}
            node["dependsOn"] = sorted(deps)
        pkg = {
            "format": "rengu.definition-package.v2",
            "name": pkg_name,
            "roots": sorted(copied.keys()),
            "nodes": copied,
        }
        pkg["digest"] = manifest_digest(pkg)
        order = validate_manifest(pkg)
        return pkg, order

    core_nodes = {k: v for k, v in raw_nodes.items() if k not in ext_keys}
    ext_nodes = {k: v for k, v in raw_nodes.items() if k in (ext_keys | ext_anchors)}

    manifest, install_order = _finalize("RuoYi 仿真管理系统全链路本体交付包", core_nodes)
    ext_manifest, ext_order = _finalize("RuoYi 仿真管理系统关系事件规则扩展包", ext_nodes)

    # Also verify reference adapter config template and HTTP endpoints against platform validators
    example_cfg_path = ROOT / "docs" / "ai" / "ruoyi-integration-config.example.json"
    if example_cfg_path.exists():
        example_cfg = json.loads(example_cfg_path.read_text(encoding="utf-8"))
        sample_adapter = next(iter(example_cfg["renguBackendEnv"]["RENGU_INTEGRATION_ADAPTERS"].values()))
        AdapterConfig.model_validate(sample_adapter)
    provision_mod_path = ROOT / "scripts"
    if str(provision_mod_path) not in sys.path:
        sys.path.insert(0, str(provision_mod_path))
    import provision_ruoyi_ontology  # noqa: E402

    endpoints_payload = provision_ruoyi_ontology.build_http_endpoints()
    validated_eps = HttpEndpointsIn.model_validate({"version": 1, "endpoints": endpoints_payload})
    ep_by_id = {ep.id: ep for ep in validated_eps.endpoints}
    for action_code, ep_id, _label, _path, _params in provision_ruoyi_ontology.ACTION_ENDPOINT_SPECS:
        action_node = core_nodes[f"action/{action_code}"]
        action_param_set = {p["api"] for p in action_node["draft"]["params"]}
        validate_endpoint_params(ep_by_id[ep_id].http_mapping, action_param_set)

    target_file = output_path or (ROOT / "docs" / "ruoyi-simulation-ontology-package.v2.json")
    target_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ext_file = target_file.with_name("ruoyi-simulation-ontology-extension.v2.json")
    ext_file.write_text(json.dumps(ext_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for label, subset, order, pkg, path in (
        ("Core v2 package", core_nodes, install_order, manifest, target_file),
        ("Extension v2 package", ext_nodes, ext_order, ext_manifest, ext_file),
    ):
        counts: dict[str, int] = {}
        for node in subset.values():
            counts[node["target"]] = counts.get(node["target"], 0) + 1
        summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        print(f"Validated {label} ({len(order)} nodes): {summary}")
        print(f"  Digest: {pkg['digest']}")
        print(f"  Written: {path}")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dm-schema", default=DEFAULT_DM_SCHEMA, help="Dameng schema name (default: HYHJ_TY_DT_JC)")
    parser.add_argument("--output", type=Path, default=None, help="Output package JSON path")
    args = parser.parse_args()
    build_package(dm_schema=args.dm_schema, output_path=args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
