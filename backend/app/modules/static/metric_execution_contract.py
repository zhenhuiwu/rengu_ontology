"""Saved metric definitions execute only against equivalent, currently governed mappings."""

import hashlib
import json
from copy import deepcopy

from sqlalchemy import select
from sqlglot import exp

from app.common.auth import check_func
from app.common.ontology import require_ontology_id
from app.core.errors import AppError, NotFound
from app.modules.static.models import LinkType, Metric, ObjectType
from app.modules.static.metric_versions import EXEC_KEYS, VERSION, definition, exec_def, ledger, real_rows, with_exec


def unavailable(message, code="METRIC_VERSION_UNAVAILABLE"):
    return AppError(message, code=code, status_code=422)


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def revision_definition(code, version, saved):
    """Convert an actual ledger definition or release metric into evaluator input."""
    rows = deepcopy(saved.get("def") or [])
    for key, value in (saved.get("execDef") or {}).items():
        if key in EXEC_KEYS:
            rows = with_exec(rows, key, value)
    return {**deepcopy(saved), "id": code, "version": version, "def": rows}


def _execution_definition(metric):
    return {
        "id": metric["id"], "api": metric.get("api", metric["id"]),
        "version": metric["version"], "status": metric.get("status", "已发布"),
        "formula": metric.get("formula"), "execDef": exec_def(metric.get("def")),
    }


async def _current(session, code):
    row = await session.scalar(select(Metric).where(
        Metric.ontology_id == require_ontology_id(session), Metric.code == code,
    ))
    if row is None or row.status.value != "已发布":
        raise unavailable("固定版本指标当前已删除或未发布，不能借历史合同恢复访问")
    return row


def _saved_revision(code, version, rows):
    candidates = [row for row in real_rows(rows) if row.get("ver") == version]
    if not candidates:
        raise unavailable("没有真实保存的指标版本定义")
    if any(row["definition"] != candidates[0]["definition"] for row in candidates):
        raise unavailable("该指标版本存在不同定义", "METRIC_VERSION_AMBIGUOUS")
    contracts = [row["executionContract"] for row in candidates if isinstance(row.get("executionContract"), dict)]
    if not contracts:
        raise unavailable("该历史定义没有保存完整执行合同")
    if any(contract != contracts[0] for contract in contracts):
        raise unavailable("该指标版本存在不同执行合同", "METRIC_VERSION_AMBIGUOUS")
    metric = revision_definition(code, version, candidates[0]["definition"])
    metric["executionContract"] = deepcopy(contracts[0])
    return metric


async def resolve_metric_revision(
    session, user, reference, metric_version=None, release_ver=None, parent_contract=None,
):
    """Resolve canonical pinned identities before considering current API aliases."""
    check_func(user, "metrics", "view")
    if not isinstance(reference, str) or not 0 < len(reference) <= 128:
        raise unavailable("指标引用不合法")
    if metric_version is not None and (not isinstance(metric_version, str) or not VERSION.fullmatch(metric_version)):
        raise unavailable("指标版本须为v加正整数")
    if parent_contract is not None:
        if not isinstance(parent_contract, dict):
            raise unavailable("父指标执行合同不完整")
        dependencies = parent_contract.get("dependencies", [])
        matches = [dependency for dependency in dependencies
                   if dependency.get("version") == metric_version and dependency.get("reference") == reference]
        if not matches:
            matches = [dependency for dependency in dependencies
                       if dependency.get("version") == metric_version and dependency.get("id") == reference]
        if len(matches) != 1:
            raise unavailable("父指标没有唯一保存该固定版本依赖", "METRIC_VERSION_AMBIGUOUS")
        dependency = matches[0]
        await _current(session, dependency["id"])
        metric = revision_definition(dependency["id"], dependency["version"], dependency["definition"])
        metric["executionContract"] = deepcopy(dependency["executionContract"])
        metric["requiresExecutionContract"] = True
    elif release_ver:
        from app.modules.versioning.repo import ReleaseRepo

        release = await ReleaseRepo(session).by_ver_or_404(release_ver)
        matches = [(code, saved) for code, saved in (release.snapshot.get("metrics") or {}).items()
                   if reference in (code, saved.get("api"))]
        if len(matches) != 1:
            raise unavailable("所选发布快照没有唯一指标定义")
        code, saved = matches[0]
        version = metric_version or saved.get("version")
        if metric_version and metric_version != saved.get("version"):
            raise unavailable("指标口径版本与所选发布快照不一致")
        await _current(session, code)
        metric = _saved_revision(code, version, saved.get("versionRows") or [])
        metric["requiresExecutionContract"] = True
        if metric.get("formula") != saved.get("formula") or exec_def(metric["def"]) != saved.get("execDef"):
            raise unavailable("发布快照的定义与执行合同不一致", "METRIC_VERSION_AMBIGUOUS")
    else:
        rows = list(await session.scalars(select(Metric).where(
            Metric.ontology_id == require_ontology_id(session),
            (Metric.code == reference) | (Metric.api_name == reference),
        )))
        if len(rows) != 1:
            raise NotFound("没有唯一匹配的指标")
        row = await _current(session, rows[0].code)
        current = revision_definition(row.code, row.version, definition(row))
        version = metric_version or row.version
        saved = [item for item in real_rows(row.version_rows or []) if item.get("ver") == version]
        fingerprint = digest({"current": _execution_definition(current), "rows": saved})
        key = require_ontology_id(session), row.code, version, fingerprint
        cache = session.info.setdefault("metric_revision_definitions", {})
        if key in cache:
            metric = deepcopy(cache[key])
        else:
            if version != row.version:
                history = saved if saved else await ledger(session, row.code, row)
                metric = _saved_revision(row.code, version, history)
                metric["requiresExecutionContract"] = True
            else:
                metric = current
                if any(isinstance(item.get("executionContract"), dict) for item in saved):
                    stored = _saved_revision(row.code, row.version, saved)
                    if _execution_definition(metric) != _execution_definition(stored):
                        raise unavailable("当前指标定义与同版账本不一致", "METRIC_VERSION_AMBIGUOUS")
                    metric = stored
            cache[key] = deepcopy(metric)
    if metric.get("executionContract") is not None:
        await validate_execution_contract(session, user, metric)
        normalized = metric["executionContract"]["normalizedDefinition"]
        metric["savedFormula"] = metric.get("formula")
        metric["formula"] = normalized["formula"]
        metric["execDef"] = deepcopy(normalized["execDef"])
        metric["def"] = revision_definition(metric["id"], metric["version"], normalized)["def"]
        metric["contractDigest"] = metric["executionContract"]["digest"]
    metric["definitionVersion"] = metric["version"]
    metric["dataMode"] = "current"
    return metric


async def _source_contract(session, obj, governed):
    from app.modules.data.models import Datasource, ExternalReadBinding

    binding = getattr(governed, "binding", None)
    table = governed.table
    source = {
        "table": str(binding.b["table"] if binding is not None else table.name),
        "schema": str(getattr(table, "schema", None) or ""),
        "declaredTable": obj.source_table, "datasource": obj.datasource_name,
        "storageKind": getattr(governed, "storage_kind", "deployment"),
    }
    metadata = getattr(governed, "source_metadata", None) or {}
    if binding is not None:
        source["datasource"] = getattr(binding.source, "datasource", None) or obj.datasource_name
        source["mappingDigest"] = digest({key: binding.b[key] for key in ("table", "id", "columns", "joins", "where") if key in binding.b})
    else:
        if governed.storage_kind == "local" and metadata.get("kind") != "composition":
            source["sourceSqlDigest"] = digest(governed.source_sql) if governed.source_sql else None
        source["compositionDigest"] = digest({key: metadata[key] for key in (
            "kind", "mainKind", "sources", "fields", "compositionVersion",
        ) if key in metadata})
    source_codes = {obj.code} | {item["objectType"] for item in metadata.get("sources", []) if item.get("objectType")}
    external = list(await session.execute(select(
        ExternalReadBinding.id, ExternalReadBinding.object_code, ExternalReadBinding.datasource_code,
        ExternalReadBinding.schema_name, ExternalReadBinding.table_name, ExternalReadBinding.read_columns,
        ExternalReadBinding.declared_unique_key,
    ).where(
        ExternalReadBinding.ontology_id == require_ontology_id(session),
        ExternalReadBinding.object_code.in_(source_codes),
    ).order_by(ExternalReadBinding.object_code)))
    source["externalBindings"] = [list(row) for row in external]
    datasource_names = {row[2] for row in external}
    if source["datasource"]:
        datasource_names.add(source["datasource"])
    endpoints = list(await session.execute(select(
        Datasource.id, Datasource.code, Datasource.type, Datasource.host, Datasource.port,
        Datasource.database, Datasource.compat_mode, Datasource.database_mode,
    ).where(
        Datasource.ontology_id == require_ontology_id(session),
        (Datasource.code.in_(datasource_names)) | (Datasource.name.in_(datasource_names)),
    ).order_by(Datasource.code))) if datasource_names else []
    source["endpointDigest"] = digest([
        [str(value) if value is not None else None for value in row] for row in endpoints
    ])
    return source


async def _managed_legacy_endpoint_digests(session, oid: int, datasource_name: str | None) -> set[str]:
    """Compute legacy pre-masking endpoint digests for `DS-MANAGED-{oid}` after host/db masking migration."""
    managed_code = f"DS-MANAGED-{oid}"
    if datasource_name != managed_code:
        return set()
    from sqlalchemy.engine import make_url
    from app.core.config import get_settings
    from app.modules.data.models import Datasource

    endpoints = list(await session.execute(select(
        Datasource.id, Datasource.code, Datasource.type, Datasource.host, Datasource.port,
        Datasource.database, Datasource.compat_mode, Datasource.database_mode,
    ).where(
        Datasource.ontology_id == oid,
        Datasource.code == managed_code,
    ).order_by(Datasource.code)))
    if not endpoints:
        return set()
    main = make_url(get_settings().database_url)
    host_candidates = list(dict.fromkeys([
        main.host or "127.0.0.1",
        "127.0.0.1",
        "localhost",
    ]))
    port_val = int(main.port or 5432)
    db_val = main.database or "rengu"
    digests: set[str] = set()
    for host in host_candidates:
        rows = []
        for row in endpoints:
            vals = list(row)
            if vals[1] == managed_code and (vals[3] or "").strip().lower() == "platform-managed":
                vals[3] = host
                vals[4] = port_val
                vals[5] = db_val
            rows.append([str(v) if v is not None else None for v in vals])
        digests.add(digest(rows))
    return digests


async def _objects_match_contract(session, oid: int, actual: list[dict], saved: list[dict]) -> bool:
    if actual == saved:
        return True
    if not isinstance(actual, list) or not isinstance(saved, list) or len(actual) != len(saved):
        return False
    for a, b in zip(actual, saved):
        if a == b:
            continue
        if not isinstance(a, dict) or not isinstance(b, dict):
            return False
        if set(a.keys()) != set(b.keys()):
            return False
        if any(a[k] != b[k] for k in a if k != "source"):
            return False
        sa, sb = a.get("source"), b.get("source")
        if not isinstance(sa, dict) or not isinstance(sb, dict) or set(sa.keys()) != set(sb.keys()):
            return False
        if any(sa[k] != sb[k] for k in sa if k != "endpointDigest"):
            return False
        legacy_digests = await _managed_legacy_endpoint_digests(session, oid, sa.get("datasource"))
        if sb.get("endpointDigest") not in legacy_digests:
            return False
    return True


async def _mapping_contract(session, user, metric):
    """Capture logical fields and stable source identities without reading business rows."""
    from app.common.sql_guard import ensure_governed_tables
    from app.modules.governance.policy import enforce
    from app.modules.qa.object_source import primary_property
    from app.modules.static.lineage import identity
    from app.modules.static.metric_trial import BoundFormula, compile_metric, execution_bindings, metric_column, metric_governed, parse_formula

    session.info["composition_viewer"] = user
    await ensure_governed_tables(session)
    objects = list(await session.scalars(select(ObjectType).where(ObjectType.ontology_id == require_ontology_id(session))))
    normalized = _execution_definition(metric)
    metadata = exec_def(metric.get("def"))
    plan = metadata.get("relationPlan")
    formulas = [("formula", metric.get("formula"))]
    aliases, selected, relations = {}, {}, []
    if plan:
        from app.modules.static.metric_relation import parse_relation_plan

        parse_relation_plan(metric)
        plan = deepcopy(plan)
        normalized["execDef"]["relationPlan"] = deepcopy(plan)
        resolver = BoundFormula(objects, require_ontology_id(session), {}, session)
        aliases[plan["root"]["alias"]] = resolver.resolve_object(plan["root"]["objectType"])
        normalized["execDef"]["relationPlan"]["root"]["objectType"] = aliases[plan["root"]["alias"]].code
        for index, join in enumerate(plan["joins"]):
            links = list(await session.scalars(select(LinkType).where(
                LinkType.ontology_id == require_ontology_id(session),
                (LinkType.code == join["relation"]) | (LinkType.api_name == join["relation"]),
            )))
            if len(links) != 1 or links[0].status.value != "已发布":
                raise unavailable("关系聚合引用没有唯一已发布关系", "METRIC_RELATION_INVALID")
            link = links[0]
            reverse = join["direction"] == "reverse"
            parent_code, target = (link.to_code, link.from_code) if reverse else (link.from_code, link.to_code)
            if aliases[join["parent"]].code != parent_code:
                raise unavailable("关系聚合方向与父对象不一致", "METRIC_RELATION_INVALID")
            aliases[join["alias"]] = resolver.resolve_object(target)
            relations.append({"id": link.code, "relationId": link.id, "from": link.from_code, "to": link.to_code,
                              "fromProp": link.from_prop, "toProp": link.to_prop,
                              "cardinality": link.cardinality.value, "via": link.via,
                              "joinDigest": digest(link.join_sql)})
            normalized["execDef"]["relationPlan"]["joins"][index]["relation"] = link.code
            for obj_code, prop_name in ((link.from_code, link.from_prop), (link.to_code, link.to_prop)):
                selected.setdefault(obj_code, set()).add(prop_name)
        formulas = [("measure:" + measure["id"], measure.get("expression")) for measure in plan["measures"]]
        formulas += [("measureFilter:" + measure["id"], measure.get("filter")) for measure in plan["measures"]]
        formulas += [("dimension:" + dimension["id"], dimension["field"]) for dimension in plan["dimensions"]]
        bindings = await execution_bindings(session, objects, {"formula": " + ".join(
            f"COUNT({obj.code})" for obj in aliases.values()), "def": []}, historical=False)
        from app.modules.qa.explore_api import _bind, bindings as local_bindings

        local_codes = set(local_bindings(require_ontology_id(session)))
        for code in {obj.code for obj in aliases.values()} & local_codes:
            if code not in bindings:
                bindings[code] = (await _bind(session, code))[1]
        resolver.bindings = bindings
    else:
        # A historical read changes row storage, not the saved field/source contract.
        bindings = await execution_bindings(session, objects, metric, historical=False)
        resolver, *_ = compile_metric(metric, objects, require_ontology_id(session), bindings, session)
        aliases[resolver.object.code] = resolver.object
    formulas += [(key, metadata.get(key)) for key in ("timeField", "defaultFilter")]
    for key, value in formulas:
        if not value:
            continue
        predicate = key == "defaultFilter" or key.startswith("measureFilter:")
        tree = parse_formula("1 WHERE " + value, normalize_separators=True) if predicate else parse_formula(value)
        for column in tree.find_all(exp.Column):
            if isinstance(column.parent, exp.Count) and not column.table and not plan:
                obj = resolver.resolve_object(column.name)
                column.set("this", exp.to_identifier(obj.code, quoted=True))
                continue
            if plan:
                obj = aliases.get(column.table)
                if obj is None:
                    raise unavailable("关系聚合字段须指定已声明别名", "METRIC_RELATION_INVALID")
            elif column.table:
                obj = resolver.resolve_object(column.table)
            elif key == "defaultFilter":
                continue  # Legacy filters also accept unquoted scalar tokens.
            else:
                obj = resolver.object
            prop = resolver.property(obj, column.name)
            selected.setdefault(obj.code, set()).add(prop.api_name)
            column.set("this", exp.to_identifier(prop.api_name, quoted=not bool(plan)))
            if not plan:
                column.set("table", exp.to_identifier(obj.code, quoted=True))
        rendered = tree.expressions[0].sql(dialect="postgres")
        if predicate:
            rendered = tree.args["where"].this.sql(dialect="postgres")
        elif tree.args.get("where"):
            rendered += " WHERE " + tree.args["where"].this.sql(dialect="postgres")
        if key == "formula":
            normalized["formula"] = rendered
        elif key.startswith("measure:"):
            next(row for row in normalized["execDef"]["relationPlan"]["measures"] if row["id"] == key[8:])["expression"] = rendered
        elif key.startswith("measureFilter:"):
            next(row for row in normalized["execDef"]["relationPlan"]["measures"] if row["id"] == key[14:])["filter"] = rendered
        elif key.startswith("dimension:"):
            next(row for row in normalized["execDef"]["relationPlan"]["dimensions"] if row["id"] == key[10:])["field"] = rendered
        else:
            normalized["execDef"][key] = rendered
    captured = []
    for obj in sorted({obj.code: obj for obj in aliases.values()}.values(), key=lambda obj: obj.code):
        governed = metric_governed(obj, require_ontology_id(session), bindings, session)
        if governed is None:
            raise unavailable("指标对象没有当前受控绑定")
        primary = primary_property(obj)
        if primary is None:
            raise unavailable("指标对象没有明确主键")
        fields = []
        for name in sorted(selected.get(obj.code, set()) | {primary.api_name}):
            prop = resolver.property(obj, name)
            column = metric_column(prop, governed)
            if column is None:
                raise unavailable("指标字段没有当前公开的受控映射")
            fields.append({"api": prop.api_name, "propertyId": prop.id, "column": str(column.name), "type": str(column.type),
                           "logicalType": prop.data_type, "source": prop.source_column,
                           "backing": prop.backing_column, "transform": prop.transform or ""})
        await enforce(session, user, [identity("object", obj.code),
                      *[identity("property", obj.code, field["api"]) for field in fields]], "aggregate", unmasked=True)
        captured.append({"id": obj.code, "objectId": obj.id, "primary": primary.api_name,
                         "source": await _source_contract(session, obj, governed), "fields": fields})
    return normalized, captured, relations


async def capture_execution_contract(session, user, metric, *, _trail=(), _state=None):
    from app.modules.static.metric_program import MAX_CALLS, MAX_DEPTH, is_program, references
    from app.modules.static.metric_trial import parse_formula
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity

    key = metric["id"], metric["version"]
    state = _state if _state is not None else {"calls": 0}
    if key in _trail or len(_trail) >= MAX_DEPTH or state["calls"] >= MAX_CALLS:
        raise unavailable("指标依赖循环或超过8层/32项", "METRIC_PROGRAM_INVALID")
    state["calls"] += 1
    await enforce(session, user, [identity("metric", metric["id"])], "read")
    tree = parse_formula(metric.get("formula"))
    current = await _current(session, metric["id"])
    contract = {"schema": 1, "dataMode": "current", "metric": {"id": key[0], "version": key[1]},
                "metricRecordId": current.id,
                "ontologyId": require_ontology_id(session), "definitionDigest": digest(_execution_definition(metric)),
                "objects": [], "relations": [], "dependencies": []}
    if is_program(tree):
        if any(exec_def(metric.get("def")).get(key) for key in ("timeField", "defaultFilter", "relationPlan")):
            raise unavailable("组合指标不能覆盖被引用指标的过滤或关系计划", "METRIC_PROGRAM_INVALID")
        contract["normalizedDefinition"] = _execution_definition(metric)
        for reference, version in references(tree):
            child = await resolve_metric_revision(session, user, reference, version)
            child_contract = child.get("executionContract")
            if child_contract is not None:
                await validate_execution_contract(session, user, child, _trail=(*_trail, key), _state=state)
            else:
                child_contract = await capture_execution_contract(
                    session, user, child, _trail=(*_trail, key), _state=state,
                )
            saved = _execution_definition(child)
            if child.get("savedFormula") is not None:
                saved["formula"] = child["savedFormula"]
                saved["execDef"] = child_contract["savedDefinition"]["execDef"]
            contract["dependencies"].append({"reference": reference, "id": child["id"], "version": version,
                                             "definition": saved, "executionContract": child_contract})
    else:
        contract["normalizedDefinition"], contract["objects"], contract["relations"] = await _mapping_contract(session, user, metric)
    contract["savedDefinition"] = _execution_definition(metric)
    contract["digest"] = digest(contract)
    return contract


async def validate_execution_contract(session, user, metric, *, _trail=(), _state=None):
    """Historical mappings are constraints, while every authorization remains current."""
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity
    from app.modules.static.metric_program import MAX_CALLS, MAX_DEPTH

    key = metric["id"], metric["version"]
    state = _state if _state is not None else {"calls": 0}
    if key in _trail or len(_trail) >= MAX_DEPTH or state["calls"] >= MAX_CALLS:
        raise unavailable("执行合同依赖循环或超过8层/32项", "METRIC_PROGRAM_INVALID")
    state["calls"] += 1
    contract = metric.get("executionContract")
    if contract is None and not metric.get("requiresExecutionContract"):
        return None
    if not isinstance(contract, dict) or contract.get("schema") != 1 or contract.get("dataMode") != "current":
        raise unavailable("执行合同缺失或schema不支持")
    contents = {key: value for key, value in contract.items() if key != "digest"}
    if digest(contents) != contract.get("digest") or contract.get("metric") != {"id": metric["id"], "version": metric["version"]}:
        raise unavailable("执行合同摘要或指标身份不匹配", "METRIC_VERSION_AMBIGUOUS")
    if contract.get("ontologyId") != require_ontology_id(session):
        raise unavailable("执行合同不属于当前本体")
    expected = contract.get("savedDefinition")
    actual = _execution_definition(metric)
    if digest(actual) != contract.get("definitionDigest") and actual != contract.get("normalizedDefinition"):
        raise unavailable("指标定义与保存的执行合同不一致", "METRIC_VERSION_AMBIGUOUS")
    if expected is None or digest(expected) != contract.get("definitionDigest"):
        raise unavailable("执行合同未保存原始定义")
    current = await _current(session, metric["id"])
    if current.id != contract.get("metricRecordId"):
        raise unavailable("指标身份已重新创建，不能复用旧执行合同", "METRIC_EXECUTION_MAPPING_CHANGED")
    await enforce(session, user, [identity("metric", metric["id"])], "aggregate", unmasked=True)
    normalized = revision_definition(metric["id"], metric["version"], contract["normalizedDefinition"])
    if contract["dependencies"]:
        for dependency in contract["dependencies"]:
            child = revision_definition(dependency["id"], dependency["version"], dependency["definition"])
            child["executionContract"] = dependency["executionContract"]
            await validate_execution_contract(session, user, child, _trail=(*_trail, key), _state=state)
    else:
        _, objects, relations = await _mapping_contract(session, user, normalized)
        if not await _objects_match_contract(session, require_ontology_id(session), objects, contract["objects"]) or relations != contract["relations"]:
            raise unavailable("当前来源或字段映射已变化，历史口径需要重新确认", "METRIC_EXECUTION_MAPPING_CHANGED")
    return contract
