"""Install editable civilian definitions through existing publication and automation services."""

from uuid import uuid4

from app.common.auth import check_func
from app.core.errors import Forbidden
from app.db.dialects import get_adapter
from app.modules.qa.goal_runtime import profile

ASSET_FIELDS = [
    ("code", "设备编号", "string"),
    ("name", "设备名称", "string"),
    ("kind", "设备类别", "string"),
    ("location", "办公位置", "string"),
    ("health", "设备状况", "string"),
    ("archived", "是否归档", "boolean"),
]
TICKET_FIELDS = [
    ("code", "工单编号", "string"),
    ("asset_code", "设备编号", "string"),
    ("title", "维修事项", "string"),
    ("status", "工单状态", "string"),
    ("priority", "优先级", "string"),
    ("assignee", "维修人编号", "string"),
    ("repair_report", "维修反馈", "string"),
]


async def install(session, user):
    from app.modules.office import service as office
    from app.modules.static.router import apply_model_change
    from app.modules.static.schemas import ApplyModelIn
    from app.modules.versioning.repo import ReleaseRepo

    check_func(user, "releases", "manage")
    check_func(user, "functions", "manage")
    check_func(user, "rules", "manage")
    if user.ontology_role != "owner":
        raise Forbidden("只有空间所有者可以安装民用能力定义")
    settings = await profile(session, user)
    await get_adapter(session).xact_lock(session, "office.capability.package")
    await session.refresh(settings, with_for_update=True)
    if not settings.enabled:
        raise Forbidden("目标能力范围已停用，请核对当前配置")
    if settings.definition.get("civilianPackage"):
        return settings.definition["civilianPackage"]
    if not await office.enabled(session):
        await office.install(session, user)
    suffix = uuid4().hex[:8]
    assets, tickets = "oa_" + suffix, "ot_" + suffix

    async def publish(kind, code, name, values, properties=None):
        head = await ReleaseRepo(session).latest()
        sections = [
            {"section": "def", "rows": [{"key": k, "op": "add", "after": v} for k, v in values.items()]}
        ]
        if properties:
            sections.append(
                {
                    "section": "properties",
                    "rows": [
                        {
                            "key": key,
                            "op": "add",
                            "after": {
                                "api": key,
                                "name": label,
                                "type": type_,
                                "group": "办公业务",
                                "source": key,
                                "pk": key == "code",
                                "title": key in ("name", "title"),
                                "dim": key in ("kind", "health", "status", "priority"),
                                "searchable": type_ == "string",
                                "filterable": True,
                                "sortable": True,
                                "listVisible": True,
                                "desc": "设备状况：unknown尚未确认、normal正常、fault故障"
                                if key == "health"
                                else "",
                            },
                        }
                        for key, label, type_ in properties
                    ],
                }
            )
        return await apply_model_change(
            ApplyModelIn.model_validate(
                {
                    "target": {"kind": kind, "id": code, "isNew": True, "name": name},
                    "sections": sections,
                    "title": name,
                    "note": "安装可编辑的民用业务能力定义",
                    "lockVersion": head.id if head else 0,
                }
            ),
            session,
            user,
        )

    for code, name, kind, fields in (
        (assets, "办公资产", "assets", ASSET_FIELDS),
        (tickets, "维修工单", "tickets", TICKET_FIELDS),
    ):
        await publish(
            "object",
            code,
            name,
            {
                "name": name,
                "api": code,
                "group": "办公资产",
                "domain": "办公设备管理",
                "desc": "读取本空间办公应用的实际业务记录；人工反馈仍由办公业务入口提交。",
                "table": "office_business_" + kind,
                "source": "办公业务服务",
                "pk": "code",
            },
            fields,
        )
    asset_relation = "L-OFFICE-" + suffix
    await publish("link", asset_relation, "工单所属设备", {
        "name": "工单所属设备", "api": "office_ticket_asset_" + suffix,
        "from": tickets, "to": assets, "fromProp": "asset_code", "toProp": "code",
        "card": "N : 1", "nullable": False, "reverse": "设备维修工单",
        "desc": "每条办公维修工单按设备编号关联其所属资产。",
    })
    settings.definition = {**settings.definition, "nativeObjects": {"assets": assets, "tickets": tickets}}
    await session.flush()
    from app.common.sql_guard import _invalidate_bound

    _invalidate_bound(session, user.ontology_id)
    metrics = {}
    for key, name, formula in (
        (
            "faults",
            "办公设备故障数量",
            f"COUNT({assets}.code) WHERE {assets}.health = 'fault' AND {assets}.archived = false",
        ),
        (
            "missing_locations",
            "办公资产位置缺失数量",
            f"COUNT({assets}.code) WHERE {assets}.location = '' AND {assets}.archived = false",
        ),
    ):
        code = "M-" + suffix + "-" + key
        await publish(
            "metric",
            code,
            name,
            {
                "name": name,
                "api": "office_" + suffix + "_" + key,
                "group": "办公管理",
                "unit": "台",
                "formula": formula,
                "desc": "实时读取当前办公台账，不代表实物状态自动检测。",
                "dims": [],
            },
        )
        metrics[key] = code
    from app.modules.functions.schemas import CreateIn
    from app.modules.functions.service import save as save_function

    function = await save_function(
        session,
        user,
        CreateIn.model_validate(
            {
                "name": "office_assessment_" + suffix,
                "title": "办公台账异常评估",
                "desc": "纯计算：依据故障数量与位置缺失数量生成待处理项，结果不是人工维修或实物盘点证明。",
                "code": "def office_assessment_"
                + suffix
                + "(fault_count: int, missing_locations: int) -> dict:\n"
                "    if fault_count < 0 or missing_locations < 0:\n"
                "        return {'validInput': False, 'reason': '数量不能为负数'}\n"
                "    return {'repairRequired': fault_count > 0, 'inventoryRequired': missing_locations > 0, "
                "'pendingCount': fault_count + missing_locations}\n",
                "sampleIn": {"fault_count": 1, "missing_locations": 0},
                "sampleOut": {"repairRequired": True, "inventoryRequired": False, "pendingCount": 1},
            }
        ),
    )
    from app.modules.functions.service import detail

    fn = await detail(session, function["id"])
    from app.modules.automation.plan import Plan
    from app.modules.automation.service import save as save_flow

    flow_code = "AF-OFFICE-" + suffix
    await save_flow(
        session,
        user,
        flow_code,
        "办公异常核查流程",
        True,
        Plan.model_validate(
            {
                "inputs": [
                    {"api": "fault_count", "name": "故障设备数量", "type": "integer"},
                    {"api": "missing_locations", "name": "位置缺失数量", "type": "integer"},
                ],
                "steps": [
                    {
                        "id": "assess",
                        "name": "计算办公异常待办",
                        "kind": "function",
                        "target": fn["id"],
                        "version": fn["version"],
                        "params": {
                            "fault_count": {"source": "input", "path": "fault_count"},
                            "missing_locations": {"source": "input", "path": "missing_locations"},
                        },
                    },
                    {
                        "id": "route",
                        "name": "按实际异常决定是否需要处理",
                        "kind": "branch",
                        "condition": {
                            "left": {"source": "step", "path": "assess.output.pendingCount"},
                            "op": "gt",
                            "right": {"source": "literal", "value": 0},
                        },
                        "next": "__end__",
                        "otherwise": "__end__",
                    },
                ],
            }
        ),
    )
    from app.modules.interfaces.schemas import ObjectInterfaceCreate, SharedPropertyCreate
    from app.modules.interfaces.service import save_interface, save_shared_property

    shares = []
    for api, label, type_ in (ASSET_FIELDS[0], ASSET_FIELDS[1], ASSET_FIELDS[3], ASSET_FIELDS[4]):
        shared = "sp_" + suffix + "_" + api
        await save_shared_property(session, user, SharedPropertyCreate(id=shared, name=label, type=type_))
        shares.append((api, shared))
    interface = "if_office_" + suffix
    await save_interface(
        session,
        user,
        ObjectInterfaceCreate.model_validate(
            {
                "id": interface,
                "name": "可盘点办公资产",
                "description": "统一设备编号、名称、位置与状况；按当前对象授权读取。",
                "properties": [{"propertyId": code, "required": True} for _, code in shares],
                "implementations": [
                    {"objectType": assets, "mapping": {shared: api for api, shared in shares}}
                ],
            }
        ),
    )
    item_function = await save_function(
        session,
        user,
        CreateIn.model_validate(
            {
                "name": "inventory_record_" + suffix,
                "title": "资产台账位置核对",
                "desc": "输入已授权对象接口的一条真实记录及位置共享属性编号；"
                "核对位置是否填写，不代表实物已经清点。",
                "code": "def inventory_record_"
                + suffix
                + "(record: dict, location_key: str) -> dict:\n"
                "    value = record['values'][location_key]\n"
                "    return {'assetId': record['id'], 'objectType': record['objectType'], "
                "'locationRecorded': value != None and value != ''}\n",
            }
        ),
    )
    item_fn = await detail(session, item_function["id"])
    child_code, inventory_flow = "AF-ASSET-" + suffix, "AF-INVENTORY-" + suffix
    inputs = [
        {"api": "record", "name": "资产接口记录", "type": "object"},
        {"api": "location_key", "name": "位置共享属性", "type": "string"},
    ]
    await save_flow(
        session,
        user,
        child_code,
        "资产台账单项核对",
        True,
        Plan.model_validate(
            {
                "inputs": inputs,
                "steps": [
                    {
                        "id": "check",
                        "name": "核对位置登记",
                        "kind": "function",
                        "target": item_fn["id"],
                        "version": item_fn["version"],
                        "params": {
                            key: {"source": "input", "path": key} for key in ("record", "location_key")
                        },
                    }
                ],
            }
        ),
    )
    await save_flow(
        session,
        user,
        inventory_flow,
        "资产盘点台账核查流程",
        True,
        Plan.model_validate(
            {
                "inputs": [
                    {"api": "records", "name": "本次已读取资产记录", "type": "array"},
                    {"api": "location_key", "name": "位置共享属性", "type": "string"},
                ],
                "steps": [
                    {
                        "id": "assets",
                        "name": "逐项核对台账位置",
                        "kind": "foreach",
                        "items": {"source": "input", "path": "records"},
                        "concurrency": 2,
                        "calls": [
                            {
                                "target": child_code,
                                "version": 1,
                                "inputs": {
                                    "record": {"source": "context", "path": "item"},
                                    "location_key": {"source": "input", "path": "location_key"},
                                },
                            }
                        ],
                    }
                ],
            }
        ),
    )
    async_function = None
    from app.modules.functions.remote import targets

    remote = next(
        (
            target
            for target in targets(user.ontology_id)
            if target.key == "office_cpu_jobs" and target.mode == "remote_job"
        ),
        None,
    )
    if remote:
        async_function = await save_function(
            session,
            user,
            CreateIn.model_validate(
                {
                    "name": "office_batch_" + suffix,
                    "title": "办公批量统计（异步）",
                    "desc": "把实际异常计数作为values，计算平方和乘iterations用于汇总比较；"
                    "持久纯计算，不代表实物检测或维修完成。",
                    "runtimeMode": "remote_job",
                    "timeoutS": min(5, remote.timeout_s),
                    "jobTimeoutS": min(3600, remote.job_timeout_s),
                    "remote": {"targetKey": remote.key, "revision": remote.revision},
                }
            ),
        )
    package = {
        "objects": {"assets": assets, "tickets": tickets},
        "relations": {"ticketAsset": asset_relation},
        "metrics": metrics,
        "function": fn["id"],
        "automation": flow_code,
        "interface": interface,
        "inventoryFunction": item_fn["id"],
        "inventoryAutomation": inventory_flow,
        "asyncFunction": async_function["id"] if async_function else None,
    }
    settings.definition = {
        **settings.definition,
        "civilianPackage": package,
        "automations": [*settings.definition.get("automations", []), flow_code, inventory_flow],
    }
    await office.audit(session, user, "安装办公与资产盘点能力定义", str(user.ontology_id))
    await session.flush()
    return package
