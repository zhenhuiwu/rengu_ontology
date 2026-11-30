"""Versioned business predicates and caller-scoped, retractable observation receipts."""

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import cast, exists, literal_column, select, text, update
from sqlalchemy.dialects.postgresql import JSONB, array

from app.common.auth import check_func
from app.core.clock import now
from app.core.errors import AppError, Conflict, NotFound
from app.modules.qa import goal_reads, resource_catalog
from app.modules.qa.goal_acceptance import fresh
from app.modules.qa.goal_contracts import Acceptance
from app.modules.semantics import engine
from app.modules.semantics.models import BusinessCondition, BusinessConditionVersion, ConditionObservation
from app.modules.semantics.schemas import Condition, Definition


async def audit(session, user, action, code):
    from app.modules.admin.repo import insert_audit

    await insert_audit(
        session, actor=f"{user.name}（{user.id}）", action=action, target=code, ip="", created_by=user.id
    )


async def ready(session):
    if "business_conditions_ready" not in session.info:
        session.info["business_conditions_ready"] = bool(
            await session.scalar(text("SELECT to_regclass('public.business_condition') IS NOT NULL"))
        )
    return session.info["business_conditions_ready"]


def public(row):
    return {
        "id": row.code,
        "name": row.name,
        "objectType": row.object_code,
        "version": row.lock_version,
        "publishedVersion": row.published_version,
        "enabled": row.enabled,
        "retired": row.retired,
        "draft": row.draft,
    }


async def row_for(session, code, *, lock=False):
    statement = select(BusinessCondition).where(BusinessCondition.code == code)
    if lock:
        statement = statement.with_for_update()
    row = await session.scalar(statement)
    if row is None:
        raise NotFound("业务条件不存在")
    return row


def version(row, expected):
    if type(expected) is not int or row.lock_version != expected:
        raise Conflict("业务条件已变化，请刷新后重试", code="VERSION_CONFLICT")


async def snapshot(session, user, code, version_number=None, *, inactive=False):
    check_func(user, "rules", "view")
    row = await row_for(session, code)
    if not inactive and (not row.enabled or row.retired):
        raise Conflict("业务条件已停用或删除", code="CONDITION_DISABLED")
    number = version_number if version_number is not None else row.published_version
    definition = await session.scalar(
        select(BusinessConditionVersion).where(
            BusinessConditionVersion.condition_id == row.id, BusinessConditionVersion.version == number
        )
    )
    if definition is None:
        raise NotFound("业务条件的已发布版本不存在")
    return definition.definition


def validate_properties(expression, properties):
    """Validate literal types against the caller's currently authorized property metadata."""
    node = Condition.model_validate(expression)
    if node.kind == "field":
        prop = properties.get(node.field)
        if prop is None:
            raise AppError("业务条件包含不可读或不存在的属性", code="CONDITION_PROPERTY", status_code=403)
        kind = prop["type"]
        numeric = kind in ("int", "integer", "float", "decimal", "number", "double")
        values = node.value if node.op in ("in", "notIn", "between") else [node.value]
        if node.op not in ("isNull", "notNull"):
            for item in values:
                if item is None:
                    continue
                if kind in ("boolean", "bool"):
                    valid = type(item) is bool
                elif numeric:
                    valid = type(item) in (int, float)
                else:
                    valid = kind in ("string", "enum", "text") and isinstance(item, str)
                if not valid:
                    raise AppError("条件值与已发布属性类型不一致", code="CONDITION_TYPE", status_code=422)
            if node.op in ("gt", "gte", "lt", "lte", "between") and not numeric:
                raise AppError("大小比较需要数值属性", code="CONDITION_TYPE", status_code=422)
            if node.op == "between" and (None in values or values[0] > values[1]):
                raise AppError("区间边界无效", code="CONDITION_TYPE", status_code=422)
    for child in node.children:
        validate_properties(child, properties)


async def validate_resources(session, user, expression, object_type):
    for node in engine.resources(expression).values():
        kind = "metrics" if node.kind == "metric" else "relations"
        code = node.metric if node.kind == "metric" else node.relation
        resource = await resource_catalog.definition(session, user, kind, code)
        if node.resource_version and node.resource_version != resource["resourceVersion"]:
            raise Conflict(
                "业务条件依赖的资源定义已变化，请重新核对并发布条件", code="CONDITION_RESOURCE_CHANGED"
            )
        if node.kind == "metric":
            from app.modules.static.metric_trial import metric_readiness

            query = node.query
            ready = await metric_readiness(
                session,
                user,
                node.metric,
                metric_version=node.metric_version,
                ver=query.get("releaseVersion"),
            )
            if not ready.get("ready"):
                raise Conflict("固定指标口径当前不可核验", code="CONDITION_METRIC_UNAVAILABLE")
        else:
            if object_type not in (resource["from"], resource["to"]):
                raise AppError("关系条件须从当前条件对象出发", code="CONDITION_TYPE", status_code=422)
            target = resource["to"] if resource["from"] == object_type else resource["from"]
            metadata = await resource_catalog.definition(session, user, "objects", target)
            properties = {
                p["api"]: p for p in metadata["properties"] if p.get("governanceMask", "none") == "none"
            }
            for field, comparison in node.match.items():
                validate_properties({"kind": "field", "field": field, **comparison}, properties)
            if node.agg_field:
                agg_prop = properties.get(node.agg_field)
                if agg_prop is None:
                    raise AppError("关系聚合字段不存在或当前不可读取", code="CONDITION_PROPERTY", status_code=403)
                if agg_prop["type"] not in ("int", "integer", "float", "decimal", "number", "double"):
                    raise AppError("关系数值聚合字段须为数值类型", code="CONDITION_TYPE", status_code=422)


async def pin_resources(session, user, definition):
    """A newly saved resource choice pins the current contract, including relationship endpoints."""
    body = Definition.model_validate(definition)

    async def visit(node):
        if node.kind in ("metric", "relation"):
            kind = "metrics" if node.kind == "metric" else "relations"
            code = node.metric if node.kind == "metric" else node.relation
            metadata = await resource_catalog.definition(session, user, kind, code)
            if node.resource_version and node.resource_version != metadata["resourceVersion"]:
                raise Conflict("所选资源已变化，请重新选择并核对条件", code="CONDITION_RESOURCE_CHANGED")
            node.resource_version = metadata["resourceVersion"]
        for child in node.children:
            await visit(child)

    await visit(body.expression)
    return body.model_dump(mode="json", by_alias=True, exclude={"expected_version"})


async def compile_definition(
    session, user, value, *, root=None, snapshots=None, trail=(), inactive_refs=False, _validated=None
):
    body = Definition.model_validate(value)
    if len(trail) > 8:
        raise AppError("业务条件依赖超过8层", code="CONDITION_INVALID", status_code=422)
    snapshots = snapshots if snapshots is not None else {}
    validated = _validated if _validated is not None else {}
    if len(snapshots) > 24:
        raise AppError("本次条件最多依赖24项定义", code="CONDITION_LIMIT", status_code=422)
    names = engine.fields(body.expression)
    for code, revision in sorted(engine.references(body.expression)):
        key = f"{code}:{revision}"
        if code == root or key in trail:
            raise AppError("业务条件不能形成循环依赖", code="CONDITION_CYCLE", status_code=422)
        if key not in validated:
            if key not in snapshots and len(snapshots) >= 24:
                raise AppError("本次条件最多依赖24项定义", code="CONDITION_LIMIT", status_code=422)
            child = snapshots.get(key)
            if child is None:
                child = await snapshot(session, user, code, revision, inactive=inactive_refs)
            if child["objectType"] != body.object_type:
                raise AppError("引用条件须针对同一对象类型", code="CONDITION_TYPE", status_code=422)
            snapshots[key] = child
            nested, _ = await compile_definition(
                session,
                user,
                child,
                root=root,
                snapshots=snapshots,
                trail=(*trail, key),
                inactive_refs=inactive_refs,
                _validated=validated,
            )
            validated[key] = nested
        names.update(validated[key])
    metadata = await resource_catalog.definition(session, user, "objects", body.object_type)
    properties = {p["api"]: p for p in metadata["properties"] if p.get("governanceMask", "none") == "none"}
    if not names <= properties.keys():
        raise AppError("业务条件包含不可读或不存在的属性", code="CONDITION_PROPERTY", status_code=403)
    validate_properties(body.expression, properties)
    await validate_resources(session, user, body.expression, body.object_type)
    resources = engine.resources(body.expression)
    for definition in snapshots.values():
        resources.update(engine.resources(definition["expression"]))
    if len(resources) > 12:
        raise AppError("业务条件最多依赖12项指标或关系读取", code="CONDITION_LIMIT", status_code=422)
    return names, metadata


async def save(session, user, value, code=None, *, key=None):
    check_func(user, "rules", "manage")
    body = Definition.model_validate(value)
    if not body.name.strip():
        raise AppError("请输入条件名称", code="CONDITION_INVALID", status_code=422)
    data = await pin_resources(session, user, body)
    created_code = "BC-" + uuid4().hex[:20]
    if code is None and key:
        from app.db.dialects import get_adapter

        created_code = "BC-" + resource_catalog.digest([user.ontology_id, user.id, key])[:24]
        await get_adapter(session).xact_lock(session, "condition.create." + created_code)
        existing = await session.scalar(
            select(BusinessCondition).where(BusinessCondition.code == created_code)
        )
        if existing:
            if existing.created_by != user.id or existing.draft != data:
                raise Conflict("原保存请求已处理且内容不同，请先核对列表", code="IDEMPOTENCY_CONFLICT")
            return public(existing)
    await compile_definition(session, user, data, root=code)
    if code:
        row = await row_for(session, code, lock=True)
        version(row, body.expected_version)
        if row.retired or row.object_code != body.object_type:
            raise Conflict("已删除条件不可修改；条件对象类型不能改变", code="CONDITION_TYPE")
        row.name, row.draft = body.name.strip(), data
    else:
        row = BusinessCondition(
            code=created_code,
            name=body.name.strip(),
            object_code=body.object_type,
            draft=data,
            created_by=user.id,
        )
        session.add(row)
    await session.flush()
    await audit(session, user, "保存业务条件草稿", row.code)
    return public(row)


async def publish(session, user, code, expected):
    check_func(user, "rules", "manage")
    row = await row_for(session, code, lock=True)
    version(row, expected)
    if row.retired:
        raise Conflict("已删除条件不能发布", code="CONDITION_DISABLED")
    await compile_definition(session, user, row.draft, root=code)
    row.published_version += 1
    row.enabled = True
    session.add(
        BusinessConditionVersion(
            condition_id=row.id,
            version=row.published_version,
            definition=row.draft,
            published_at=now(),
            published_by=user.id,
        )
    )
    await session.flush()
    await audit(session, user, "发布业务条件", row.code)
    return public(row)


async def set_enabled(session, user, code, expected, *, enabled=False, retired=False):
    check_func(user, "rules", "manage")
    row = await row_for(session, code, lock=True)
    version(row, expected)
    if row.retired:
        raise Conflict("已删除条件不能重新启用", code="CONDITION_DISABLED")
    if enabled and not row.published_version:
        raise Conflict("请先发布条件定义", code="CONDITION_UNPUBLISHED")
    await resource_catalog.definition(session, user, "objects", row.object_code)
    row.enabled, row.retired = enabled, retired
    if not enabled:
        await session.execute(
            update(ConditionObservation)
            .where(
                ConditionObservation.invalidated_at.is_(None),
                (ConditionObservation.condition_code == code)
                | cast(ConditionObservation.result["conditionCodes"], JSONB).contains([code]),
            )
            .values(invalidated_at=now(), invalidation_reason="所依赖业务条件已停用")
        )
    await session.flush()
    await audit(
        session, user, "删除业务条件" if retired else "启用业务条件" if enabled else "停用业务条件", code
    )
    return public(row)


def source_objects(sources):
    result, pending = set(), list(sources)
    while pending:
        source = pending.pop()
        if not isinstance(source, dict):
            continue
        if isinstance(source.get("objectType"), str):
            result.add(source["objectType"])
        pending.extend(source.get("dataSources", []))
    return result


async def read_resource_fact(session, user, node, object_type, object_id, freshness, *, reserve_read=None):
    """Read fixed metrics or complete declared relation ranges through existing services."""
    from app.common.condition_values import number

    criterion = Acceptance(
        kind="object",
        object_type=object_type,
        object_id=object_id,
        field="resource",
        freshness_seconds=freshness,
    )
    if node.kind == "metric":
        metadata = await resource_catalog.definition(session, user, "metrics", node.metric)
        if node.resource_version and metadata["resourceVersion"] != node.resource_version:
            raise ValueError("指标定义已变化，需要重新核对条件")
        if reserve_read:
            await reserve_read()
        observation = await goal_reads.metric(
            session,
            user,
            node.metric,
            {**node.query, "metricVersion": node.metric_version, "page": 1, "size": 2},
        )
        rows = observation.get("rows", [])
        if not fresh(observation, criterion, now()) or len(rows) != 1 or "value" not in rows[0]:
            raise ValueError("指标条件需要完整有效的唯一数值，请明确分组、筛选和时间口径")
        actual = str(number(rows[0]["value"], decimal_text=True))
        sources = observation.get("sources", [])
        dependencies = source_objects(sources)
        if not dependencies:
            raise ValueError("指标来源缺少对象依赖，无法跟踪后续变化")
        from app.modules.semantics.fact_dependencies import metric_dependencies

        return {
            "status": "observed",
            "value": actual,
            "dataType": "decimal",
            "label": metadata["name"],
            "unit": metadata.get("unit", ""),
            "scope": "当前调用身份与固定查询口径内的指标结果",
            "observedAt": observation["observedAt"],
            "sources": sources,
            "complete": True,
            "metric": node.metric,
            "metricVersion": node.metric_version,
            "query": node.query,
            "maintenanceDependencies": metric_dependencies(node.query, dependencies),
        }, dependencies
    relation = await resource_catalog.definition(session, user, "relations", node.relation)
    if node.resource_version and relation["resourceVersion"] != node.resource_version:
        raise ValueError("关系定义已变化，需要重新核对条件")
    target = relation["to"] if relation["from"] == object_type else relation["from"]
    metadata = await resource_catalog.definition(session, user, "objects", target)
    if metadata.get("rowAccess") != "all":
        raise ValueError("关系目标范围受行权限限制，无法证明完整数量或不存在关联")
    pages, matched, read_count, sources, expected_total, seen = 0, 0, 0, [], None, set()
    agg_values = []
    req_fields = list(dict.fromkeys([*node.match, *([node.agg_field] if node.agg_field else [])]))
    while pages < 10:
        pages += 1
        if reserve_read:
            await reserve_read()
            await reserve_read()
        observation = await goal_reads.relation(
            session,
            user,
            {
                "id": node.relation,
                "mode": "navigate",
                "objectType": object_type,
                "objectIds": [object_id],
                "fields": req_fields,
                "relatedPage": pages,
            },
        )
        root = observation.get("root", {})
        if len(root.get("rows", [])) != 1 or not fresh(root, criterion, now()):
            raise ValueError("关系起点缺少完整有效的唯一对象证据")
        left = relation.get("fromProp" if relation["from"] == object_type else "toProp")
        right = relation.get("toProp" if relation["from"] == object_type else "fromProp")
        join_value = root["rows"][0].get(left)
        rows, total = observation.get("rows", []), observation.get("total")
        if type(total) is not int or total < 0 or not isinstance(rows, list):
            raise ValueError("关系遍历没有完整计数证据")
        if expected_total is not None and total != expected_total:
            raise ValueError("关系分页范围在读取期间发生变化")
        expected_total = total
        if observation.get("complete") is False and not (pages > 1 or total > len(rows)):
            raise ValueError("关系结果没有证明完整范围，不能据此核验数量或不存在关联")
        if not fresh({**observation, "complete": True}, criterion, now()):
            raise ValueError("关系来源不完整、过期或实时新鲜度未知")
        for row in rows:
            primary = row.get(observation.get("primaryKey"))
            if type(primary) not in (str, int) or (type(primary).__name__, primary) in seen:
                raise ValueError("关系目标没有唯一可验证身份，不能可靠计数")
            seen.add((type(primary).__name__, primary))
            facts = {
                field: {
                    "status": "observed",
                    "value": row[field],
                    "dataType": observation.get("fieldTypes", {}).get(field),
                }
                for field in node.match
                if field in row
            }
            matches = [
                engine.evaluate({"kind": "field", "field": field, **comparison}, facts)["truth"]
                for field, comparison in node.match.items()
            ]
            if any(truth not in ("true", "false") for truth in matches):
                raise ValueError("关系目标筛选缺少可验证的属性事实")
            read_count += 1
            is_match = all(truth == "true" for truth in matches)
            matched += is_match
            if is_match and node.agg_field:
                raw_v = row.get(node.agg_field)
                if raw_v is not None:
                    agg_values.append(number(raw_v))
        sources.extend(observation.get("sources", []))
        following = observation.get("relatedNextPage", observation.get("nextPage"))
        if following is None:
            if read_count != total:
                raise ValueError("关系分页未覆盖声明的全部范围")
            if node.measure == "exists":
                final_val, final_dtype = matched > 0, "boolean"
            elif node.measure == "forall":
                final_val, final_dtype = (matched == total), "boolean"
            elif node.measure == "count":
                final_val, final_dtype = matched, "integer"
            elif node.measure == "sum":
                final_val, final_dtype = (str(sum(agg_values)) if agg_values else "0"), "decimal"
            elif node.measure in ("min", "max", "avg"):
                if not agg_values:
                    raise ValueError("关系聚合目标集合为空，无法计算极值或均值")
                if node.measure == "min":
                    computed = min(agg_values)
                elif node.measure == "max":
                    computed = max(agg_values)
                else:
                    computed = sum(agg_values) / len(agg_values)
                final_val, final_dtype = str(computed), "decimal"
            else:
                final_val, final_dtype = matched, "integer"
            dep_fields = {*node.match, *([node.agg_field] if node.agg_field else [])}
            return {
                "status": "observed",
                "value": final_val,
                "dataType": final_dtype,
                "label": relation["name"],
                "relation": node.relation,
                "measure": node.measure,
                **({"aggField": node.agg_field} if node.agg_field else {}),
                "rangeTotal": total,
                "matched": matched,
                "pages": pages,
                "match": node.match,
                "observedAt": observation["observedAt"],
                "sources": sources,
                "complete": True,
                "maintenanceDependencies": [
                    {"kind": "objects", "code": object_type, "objectId": str(object_id), "fields": [left] if left else ["*"], "selector": {}},
                    {"kind": "objects", "code": target, "objectId": "*", "fields": sorted({right, *dep_fields}) if right else ["*"],
                     "selector": {right: join_value} if right and join_value is not None else {}},
                ],
            }, {object_type, target}
        if following != pages + 1:
            raise ValueError("关系分页指针不连续，无法核验完整范围")
    raise ValueError("关系条件超过2000行核验范围，当前条件无法核验")


async def evaluate(session, user, code, revision, object_id, *, retain=True, reserve_read=None, shared_dependencies=False):
    from app.modules.qa.readonly import shared_local_reads
    from app.db.dialects import get_adapter

    definition = await snapshot(session, user, code, revision)
    object_type = definition["objectType"]
    # Scenario reads use a single repeatable snapshot and discard their observations. A caller
    # can already hold the persistent observation lock in the transaction that requested the preview.
    if session.info.get("scenario_snapshot_at") is not None and session.info.get("scenario_capture") is not None:
        retain = False
    elif shared_dependencies:
        await get_adapter(session).shared_xact_lock(session, "condition.observation.dependencies")
    else:
        await get_adapter(session).xact_lock(session, "condition.observation.dependencies")
        await get_adapter(session).xact_lock(session, f"condition.observation.{object_type}.{object_id}")
    async with shared_local_reads(session):
        definitions = {}
        names, metadata = await compile_definition(
            session, user, definition, root=code, snapshots=definitions
        )
        resources = engine.resources(definition["expression"])
        for child in definitions.values():
            resources.update(engine.resources(child["expression"]))
        if len(resources) > 12:
            raise AppError("本次业务条件最多12项指标或关系读取", code="CONDITION_LIMIT", status_code=422)
        freshness = min(
            [definition["freshnessSeconds"], *[d["freshnessSeconds"] for d in definitions.values()]]
        )
        if len(names) > 64:
            raise AppError("本次条件读取超过64个属性", code="CONDITION_LIMIT", status_code=422)
        observation = await goal_reads.objects(
            session,
            user,
            {
                "objectType": definition["objectType"],
                "objectIds": [object_id],
                "fields": sorted(names) or [metadata["primaryKey"]],
                "size": 1,
            },
        )
        at = now()
        criteria = Acceptance(
            kind="object",
            object_type=definition["objectType"],
            object_id=object_id,
            field=next(iter(names), metadata.get("primaryKey")),
            freshness_seconds=freshness,
        )
        usable = fresh(observation, criteria, at) and len(observation.get("rows", [])) == 1
        values = observation["rows"][0] if usable else {}
        labels = {p["api"]: p.get("name", p["api"]) for p in metadata["properties"]}
        facts = {
            name: {
                "status": "observed",
                "value": values[name],
                "objectType": definition["objectType"],
                "label": labels[name],
                "dataType": observation.get("fieldTypes", {}).get(name),
                "objectId": object_id,
                "field": name,
                "observedAt": observation.get("observedAt"),
                "sources": observation.get("sources", []),
                "complete": observation.get("complete"),
            }
            if name in values
            else {"status": "unknown", "label": labels[name], "reason": "对象属性缺失或当前证据不完整、过期"}
            for name in names
        }
        global_dependencies, sources = set(), list(observation.get("sources", []))
        for key, node in resources.items():
            try:
                if not usable:
                    raise ValueError("条件起点对象不存在、不可见或证据无效")
                facts[key], dependencies = await read_resource_fact(
                    session, user, node, object_type, object_id, freshness, reserve_read=reserve_read
                )
                sources.extend(facts[key].get("sources", []))
                global_dependencies.update(dependencies)
            except AppError as error:
                if error.status_code in (401, 403) or error.code in (
                    "QA_TASK_BUDGET_EXHAUSTED",
                    "QA_TASK_LEASE_LOST",
                    "QA_GOAL_RATE_LIMITED",
                    "QA_GOAL_WINDOW_TOO_LARGE",
                ):
                    raise
                facts[key] = {
                    "status": "unknown",
                    "reason": error.message,
                    "label": node.metric or node.relation,
                }
            except (ValueError, KeyError, TypeError) as error:
                facts[key] = {
                    "status": "unknown",
                    "reason": str(error),
                    "label": node.metric or node.relation,
                }
        result = engine.evaluate(definition["expression"], facts, definitions)
        result.update(
            condition=code,
            conditionName=definition["name"],
            version=revision,
            objectType=definition["objectType"],
            objectId=object_id,
            observedAt=at.isoformat(),
            sources=sources,
            facts=facts,
            complete=usable and result["truth"] in ("true", "false"),
            unresolvedFacts=[key for key, fact in facts.items() if fact["status"] != "observed"],
            globalDependencyObjectTypes=sorted(global_dependencies),
            conditionCodes=[code, *sorted({key.split(":")[0] for key in definitions})],
            definitionVersions=[
                {"id": code, "version": revision},
                *[{"id": key.split(":")[0], "version": int(key.split(":")[1])} for key in definitions],
            ],
            sourceDefinition=metadata["resourceVersion"],
            compositionStamp=metadata.get("compositionStamp", "0"),
            rowAccess=metadata.get("rowAccess", "all"),
            semanticsVersion=2,
        )
    if retain:
        receipt = ConditionObservation(
            code="CO-" + uuid4().hex,
            condition_code=code,
            condition_version=revision,
            object_code=definition["objectType"],
            object_id=object_id,
            actor=user.id,
            purpose=session.info.get("data_purpose"),
            observed_at=at,
            expires_at=at + timedelta(seconds=freshness),
            result=result,
        )
        session.add(receipt)
        await session.flush()
        result = {**result, "observationId": receipt.code}
    return result


async def invalidate(session, object_type, object_id, fields=None, *, before=None, after=None):
    """Call in the same transaction as the observed business change; prior evidence is retained."""
    if session.info.get("scenario_snapshot_at") is not None and session.info.get("scenario_capture") is not None:
        return
    if fields is not None and not fields:
        return
    if not await ready(session):
        return
    from app.db.dialects import get_adapter

    await get_adapter(session).xact_lock(session, "condition.observation.dependencies")
    await get_adapter(session).xact_lock(session, f"condition.observation.{object_type}.{object_id}")
    local = ConditionObservation.object_code == object_type
    if object_id is not None:
        local = local & (ConditionObservation.object_id == str(object_id))
    if fields is not None:
        local = local & cast(ConditionObservation.result.op("->")(literal_column("'facts'")), JSONB).has_any(array(list(fields)))
    affected = local | cast(ConditionObservation.result.op("->")(literal_column("'globalDependencyObjectTypes'")), JSONB).contains(
        [object_type]
    )
    statement = update(ConditionObservation).where(affected, ConditionObservation.invalidated_at.is_(None))
    from app.modules.semantics import maintenance
    if await maintenance.ready(session):
        from app.modules.semantics.models import MaintainedFact
        statement = statement.where(~exists(select(MaintainedFact.id).where(
            MaintainedFact.observation_id == ConditionObservation.id)))
    await session.execute(
        statement.values(invalidated_at=now(), invalidation_reason="依赖对象发生变化，原推导已失效")
    )
    await maintenance.invalidate(session, object_type, object_id, fields=fields, before=before, after=after)


def observation_validity(row, metadata, *, at=None):
    """Keep the saved result immutable while explaining why it no longer proves current state."""
    if row.invalidated_at:
        return "invalidated", row.invalidation_reason
    if row.result.get("sourceDefinition") != metadata["resourceVersion"]:
        return "invalidated", "依赖对象的定义、映射或读取权限已变化，需要重新核验"
    current = metadata.get("compositionStamp")
    stored = row.result.get("compositionStamp")
    if current is not None and not (stored is None and current == "0") and stored != current:
        return "invalidated", "补充来源组合已变化，需要重新核验"
    if (at or now()) > row.expires_at:
        return "expired", "观察证据已过期，需要重新核验"
    return "observed", None
