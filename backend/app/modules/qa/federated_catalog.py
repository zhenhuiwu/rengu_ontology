"""Request-scoped, permission-filtered navigation over real governed sources."""
import hashlib
import json
from collections import Counter, defaultdict

import sqlglot
from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, String, select
from sqlalchemy.orm import selectinload
from sqlglot import exp

from app.common.auth import row_filter
from app.common.object_identity import property_binding
from app.common.ontology import require_ontology_id
from app.common.row_filter import is_deny_all
from app.common.sql_guard import ensure_governed_tables, governed_tables
from app.core.errors import Forbidden
from app.modules.data.models import Datasource, ExternalMirrorState, ExternalReadBinding, GovernedBinding
from app.modules.governance.policy import enforce
from app.modules.static.lineage import identity
from app.modules.static.models import DefStatus, LinkType, ObjectStatus, ObjectType

_SOURCE_KEYS = {"sourceType", "objectType", "objectName", "datasourceId", "index", "table", "mode", "readMode",
                "status", "mirrorCompleteness", "deletionsAligned", "dataUpdatedAt", "dataCheckedAt", "dataPublishedAt",
                "kind", "dataSources", "mirrorRunId", "scanId", "dataVersion", "bindingSignature", "baselinePending",
                "cdc", "compositionVersion"}
_DYNAMIC_SOURCE_KEYS = {"mode", "status", "mirrorCompleteness", "deletionsAligned",
                        "dataUpdatedAt", "dataCheckedAt", "dataPublishedAt", "mirrorRunId", "scanId", "dataVersion",
                        "bindingSignature", "baselinePending", "cdc"}
_OPERATIONS = ("read", "filter", "order", "group", "count", "countDistinct", "sum", "avg", "min", "max")
_AGGREGATES = frozenset({"count", "countDistinct", "sum", "avg", "min", "max"})


def _supported_operations(governed, name, declared_kind, native_spec=None):
    """Engine/type support only; permissions and runtime scalar/completeness checks remain separate."""
    kind = {"int": "integer", "number": "decimal", "enum": "string", "datetime": "timestamp"}.get(declared_kind, declared_kind)
    if governed.storage_kind == "elasticsearch":
        if (not native_spec or native_spec.get("json") or not native_spec.get("exact")
                or native_spec.get("kind") != kind):
            return {"read"}
        scalar = kind in {"integer", "decimal", "boolean", "date", "timestamp", "string"}
        numeric = kind in {"integer", "decimal"}
        minmax = kind in {"integer", "decimal", "date", "timestamp"}
    elif governed.storage_kind in {"local", "mirror"}:
        physical_type = governed.table.c[name].type
        numeric = kind in {"integer", "decimal"} and isinstance(physical_type, (Integer, Numeric))
        text = kind == "string" and isinstance(physical_type, String)
        temporal = ((kind == "timestamp" and isinstance(physical_type, DateTime))
                    or (kind == "date" and isinstance(physical_type, Date)))
        scalar = numeric or text or temporal or kind == "boolean" and isinstance(physical_type, Boolean)
        minmax = numeric or text or temporal
    else:
        return {"read"}
    if not scalar:
        return {"read"}
    operations = {"read", "filter", "count", "countDistinct"}
    if governed.storage_kind != "elasticsearch" or name != "_id":
        operations.update({"order", "group"})
        if numeric:
            operations.update({"sum", "avg"})
        if minmax:
            operations.update({"min", "max"})
    return operations


async def _allowed(session, user, resources, operation):
    try:
        decisions = await enforce(session, user, resources, operation, unmasked=True)
        return all(value.get("mask") == "none" for value in decisions.values())
    except Forbidden as exc:
        if exc.code != "GOVERNANCE_DENIED":
            raise
        return False


def _source(obj, governed, datasource):
    source = {key: value for key, value in (governed.source_metadata or {}).items() if key in _SOURCE_KEYS}
    source.update(objectType=obj.code, objectName=obj.display_name, table=governed.name,
                  readMode="native" if governed.storage_kind == "elasticsearch" else "mirror" if governed.storage_kind == "mirror" else "sql")
    if datasource is not None:
        source.update(datasourceId=datasource.code, sourceType=datasource.type.value)
    elif governed.storage_kind == "local":
        # Local governed tables are verified against the platform PostgreSQL connection.
        source["sourceType"] = "PostgreSQL"
    if governed.storage_kind == "elasticsearch":
        source["sourceType"] = "Elasticsearch"
        source["index"] = (governed.table.info.get("elasticsearch") or {}).get("index")
    return source


def _field(prop, governed):
    name = property_binding(prop, governed)
    if (prop.is_sensitive or prop.visibility == "hidden" or prop.transform or not name
            or name not in governed.table.c or name not in governed.columns
            or governed.projection is not None and name not in governed.projection):
        return None
    column = governed.columns[name]
    if getattr(column, "name", None) != name or getattr(column, "table", None) is not governed.table:
        return None
    return name


def _direct_relation(relation, left, right, fields_by_api):
    """Verify definition-owned equality; model SQL and incidental source names are never authority."""
    if relation.via or relation.cardinality.value not in {"1 : 1", "1 : N", "N : 1"}:
        return None
    a = fields_by_api.get(relation.from_code, {}).get(relation.from_prop)
    b = fields_by_api.get(relation.to_code, {}).get(relation.to_prop)
    if not a or not b or (relation.from_code == relation.to_code and a == b):
        return None
    normalize = lambda value: "integer" if value == "int" else value
    key_type = normalize(left["fields"][a]["type"])
    if key_type not in {"string", "enum", "integer"} or key_type != normalize(right["fields"][b]["type"]):
        return None
    try:
        statements = sqlglot.parse(relation.join_sql or "", read="postgres")
    except (ValueError, sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return None
    if len(statements) != 1:
        return None
    tree = statements[0]
    if not isinstance(tree, exp.EQ) or not isinstance(tree.this, exp.Column) or not isinstance(tree.expression, exp.Column):
        return None
    allowed_left = {(value, field) for value in (left["id"], left["table"], left.get("api"))
                    if value for field in (relation.from_prop, a)}
    allowed_right = {(value, field) for value in (right["id"], right["table"], right.get("api"))
                     if value for field in (relation.to_prop, b)}
    x, y = tree.this, tree.expression
    if any(node.args.get("db") or node.args.get("catalog") for node in (x, y)):
        return None
    x, y = (x.table, x.name), (y.table, y.name)
    if not (x in allowed_left and y in allowed_right or y in allowed_left and x in allowed_right):
        return None
    return a, b


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":")).encode()).hexdigest()


def stable_source(source):
    return {key: [stable_source(child) for child in value] if key == "dataSources" else value
            for key, value in source.items() if key not in _DYNAMIC_SOURCE_KEYS}


async def runtime_fingerprint(session, user):
    from app.modules.governance.policy import access_definition, policy_roles
    from app.modules.qa.page_execution import fingerprint as permission_fingerprint
    definition = await access_definition(session, user)
    roles = await policy_roles(session, user) if definition.get("resources") else user.roles
    # Source SQL can contain a changing mirror scan ID; hash authorization and definitions instead.
    return _fingerprint({"permission": await permission_fingerprint(session, user), "governance": definition,
                         "roles": sorted(roles), "composition": session.info.get("object_compositions", {})})


async def build_catalog(session, user, request=None, *, object_codes=None, metric_codes=None):
    oid = require_ontology_id(session)
    if user.ontology_id != oid:
        raise Forbidden("联查身份与当前本体不一致", code="ONTOLOGY_SCOPE_CONFLICT")
    if request is not None:
        session.info["data_purpose"] = request.headers.get("X-Data-Purpose") or None
    session.info["composition_viewer"] = user
    await ensure_governed_tables(session)
    bindings = governed_tables(oid, session)
    candidates = [g for g in bindings.values() if not g.inherit and g.ontology_id == oid]
    counts = Counter(g.object_type for g in candidates)
    candidates = {g.object_type: g for g in candidates if counts[g.object_type] == 1}
    if object_codes is not None:
        candidates = {code:g for code,g in candidates.items() if code in object_codes}
    objects = list(await session.scalars(select(ObjectType).where(
        ObjectType.ontology_id == oid, ObjectType.code.in_(candidates), ObjectType.status == ObjectStatus.published
    ).options(selectinload(ObjectType.properties)).execution_options(populate_existing=True)))
    labels = {o.datasource_name for o in objects if o.datasource_name}
    sources = list(await session.execute(select(Datasource.code, Datasource.name, Datasource.type,
        Datasource.host, Datasource.port, Datasource.database, Datasource.username, Datasource.ssl)
        .where(Datasource.ontology_id == oid, Datasource.code.in_(labels) | Datasource.name.in_(labels)))) if labels else []
    by_source = defaultdict(list)
    for source in sources:
        for label in {source.code, source.name}:
            by_source[label].append(source)
    output, fields_by_api, scopes, definition_versions, native_mappings = {}, {}, {}, [], {}
    filter_allowed = set()
    for obj in objects:
        governed = candidates[obj.code]
        scope = await row_filter(user, governed.scope_object_type)
        if is_deny_all(scope) or not await _allowed(session, user, [identity("object", obj.code)], "read"):
            continue
        matched = by_source.get(obj.datasource_name, [])
        if len(matched) > 1:
            continue
        if governed.storage_kind != "local" and not matched:
            continue
        native_specs = None
        if governed.storage_kind == "elasticsearch":
            from app.core.errors import AppError
            from app.modules.data.elasticsearch_native import source_context
            from app.modules.data.elasticsearch_source import ElasticsearchError
            try:
                _, _, native_specs = await source_context(session, governed)
            except (AppError, ElasticsearchError):
                continue
        physical = defaultdict(list)
        for prop in obj.properties:
            name = _field(prop, governed)
            if name:
                physical[name].append(prop)
        object_resource = identity("object", obj.code)
        count_star = (governed.storage_kind in {"local", "mirror", "elasticsearch"}
                      and await _allowed(session, user, [object_resource], "aggregate"))
        fields, apis = {}, {}
        for name, props in physical.items():
            if len(props) != 1:
                continue
            prop = props[0]
            resource = identity("property", obj.code, prop.api_name)
            if not await _allowed(session, user, [resource], "read"):
                continue
            operations = _supported_operations(governed, name, prop.data_type,
                                               native_specs.get(name) if native_specs is not None else None)
            if "filter" in operations and await _allowed(session, user, [object_resource, resource], "filter"):
                filter_allowed.add((obj.code, name))
            else:
                operations.difference_update({"filter", "order", "group"})
            if not (count_star and operations & _AGGREGATES
                    and await _allowed(session, user, [resource], "aggregate")):
                operations.difference_update(_AGGREGATES)
            fields[name] = {"api": prop.api_name, "name": prop.display_name, "type": prop.data_type,
                            "pk": bool(prop.is_pk or obj.pk_property == prop.api_name), "title": bool(prop.is_title),
                            "description": prop.description or "",
                            "operations": [operation for operation in _OPERATIONS if operation in operations]}
            apis[prop.api_name] = name
        if not fields:
            continue
        output[obj.code] = {"id": obj.code, "name": obj.display_name, "table": governed.name,
                            "description": obj.description or "",
                            "kind": governed.storage_kind, "source": _source(obj, governed, matched[0] if matched else None),
                            "countStar": count_star, "fields": fields}
        fields_by_api[obj.code], scopes[obj.code] = apis, scope
        definition_versions.append((obj.code, obj.lock_version, obj.api_name, obj.source_table, obj.datasource_name, obj.pk_property,
                                    sorted((p.api_name, p.lock_version, p.source_column, p.backing_column, p.data_type,
                                            p.is_sensitive, p.visibility, p.transform) for p in obj.properties)))
        if native_specs is not None:
            native_mappings[obj.code] = {field: native_specs[field] for field in fields}
    from app.modules.qa.federated_semantics import SEMANTIC_VERSION, enrich_catalog
    semantic_metrics = await enrich_catalog(session, user, output, fields_by_api, request,
        scoped=object_codes is not None,metric_codes=metric_codes)
    mirror_codes = [code for code, obj in output.items() if obj["kind"] == "mirror"]
    if mirror_codes:
        from app.modules.data.external_mirror import mirror_metadata
        states = {state.object_code: state for state in await session.scalars(select(ExternalMirrorState).where(
            ExternalMirrorState.ontology_id == oid, ExternalMirrorState.object_code.in_(mirror_codes)
        ).execution_options(populate_existing=True))}
        snapshot = session.info.get("local_mirror_snapshot")
        if snapshot is not None and snapshot[0] == oid:
            states = snapshot[1]
        for code in mirror_codes:
            metadata = (mirror_metadata(states[code]) if code in states else {
                "mode": "mirror", "status": "not_started", "mirrorCompleteness": "partial", "deletionsAligned": False,
                "dataUpdatedAt": None, "dataCheckedAt": None, "dataPublishedAt": None})
            output[code]["source"].update({key: value for key, value in metadata.items() if key in _SOURCE_KEYS})
    relation_output, relation_versions = {}, []
    relations = list(await session.scalars(select(LinkType).where(
        LinkType.ontology_id == oid, LinkType.status == DefStatus.published,
        LinkType.from_code.in_(output), LinkType.to_code.in_(output)
    ).execution_options(populate_existing=True)))
    api_names = {obj.code: obj.api_name for obj in objects}
    for relation in relations:
        left, right = output[relation.from_code], output[relation.to_code]
        if relation.via:
            via_obj = output.get(relation.via)
            if not via_obj or via_obj["kind"] == "elasticsearch":
                continue
            left_pk = fields_by_api.get(left["id"], {}).get(relation.from_prop) or next((f for f, meta in left["fields"].items() if meta.get("pk")), None)
            right_pk = fields_by_api.get(right["id"], {}).get(relation.to_prop) or next((f for f, meta in right["fields"].items() if meta.get("pk")), None)
            via_apis = fields_by_api.get(relation.via, {})
            via_from = next((via_apis.get(c) or (c if c in via_obj["fields"] else None) for c in (relation.from_prop, left["fields"].get(left_pk, {}).get("api") if left_pk else None, f"{left['id']}_id") if c), None)
            via_to = next((via_apis.get(c) or (c if c in via_obj["fields"] else None) for c in (relation.to_prop, right["fields"].get(right_pk, {}).get("api") if right_pk else None, f"{right['id']}_id") if c and (via_apis.get(c) or c) != via_from), None)
            if (
                not left_pk or not right_pk or not via_from or not via_to
                or (left["id"], left_pk) not in filter_allowed
                or (right["id"], right_pk) not in filter_allowed
                or (relation.via, via_from) not in filter_allowed
                or (relation.via, via_to) not in filter_allowed
            ):
                continue
            relation_output[relation.code] = {
                "id": relation.code,
                "name": relation.display_name,
                "from": left["id"],
                "to": right["id"],
                "fromField": left_pk,
                "toField": right_pk,
                "via": relation.via,
                "viaFromField": via_from,
                "viaToField": via_to,
                "cardinality": relation.cardinality.value,
                "nullable": relation.nullable,
            }
            relation_versions.append((relation.code, relation.lock_version, relation.join_sql))
            continue
        pair = _direct_relation(relation, {**left, "api": api_names[left["id"]]}, {**right, "api": api_names[right["id"]]}, fields_by_api)
        if not pair or (left["id"], pair[0]) not in filter_allowed or (right["id"], pair[1]) not in filter_allowed:
            continue
        relation_output[relation.code] = {"id": relation.code, "name": relation.display_name, "from": left["id"], "to": right["id"],
            "fromField": pair[0], "toField": pair[1], "cardinality": relation.cardinality.value, "nullable": relation.nullable}
        relation_versions.append((relation.code, relation.lock_version, relation.join_sql))
    codes = sorted(output)
    local = list(await session.execute(select(GovernedBinding.object_code, GovernedBinding.table_name, GovernedBinding.read_columns, GovernedBinding.write_columns)
        .where(GovernedBinding.ontology_id == oid, GovernedBinding.object_code.in_(codes)))) if codes else []
    external = list(await session.execute(select(ExternalReadBinding.object_code, ExternalReadBinding.datasource_code,
        ExternalReadBinding.schema_name, ExternalReadBinding.table_name, ExternalReadBinding.read_columns,
        ExternalReadBinding.lock_version, ExternalReadBinding.composition_version)
        .where(ExternalReadBinding.ontology_id == oid, ExternalReadBinding.object_code.in_(codes)))) if codes else []
    # Watermarks describe this read, but changing business rows must not invalidate a valid continuation plan.
    stable_objects = {code: {**obj, "source": stable_source(obj["source"])}
                      for code, obj in output.items()}
    signature = {"ontology": oid, "objects": stable_objects, "definitions": sorted(definition_versions),
                 "semanticVersion": SEMANTIC_VERSION, "semanticMetrics": semantic_metrics,
                 "relations": relation_output, "relationVersions": sorted(relation_versions),
                 "localBindings": [tuple(row) for row in sorted(local, key=lambda row: row.object_code)],
                 "externalBindings": [tuple(row) for row in sorted(external, key=lambda row: row.object_code)],
                 "sources": sorted((row.code, row.type.value, row.host, row.port, row.database, row.username, row.ssl) for row in sources),
                 "nativeMappings": native_mappings, "scopes": scopes, "runtime": await runtime_fingerprint(session, user),
                 "principal": {key: getattr(user, key, None) for key in ("id", "roles", "func", "attrs", "api_scopes", "ontology_role")},
                 "purpose": session.info.get("data_purpose")}
    if signature["principal"]["roles"] is not None:
        signature["principal"]["roles"] = sorted(signature["principal"]["roles"])
    return {"version": 1, "semanticVersion": SEMANTIC_VERSION, "fingerprint": _fingerprint(signature),
            "objects": output, "relations": relation_output, "paths": [], "semanticMetrics": semantic_metrics,
            **({"objectScope":sorted(object_codes),"metricScope":sorted(metric_codes or [])} if object_codes is not None else {})}
