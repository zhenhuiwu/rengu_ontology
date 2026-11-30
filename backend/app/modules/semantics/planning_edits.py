"""Read existing controlled bindings and compile creation/relation edits without writes."""
from app.common.object_identity import property_column
from app.modules.integration import action_edits
from app.modules.dynamic.lifecycle_runtime import plain
from app.modules.semantics.function_preview import source_value


def default_value(column):
    import re
    if column.default is not None and column.default.is_scalar:
        value = column.default.arg
    elif column.server_default is not None:
        raw = str(column.server_default.arg).strip()
        match = re.fullmatch(r"('(?:[^']|'')*'|[+-]?[0-9]+|true|false|null)(?:\s*::\s*[a-zA-Z_][a-zA-Z0-9_ ]*)?", raw, re.I)
        if not match:
            raise ValueError("此字段默认值需要实际运行才能核验")
        literal = match[1]
        if literal.startswith("'"):
            value = literal[1:-1].replace("''", "'")
        elif literal.lower() in ("true", "false", "null"):
            value = {"true": True, "false": False, "null": None}[literal.lower()]
        else:
            value = int(literal)
    elif column.nullable:
        value = None
    else:
        raise ValueError("新建字段缺少明确的初始值")
    if value is None and not column.nullable:
        raise ValueError("新建默认值与非空字段合同冲突")
    from app.modules.dynamic.lifecycle_contract import scalar
    if not scalar(value):
        raise ValueError("默认值没有明确的标量模型")
    action_edits.column_value(column, value)
    return value


async def extended_edit(session, user, action, call, edit, step_id, index, versions, reserve_read=None):
    from app.modules.semantics.action_transition import _effect
    from types import SimpleNamespace
    run = SimpleNamespace(obj_kind=call.object_type, obj_id=call.object_id, action_type_code=action["id"], params=call.params)
    spec = action_edits.mapping_json(edit.get("field"))
    if edit["op"] == "关联":
        if set(spec) != {"from", "to"}:
            raise ValueError("关系映射需要明确from和to")
        relation, obj, governed, target, target_governed, column = await action_edits.relation_binding(session, edit["obj"])
        for endpoint in (obj, target):
            await action_edits.object_operation(session, user, endpoint, action)
        source_id = action_edits.mapped_target(edit, {"target": spec["from"]}, run, action, obj, call.params)
        target_id = action_edits.mapped_target(edit, {"target": spec["to"]}, run, action, target, call.params)
        if reserve_read:
            await reserve_read()
        await action_edits.existing_row(session, user, obj, governed, source_id, lock=False)
        if reserve_read:
            await reserve_read()
        row = await action_edits.existing_row(session, user, target, target_governed, target_id, lock=False)
        foreign = next(iter(column.foreign_keys)).column.name
        value = row[foreign]
        props = [p for p in obj.properties if (c := property_column(p, governed)) is not None and c.name == column.name]
        if len(props) != 1:
            raise ValueError("关系起点属性映射不唯一")
        effect = await _effect(session, user, obj, governed, source_id, props[0].api_name, value,
                               {"param": "relation"}, origin="relation")
        return {"effects": [effect], "creations": [], "bound": (obj, governed, str(source_id)),
                "restricted": await action_edits.row_filter(user, obj.code) is not None,
                "reads": [(obj.code, str(source_id), {props[0].api_name}),
                          (target.code, str(target_id), {relation.to_prop})]}
    if edit["op"] != "新建":
        raise ValueError("尚无此操作的状态模型")
    obj, governed = await action_edits.object_binding(session, edit["obj"])
    await action_edits.object_operation(session, user, obj, action)
    if governed.source_sql:
        raise ValueError("此来源未开放本地新建操作")
    modern = "values" in spec
    target_spec = spec.get("target") if modern else None
    has_template = bool(
        target_spec and target_spec != {"mode": "blank"} and call.object_id not in ("", action_edits.CREATE_PLACEHOLDER_ID)
    )
    template_id = None
    template = None
    if has_template:
        template_id = action_edits.mapped_target(edit, spec, run, action, obj, call.params)
        if reserve_read:
            await reserve_read()
        template = await action_edits.existing_row(session, user, obj, governed, template_id, lock=False)
    assignments = spec.get("values", spec)
    if not isinstance(assignments, dict) or not 1 <= len(assignments) <= 20:
        raise ValueError("新建属性映射必须为有界非空映射")
    from hashlib import sha256
    temporary_id = "SIM-" + sha256(f"{step_id}:{index}".encode()).hexdigest()[:24]
    explicit_values = {}
    resolved_items: list[tuple[str, object, object, object]] = []
    for field, source in assignments.items():
        value = await source_value(session, user, source, call.params, versions)
        prop = next((p for p in obj.properties if p.api_name == field), None)
        if prop is None or property_column(prop, governed) is None:
            raise ValueError("新建属性没有唯一的已发布映射")
        col = property_column(prop, governed)
        converted = action_edits.column_value(col, value)
        explicit_values[col.name] = converted
        if prop.is_pk or prop.api_name == obj.pk_property:
            temporary_id = str(converted)
        resolved_items.append((field, source, value, prop))
    complete = {**action_edits.creation_values(obj, governed, template, temporary_id, explicit_values=explicit_values), **explicit_values}
    effects = []
    for field, source, value, prop in resolved_items:
        if prop.is_pk or prop.api_name == obj.pk_property:
            effects.append({
                "objectType": obj.code,
                "objectId": str(temporary_id),
                "field": field,
                "value": plain(explicit_values[property_column(prop, governed).name]),
                "source": source,
                "origin": "create",
                "dataType": prop.data_type,
            })
        else:
            effect = await _effect(session, user, obj, governed, temporary_id, field, value, source, origin="create")
            effects.append(effect)
    from app.modules.dynamic import lifecycle_runtime
    await lifecycle_runtime.retain_action_change(session, user, run, obj, governed, temporary_id,
                                                 template, complete, apply=False, create=True)
    values, kinds, reads, unknown_fields, non_null_fields = {}, {}, set(), [], []
    assigned_columns = {property_column(p, governed).name for p in obj.properties
                        if p.api_name in assignments and property_column(p, governed) is not None}
    for prop in obj.properties:
        if prop.data_type not in {"string", "enum", "text", "int", "integer", "decimal", "number", "float", "double", "bool", "boolean"}:
            continue
        column = property_column(prop, governed)
        if column is None:
            continue
        unknown = False
        if (prop.is_pk or column.name in {"id", "code"} or column.unique) and column.name not in assigned_columns:
            values[prop.api_name], unknown = None, True
        elif column.name in complete:
            declared = next((e for e in effects if e["field"] == prop.api_name), None)
            values[prop.api_name] = declared["value"] if declared else plain(complete[column.name])
        else:
            try:
                values[prop.api_name] = default_value(column)
            except ValueError:
                values[prop.api_name], unknown = None, True
        from app.modules.governance.policy import enforce
        from app.modules.static.lineage import identity as resource_identity
        from app.core.errors import AppError
        try:
            await enforce(session, user, [resource_identity("property", obj.code, prop.api_name)], "read", unmasked=True)
        except AppError as error:
            if error.status_code != 403:
                raise
            values.pop(prop.api_name, None)
            continue
        kinds[prop.api_name] = prop.data_type
        if not column.nullable:
            non_null_fields.append(prop.api_name)
        if unknown:
            unknown_fields.append(prop.api_name)
        if not unknown and column.name not in assigned_columns and column.name in complete:
            reads.add(prop.api_name)
    return {"effects": effects, "creations": [{"objectType": obj.code, "objectId": temporary_id,
            **({"templateId": str(template_id)} if template_id is not None else {}),
            "values": values, "fieldTypes": kinds, "unknownFields": unknown_fields, "nonNullFields": non_null_fields}],
            "restricted": await action_edits.row_filter(user, obj.code) is not None,
            "reads": [(obj.code, str(template_id), reads)] if template_id is not None else []}
