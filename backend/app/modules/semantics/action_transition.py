"""Read formal state changes from published action mappings and lifecycle contracts."""

from copy import deepcopy
from types import SimpleNamespace

from sqlalchemy import DateTime

from app.common.object_identity import property_column
from app.core.errors import AppError
from app.modules.dynamic import lifecycle_contract, lifecycle_runtime
from app.modules.governance.policy import enforce
from app.modules.integration import action_edits
from app.modules.semantics import contracts, engine
from app.modules.static.lineage import identity


def _unmodelled(operation, reason, **details):
    return {"operation": operation, "reason": reason, **details}


def _source_value(source, params):
    if not isinstance(source, dict) or set(source) not in ({"value"}, {"param"}):
        raise ValueError("动态计算效果须以实际运行和重新读取为准")
    if "value" in source:
        value = source["value"]
    else:
        if not isinstance(source["param"], str) or source["param"] not in params:
            raise ValueError("效果引用的实际参数不存在")
        value = params[source["param"]]
    if not lifecycle_contract.scalar(value):
        raise ValueError("状态效果需要明确的JSON标量")
    return value


async def _effect(session, user, obj, governed, object_id, field, value, source, *, origin):
    await enforce(session, user, [identity("property", obj.code, field)], "execute", unmasked=True)
    props = [prop for prop in obj.properties if prop.api_name == field]
    prop = props[0] if len(props) == 1 else None
    column = property_column(prop, governed) if prop is not None else None
    if (
        prop is None
        or column is None
        or prop.is_pk
        or prop.is_sensitive
        or prop.visibility == "hidden"
        or prop.transform
    ):
        raise ValueError("效果属性没有可独立读取的公开映射")
    writable = action_edits.writable_columns(obj, governed)
    if column.name not in writable:
        raise ValueError("效果属性不在当前执行服务的可写范围内")
    if value is not None and isinstance(column.type, DateTime):
        raise ValueError("时间戳效果须统一源端与展示时区后核验，当前以原运行回执为准")
    for other in obj.properties:
        if other is prop:
            continue
        other_column = property_column(other, governed)
        if other_column is not None and other_column.name == column.name:
            raise ValueError("多个公开属性共享物理列，须统一别名状态后推演效果")
    # Validate through the same physical type contract as the actual business edit.
    converted = action_edits.column_value(column, value)
    normalized = lifecycle_runtime.plain(converted)
    if not lifecycle_contract.scalar(normalized):
        normalized = value
    return {
        "objectType": obj.code,
        "objectId": str(object_id),
        "field": field,
        "value": normalized,
        "source": deepcopy(source),
        "origin": origin,
        "dataType": prop.data_type,
    }


async def _lifecycle(session, user, action, obj, governed, object_id, assignments, params):
    plan = deepcopy(await lifecycle_runtime.lifecycle_plan(session, obj))
    if not plan or plan["field"] not in assignments:
        return None, set(), []
    field = plan["field"]
    target = assignments[field]
    transitions, selected_definitions, reads, unknown = [], [], {field}, []
    for transition in plan["transitions"]:
        if (
            transition["to"] != target
            or transition["trigger"] != "动作"
            or transition.get("actionId") != action["id"]
        ):
            continue
        selected_definitions.append(
            {
                key: transition.get(key)
                for key in ("id", "from", "to", "trigger", "actionId", "guard", "effect")
            }
        )
        try:
            guard = lifecycle_contract.contract(transition.get("guard"), "guard")
            if isinstance(guard, dict):
                reference = guard["condition"]
                condition = await contracts.resolve(
                    session, reference["id"], reference["version"], obj.code, user=user
                )
                plan.setdefault("conditionDefinitions", {})[f"{reference['id']}:{reference['version']}"] = (
                    condition
                )
            else:
                children = [{"kind": "field", **item} for item in guard]
                for child in children:
                    child["value"] = child.pop("value", None)
                condition = {"kind": "all", "children": children} if children else None
            reads.update(engine.fields(condition) if condition else ())
            effects = []
            for name, source in lifecycle_contract.contract(transition.get("effect"), "effect").items():
                value = _source_value(source, params)
                effects.append(
                    await _effect(
                        session, user, obj, governed, object_id, name, value, source, origin="lifecycle"
                    )
                )
            transitions.append(
                {
                    "id": transition["id"],
                    "from": transition["from"],
                    "to": transition["to"],
                    "guard": condition,
                    "effects": effects,
                }
            )
        except (ValueError, AppError) as error:
            unknown.append(
                _unmodelled(
                    "lifecycle",
                    getattr(error, "message", str(error)),
                    objectType=obj.code,
                    objectId=str(object_id),
                    transition=transition["id"],
                )
            )
    # Original versioned machine remains the authority for selecting the current transition.
    executable = {
        "field": field,
        "version": plan.get("version"),
        "states": [],
        "transitions": selected_definitions,
        "conditionDefinitions": plan.get("conditionDefinitions", {}),
    }
    return (
        {
            "objectType": obj.code,
            "objectId": str(object_id),
            "field": field,
            "version": plan.get("version"),
            "transitions": transitions,
            "plan": executable,
        },
        reads,
        unknown,
    )


async def extract_action(session, user, action, call, *, planning=False, step_id="preview", reserve_read=None):
    """Extract definitions only. The caller still checks current applicability and reads real state."""
    preconditions, effects, lifecycles, unknown, reads, writes = [], [], [], [], {}, {}
    run = SimpleNamespace(obj_kind=call.object_type, obj_id=call.object_id)
    computed_params, function_versions, creations, invalid = set(), [], [], []
    if planning:
        from app.modules.semantics.function_preview import parameters
        call = call.model_copy(update={"params": await parameters(session, user, action, call.params, function_versions)})
    for parameter in action.get("params", []):
        raw = parameter.get("def")
        if isinstance(raw, str) and raw.lstrip().startswith("{"):
            try:
                if "function" in action_edits.mapping_json(raw):
                    if not planning:
                        computed_params.add(parameter["api"])
            except AppError:
                computed_params.add(parameter["api"])
    for criterion in action.get("conds", []):
        try:
            reference = contracts.reference(criterion.get("expr"))
            if reference:
                node = await contracts.resolve(session, *reference, call.object_type, user=user)
                preconditions.append(
                    {
                        "kind": "condition",
                        "id": reference[0],
                        "version": reference[1],
                        "objectType": call.object_type,
                        "objectId": call.object_id,
                        "expression": node,
                    }
                )
                reads.setdefault((call.object_type, call.object_id), set()).update(engine.fields(node))
            else:
                unknown.append(
                    _unmodelled(
                        "precondition",
                        "此提交条件使用原检查器求值，尚无可投影的状态模型",
                        name=criterion.get("name"),
                    )
                )
        except (ValueError, AppError) as error:
            unknown.append(
                _unmodelled("precondition", getattr(error, "message", str(error)), name=criterion.get("name"))
            )
    grouped = {}
    for index, edit in enumerate((action.get("writeback") or {}).get("edits", [])):
        if edit.get("op") != "修改":
            if planning and edit.get("op") in ("新建", "关联"):
                try:
                    from app.modules.semantics.planning_edits import extended_edit
                    extended = await extended_edit(session, user, action, call, edit, step_id, index, function_versions, reserve_read)
                    if any(c["objectType"] == new["objectType"] for c in creations for new in extended["creations"]):
                        invalid.append({"code": "PLAN_CREATION_IDENTITY_CONFLICT", "message": "同一动作重复新建同类型对象会与原执行服务的唯一身份规则冲突"})
                    creations.extend(extended["creations"])
                    effects.extend(extended["effects"])
                    if extended["restricted"]:
                        unknown.append(_unmodelled("authorization", "新建或关联后的行权限须由原事务核验"))
                    if extended.get("bound"):
                        obj, governed, subject_id = extended["bound"]
                        target = grouped.setdefault((obj.code, subject_id), {"obj": obj, "governed": governed, "assignments": {}})
                        target["assignments"].update({e["field"]: e["value"] for e in extended["effects"]})
                    for code, subject_id, fields in extended["reads"]:
                        reads.setdefault((code, subject_id), set()).update(fields)
                    for effect in extended["effects"]:
                        writes.setdefault((effect["objectType"], effect["objectId"]), set()).add(effect["field"])
                except (ValueError, AppError) as error:
                    if isinstance(error, AppError) and error.code in ("QA_TASK_BUDGET_EXHAUSTED", "QA_TASK_LEASE_LOST"):
                        raise
                    unknown.append(_unmodelled(edit.get("op"), getattr(error, "message", str(error))))
                continue
            unknown.append(_unmodelled(edit.get("op"), "此效果没有可独立读取的字段等值投影"))
            continue
        try:
            spec = action_edits.mapping_json(edit.get("field"))
            if "values" in spec and set(spec) - {"target", "values", "lockVersion"}:
                raise ValueError("编辑映射含未支持的字段")
            if "lockVersion" in spec:
                raise ValueError("效果含乐观锁版本，须由原动作检查当前版本并核验实际结果")
            obj, governed = await action_edits.object_binding(session, edit.get("obj"))
            await action_edits.object_operation(session, user, obj, action)
            if await action_edits.row_filter(user, obj.code) is not None:
                unknown.append(_unmodelled("authorization", "编辑后的行级授权须由原事务核验"))
            if governed.source_sql and (
                governed.storage_kind == "mirror"
                or (governed.source_metadata or {}).get("kind") != "composition"
            ):
                raise ValueError("该来源是只读投影，不能作为本地字段写入效果")
            object_id = action_edits.mapped_target(
                edit, spec if "values" in spec else {}, run, action, obj, call.params
            )
            assignments = spec.get("values", spec)
            if not isinstance(assignments, dict) or not 1 <= len(assignments) <= 20:
                raise ValueError("属性编辑必须是非空有界映射")
            target = grouped.setdefault(
                (obj.code, str(object_id)), {"obj": obj, "governed": governed, "assignments": {}}
            )
            for field, source in assignments.items():
                try:
                    if (
                        isinstance(source, dict)
                        and isinstance(source.get("param"), str)
                        and source["param"] in computed_params
                    ):
                        raise ValueError("效果依赖动态计算参数，须以原函数及动作运行回执核验")
                    if planning:
                        from app.modules.semantics.function_preview import source_value
                        value = await source_value(session, user, source, call.params, function_versions)
                    else:
                        value = _source_value(source, call.params)
                    effect = await _effect(
                        session, user, obj, governed, object_id, field, value, source, origin="action"
                    )
                    if field in target["assignments"]:
                        raise ValueError("同一动作重复写入同一属性，无法投影唯一效果")
                    target["assignments"][field] = effect["value"]
                    effects.append(effect)
                    reads.setdefault((obj.code, str(object_id)), set()).add(field)
                    writes.setdefault((obj.code, str(object_id)), set()).add(field)
                except (ValueError, AppError) as error:
                    unknown.append(
                        _unmodelled(
                            "effect",
                            getattr(error, "message", str(error)),
                            objectType=obj.code,
                            objectId=str(object_id),
                            field=field,
                        )
                    )
        except (ValueError, AppError) as error:
            unknown.append(_unmodelled(edit.get("op"), getattr(error, "message", str(error))))
    for (object_type, object_id), target in grouped.items():
        try:
            lifecycle, fields, missing = await _lifecycle(
                session,
                user,
                action,
                target["obj"],
                target["governed"],
                object_id,
                target["assignments"],
                call.params,
            )
        except AppError as error:
            unknown.append(
                _unmodelled("lifecycle", error.message, objectType=object_type, objectId=object_id)
            )
            continue
        unknown.extend(missing)
        if lifecycle:
            lifecycles.append(lifecycle)
            reads.setdefault((object_type, object_id), set()).update(fields)
            for transition in lifecycle["transitions"]:
                writes.setdefault((object_type, object_id), set()).update(
                    e["field"] for e in transition["effects"]
                )
                reads.setdefault((object_type, object_id), set()).update(
                    e["field"] for e in transition["effects"]
                )
    simulation = action.get("simulation") if planning else None
    outcomes = []
    if simulation:
        from app.modules.semantics.simulation_contract import Simulation
        simulation = Simulation.model_validate(simulation).model_dump(mode="json", by_alias=True)
        from app.modules.qa import resource_catalog
        from app.modules.semantics.service import validate_properties
        from app.modules.semantics.function_preview import source_value
        if simulation["outcomes"] and not (action.get("sysId") or (action.get("writeback") or {}).get("effects")):
            raise ValueError("情景效果需要绑定原动作的外部写入或副作用")
        metadata = await resource_catalog.definition(session, user, "objects", call.object_type)
        properties = {p["api"]: p for p in metadata["properties"]}
        for outcome in simulation["outcomes"]:
            projected = []
            for field in outcome["unknownFields"]:
                if field not in properties:
                    raise ValueError("未知情景属性没有公开的目标映射")
                await enforce(session, user, [identity("property", call.object_type, field)], "execute", unmasked=True)
                projected.append({"objectType": call.object_type, "objectId": call.object_id, "field": field,
                                  "unknown": True, "origin": "external_assumption", "dataType": properties[field]["type"]})
                reads.setdefault((call.object_type, call.object_id), set()).add(field)
                writes.setdefault((call.object_type, call.object_id), set()).add(field)
            for item in outcome["effects"]:
                field = item["field"]
                await enforce(session, user, [identity("property", call.object_type, field)], "execute", unmasked=True)
                value = await source_value(session, user, item["source"], call.params, function_versions)
                validate_properties({"kind": "field", "field": field, "value": value}, properties)
                if value is not None and properties[field]["type"] in ("int", "integer") and type(value) is not int:
                    raise ValueError("整数属性的预计效果需要明确整数")
                projected.append({"objectType": call.object_type, "objectId": call.object_id, "field": field,
                                  "value": value, "origin": "external_assumption", "dataType": properties[field]["type"]})
                reads.setdefault((call.object_type, call.object_id), set()).add(field)
                writes.setdefault((call.object_type, call.object_id), set()).add(field)
            outcomes.append({"name": outcome["name"], "result": outcome["result"], "effects": projected})
    if not outcomes:
        for effect in (action.get("writeback") or {}).get("effects", []):
            unknown.append(_unmodelled(effect.get("kind"), "副作用缺少覆盖成功、失败和未知结果的推演合同"))
        if action.get("sysId"):
            unknown.append(_unmodelled("external", "外部系统写入缺少推演合同及操作后的业务证据"))

    def scopes(items):
        return [
            {"objectType": code, "objectId": identity, "fields": sorted(fields)}
            for (code, identity), fields in sorted(items.items())
            if fields
        ]

    return {
        "schemaVersion": 1,
        "action": {"id": action["id"], "version": action.get("version")},
        "preconditions": preconditions,
        "effects": effects,
        "lifecycle": lifecycles,
        "readSet": scopes(reads),
        "writeSet": scopes(writes),
        "unmodelled": unknown,
        "invalid": invalid,
        "creations": creations,
        "simulation": simulation,
        "outcomes": outcomes,
        "externalWrite": bool(action.get("sysId")),
        "functionVersions": function_versions,
        "resolvedParams": call.params,
        "coverage": "partial" if unknown else "declared_fields" if effects or creations else "scenario_model" if outcomes else "receipt_only",
    }


async def observe_effects(session, user, model, params, *, reserve_read=None):
    """Read the declared scope once and use the existing lifecycle evaluator for current effects."""
    from app.common.condition_values import number
    from app.modules.qa import goal_reads, task_service
    from app.modules.qa.goal_acceptance import fresh
    from app.modules.qa.goal_contracts import Acceptance

    observations, expected, unknown = {}, [], list(model["unmodelled"])
    for index, scope in enumerate(model["readSet"]):
        if reserve_read and index:
            await reserve_read()
        key = scope["objectType"], scope["objectId"]
        try:
            observed = await goal_reads.objects(
                session,
                user,
                {
                    "objectType": scope["objectType"],
                    "objectIds": [scope["objectId"]],
                    "fields": scope["fields"],
                    "size": 1,
                },
            )
            spec = Acceptance(
                kind="object",
                object_type=scope["objectType"],
                object_id=scope["objectId"],
                field=scope["fields"][0],
            )
            if len(observed["rows"]) != 1 or not fresh(observed, spec, task_service.now()):
                raise ValueError("当前字段证据缺失或新鲜度无法核验")
            observations[key] = observed
        except (ValueError, AppError) as error:
            unknown.append(
                _unmodelled(
                    "observation", getattr(error, "message", str(error)), objectType=key[0], objectId=key[1]
                )
            )
    effects = list(model["effects"])
    for lifecycle in model["lifecycle"]:
        key = lifecycle["objectType"], lifecycle["objectId"]
        observed = observations.get(key)
        if observed is None:
            continue
        before = dict(observed["rows"][0])
        for field, kind in observed.get("fieldTypes", {}).items():
            if (
                field in before
                and before[field] is not None
                and kind in ("int", "integer", "decimal", "number", "float", "double")
            ):
                before[field] = number(before[field], decimal_text=True)
        after = {e["field"]: e["value"] for e in effects if (e["objectType"], e["objectId"]) == key}
        try:
            selected, derived = lifecycle_contract.evaluate_lifecycle(
                lifecycle["plan"], before, after, params=params, action_code=model["action"]["id"]
            )
            if selected:
                branch = next(t for t in lifecycle["transitions"] if t["id"] == selected["id"])
                if derived != {e["field"]: e["value"] for e in branch["effects"]}:
                    raise ValueError("生命周期效果与已建模分支不一致")
                effects.extend(branch["effects"])
        except (ValueError, AppError, StopIteration) as error:
            unknown.append(
                _unmodelled(
                    "lifecycle", getattr(error, "message", str(error)), objectType=key[0], objectId=key[1]
                )
            )
    unique = {}
    for effect in effects:
        key = effect["objectType"], effect["objectId"]
        observed = observations.get(key)
        if observed is None or effect["field"] not in observed["rows"][0]:
            continue
        identity = (*key, effect["field"])
        if identity in unique and not lifecycle_contract.same_value(
            unique[identity]["after"], effect["value"]
        ):
            unknown.append(
                _unmodelled(
                    "effect",
                    "动作与生命周期对同一属性声明了不同效果",
                    objectType=key[0],
                    objectId=key[1],
                    field=effect["field"],
                )
            )
            continue
        criterion = {
            "kind": "object",
            "objectType": key[0],
            "objectId": key[1],
            "field": effect["field"],
            "op": "eq",
            "expected": effect["value"],
        }
        Acceptance.model_validate(criterion)
        unique[identity] = {
            "criterion": criterion,
            "before": observed["rows"][0][effect["field"]],
            "after": effect["value"],
            "source": observed,
            "origin": effect["origin"],
        }
    expected.extend(unique.values())
    return expected, unknown, observations
