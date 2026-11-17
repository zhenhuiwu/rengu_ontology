"""Bounded current-data checks over an explicitly published relation, without actions."""

import hashlib
import json
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.common import source_read
from app.common.auth import check_func, row_filter
from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.modules.data.external_mirror import mirror_sources, read_consistency
from app.modules.data.models import Datasource
from app.modules.governance.catalog import filter_catalog
from app.modules.governance.policy import enforce, access_definition, policy_roles
from app.modules.qa.explore_api import ExploreIn, _bind, _governance_access, _object_order
from app.modules.qa.federated_catalog import _direct_relation, stable_source
from app.modules.qa.object_source import check_object_read, primary_property
from app.modules.qa.readonly import shared_local_reads
from app.modules.static.capabilities import _visible_props
from app.modules.static.lineage import identity
from app.modules.static.models import DefStatus, LinkType, ObjectStatus, ObjectType
from app.modules.versioning.repo import ReleaseRepo

ROW_LIMIT = 200
SAMPLE_LIMIT = 20


def clear_read_context(session):
    for key in (
        "governance_definition", "governance_states", "governance_graph", "governance_roles", "governed_loaded",
    ):
        session.info.pop(key, None)


def unavailable(message, code, status=409):
    return AppError(message, code=code, status_code=status)


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


def _relation(row):
    return {
        "id": row.code,
        "name": row.display_name,
        "from": row.from_code,
        "to": row.to_code,
        "fromProp": row.from_prop,
        "toProp": row.to_prop,
        "cardinality": row.cardinality.value,
        "nullable": row.nullable,
    }


async def _bound(session, user, spec):
    try:
        _, bound = await _bind(session, spec["objectType"], as_of=None)
    except AppError as error:
        if error.status_code in (401, 403):
            raise
        raise unavailable("检查对象的受控读取绑定当前不可用", "QA_TASK_BINDING_UNAVAILABLE") from None
    if bound is None:
        raise unavailable("检查对象缺少受控读取绑定", "QA_TASK_BINDING_UNAVAILABLE")
    if not set(spec["fields"]) <= set(bound.out):
        raise unavailable("检查所需字段当前不可读取", "QA_TASK_ACCESS_REVOKED", 403)
    await _governance_access(session, user, bound, ExploreIn(with_facets=False), property_keys=spec["fields"])
    resources = [
        identity("object", spec["objectType"]),
        *[identity("property", spec["objectType"], key) for key in spec["fields"]],
    ]
    await enforce(session, user, resources, "read", unmasked=True)
    await enforce(session, user, resources, "aggregate", unmasked=True)
    await enforce(session, user, resources, "filter", unmasked=True)
    return bound


async def inspection_contract(session, user, relation_id):
    """Discover a formal relation and the exact currently authorized fields, without reading rows."""
    if not isinstance(relation_id, str) or not relation_id.strip() or len(relation_id) > 64:
        raise unavailable("请选择已发布关系后继续检查", "QA_TASK_RELATION_REQUIRED", 422)
    oid = require_ontology_id(session)
    if user.ontology_id != oid:
        raise unavailable("检查身份与当前本体不一致", "ONTOLOGY_SCOPE_CONFLICT", 403)
    check_object_read(user)
    check_func(user, "object-search", "view")
    check_func(user, "object-types", "view")
    if user.api_scopes is not None and not {"meta:read", "objects:read"} <= set(user.api_scopes):
        raise unavailable("检查需要元数据及对象读取权限", "QA_TASK_ACCESS_REVOKED", 403)
    clear_read_context(session)
    releases = ReleaseRepo(session)
    formal_ver = await releases.latest_formal_ver()
    formal = await releases.by_ver(formal_ver) if formal_ver else None
    published = ((formal.snapshot or {}).get("links") or {}).get(relation_id) if formal else None
    relation = await session.scalar(
        select(LinkType)
        .where(
            LinkType.ontology_id == oid,
            LinkType.code == relation_id,
            LinkType.status == DefStatus.published,
        )
        .execution_options(populate_existing=True)
    )
    if (
        relation is None
        or not isinstance(published, dict)
        or published.get("status") != DefStatus.published.value
    ):
        raise unavailable("所选关系没有可用的正式发布合同", "QA_TASK_RELATION_UNAVAILABLE")
    current = _relation(relation)
    expected = {
        **{key: published.get(key) for key in ("id", "name", "from", "to", "fromProp", "toProp", "nullable")},
        "cardinality": published.get("card"),
    }
    if (
        current != expected
        or relation.via != published.get("via")
        or relation.join_sql != published.get("join", "")
    ):
        raise unavailable("关系已偏离正式发布定义，请重新核对发布", "QA_TASK_CONTRACT_CHANGED")
    objects = {
        obj.code: obj
        for obj in await session.scalars(
            select(ObjectType)
            .where(
                ObjectType.ontology_id == oid,
                ObjectType.code.in_([relation.from_code, relation.to_code]),
                ObjectType.status == ObjectStatus.published,
            )
            .options(selectinload(ObjectType.properties))
            .execution_options(populate_existing=True)
        )
    }
    catalog = await filter_catalog(
        session,
        user,
        {
            "objects": [
                {"id": obj.code, "name": obj.display_name, "properties": _visible_props(obj)}
                for obj in objects.values()
            ]
        },
    )
    visible = {obj["id"]: {p["api"] for p in obj["properties"]} for obj in catalog["objects"]}
    specifications, definitions, bindings, navigation, field_mappings = {}, {}, {}, {}, {}
    scopes = {}
    for role, code, key in (
        ("source", relation.from_code, relation.from_prop),
        ("target", relation.to_code, relation.to_prop),
    ):
        obj = objects.get(code)
        primary = primary_property(obj) if obj is not None else None
        scopes[code] = await row_filter(user, code)
        if (
            primary is None
            or scopes[code] is not None
            or not {primary.api_name, key} <= visible.get(code, set())
        ):
            raise unavailable(
                "关系两端及检查字段须完整可见，不能把隐藏目标判为孤儿", "QA_TASK_ACCESS_REVOKED", 403
            )
        fields = list(dict.fromkeys([primary.api_name, key]))
        props = {p.api_name: p for p in obj.properties}
        old_object = ((formal.snapshot or {}).get("objectTypes") or {}).get(code) or {}
        old_fields = ((formal.snapshot or {}).get("properties") or {}).get(code) or {}
        if (
            old_object.get("pk") != obj.pk_property
            or old_object.get("table") != obj.source_table
            or (old_object.get("source") or None) != (obj.datasource_name or None)
        ):
            raise unavailable("对象已偏离正式发布合同", "QA_TASK_CONTRACT_CHANGED")
        for name in fields:
            prop, old = props[name], old_fields.get(name) or {}
            if (
                old.get("type") != prop.data_type
                or old.get("source") != prop.source_column
                or bool(old.get("sensitive", False)) != bool(prop.is_sensitive)
                or old.get("visibility", "normal") != prop.visibility
                or prop.transform
            ):
                raise unavailable("检查字段已偏离正式发布合同", "QA_TASK_CONTRACT_CHANGED")
            if prop.data_type not in {"string", "enum", "int", "integer"}:
                raise unavailable("本批关联检查仅支持文本或整数键", "QA_TASK_KEY_TYPE_UNSUPPORTED", 422)
        spec = {
            "objectType": code,
            "name": obj.display_name,
            "primaryKey": primary.api_name,
            "relationKey": key,
            "fields": fields,
            "keyType": "integer" if props[key].data_type in {"int", "integer"} else "string",
        }
        bound = await _bound(session, user, spec)
        navigation[role] = {
            "id": code,
            "api": obj.api_name,
            "table": bound.b["table"],
            "fields": {bound.cols[name].name: {"type": props[name].data_type} for name in fields},
        }
        field_mappings.setdefault(code, {}).update({name: bound.cols[name].name for name in fields})
        metadata = getattr(bound.source, "source_metadata", None) or {}
        specifications[role] = spec
        definitions[code] = {
            "version": obj.lock_version,
            "api": obj.api_name,
            "fields": [
                (
                    p.api_name,
                    p.lock_version,
                    p.source_column,
                    p.backing_column,
                    p.data_type,
                    p.visibility,
                    p.is_sensitive,
                )
                for p in props.values()
                if p.api_name in fields
            ],
        }
        bindings[code] = {
            "columns": {name: bound.cols[name].name for name in fields},
            "kind": getattr(bound.source, "storage_kind", "local"),
            "source": stable_source(metadata),
            "definition": bound.b,
        }
    if _direct_relation(relation, navigation["source"], navigation["target"], field_mappings) is None:
        raise unavailable(
            "本批检查仅执行已发布的直接等值关系，不支持复杂条件、中间表、自关联或多对多",
            "QA_TASK_RELATION_UNSUPPORTED",
            422,
        )
    if specifications["source"]["keyType"] != specifications["target"]["keyType"]:
        raise unavailable("关系两端键类型不同，不能猜测转换", "QA_TASK_KEY_TYPE_UNSUPPORTED", 422)
    labels = {obj.datasource_name for obj in objects.values() if obj.datasource_name}
    sources = (
        list(
            await session.execute(
                select(
                    Datasource.code,
                    Datasource.type,
                    Datasource.host,
                    Datasource.port,
                    Datasource.database,
                    Datasource.username,
                    Datasource.ssl,
                ).where(
                    Datasource.ontology_id == oid, Datasource.code.in_(labels) | Datasource.name.in_(labels)
                )
            )
        )
        if labels
        else []
    )
    governance = await access_definition(session, user)
    current_release = await releases.latest_metadata()
    contract = {
        "schemaVersion": 1,
        "readMode": "current",
        "ontologyId": oid,
        "releaseId": formal.id,
        "releaseVersion": formal.ver,
        "relation": current,
        **specifications,
    }
    contract["fingerprint"] = _digest(
        {
            **contract,
            "workingVersion": current_release.ver if current_release else None,
            "definitions": definitions,
            "bindings": bindings,
            "sources": sorted(tuple(row) for row in sources),
            "governance": governance,
            "policyRoles": sorted(await policy_roles(session, user)) if governance["resources"] else [],
            "user": {
                key: getattr(user, key, None)
                for key in ("id", "roles", "func", "attrs", "api_scopes", "ontology_role")
            },
            "rowScopes": scopes,
            "purpose": session.info.get("data_purpose"),
        }
    )
    return contract


def _complete(sources):
    for source in mirror_sources(sources):
        if (
            source.get("mirrorCompleteness") != "full"
            or source.get("deletionsAligned") is not True
            or source.get("baselinePending") is not False
            or type(source.get("dataVersion")) is not int
            or source["dataVersion"] < 1
            or not isinstance(source.get("bindingSignature"), str)
            or not source["bindingSignature"].strip()
        ):
            raise unavailable(
                "镜像完整发布、删除对齐或版本来源证据不足，不能形成完整性结论", "QA_TASK_SOURCE_INCOMPLETE"
            )


async def _read_object(session, user, spec, reserve_read, row_limit):
    from sqlalchemy import func

    bound = await _bound(session, user, spec)
    metadata = (
        getattr(bound.source, "source_metadata", None) or getattr(bound.source, "mirror_metadata", None) or {}
    )
    if getattr(bound.source, "storage_kind", None) == "mirror" and not list(mirror_sources([metadata])):
        raise unavailable("镜像缺少完整发布证明", "QA_TASK_SOURCE_INCOMPLETE")
    _complete([metadata])
    statement = await bound.stmt(user)
    statement = statement.with_only_columns(
        *[bound.cols[key].label(key) for key in spec["fields"]],
        maintain_column_froms=True,
    )
    statement = _object_order(statement, bound, None)
    await reserve_read()
    async with bound.read(session) as reader:
        total = (
            await reader.execute(select(func.count()).select_from(statement.order_by(None).subquery()))
        ).scalar_one()
        if total > row_limit:
            raise unavailable("对象数量超过本批检查上限，请缩小试点范围", "QA_TASK_ROW_LIMIT", 422)
        rows = (await reader.execute(statement.limit(row_limit))).mappings().all()
    if total != len(rows):
        raise unavailable("对象读取不完整，不能用截断结果检查关系", "QA_TASK_ROW_LIMIT", 422)
    _complete([getattr(bound.source, "source_metadata", None) or metadata])
    for row in rows:
        for key in spec["fields"]:
            expected = int if bound.props[key].data_type in {"int", "integer"} else str
            if not _empty(row[key]) and type(row[key]) is not expected:
                raise unavailable("实际键值不符合已发布的文本或整数类型", "QA_TASK_KEY_TYPE_INVALID", 422)
    return [{key: row[key] for key in spec["fields"]} for row in rows]


def _empty(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _token(value):
    if _empty(value):
        return None
    if type(value) not in (str, int):
        raise unavailable("实际键值不是声明的标量文本或整数", "QA_TASK_KEY_TYPE_INVALID", 422)
    return type(value).__name__, value


def _finding(code, count, ids, message, *, severity="error"):
    return {
        "code": code,
        "count": count,
        "severity": severity,
        "message": message,
        "sampleIds": list(dict.fromkeys(str(value) for value in ids if not _empty(value)))[:SAMPLE_LIMIT],
    }


def _primary(rows, spec, role):
    key = spec["primaryKey"]
    values = Counter(_token(row[key]) for row in rows if not _empty(row[key]))
    missing = sum(row[key] is None for row in rows)
    blanks = sum(isinstance(row[key], str) and not row[key].strip() for row in rows)
    duplicates = sum(count for count in values.values() if count > 1)
    findings = []
    if missing:
        findings.append(_finding("PRIMARY_KEY_NULL", missing, [], f"{role}对象主键存在空值"))
    if blanks:
        findings.append(
            _finding("PRIMARY_KEY_BLANK", blanks, [], f"{role}对象主键存在空白文本，不作为有效身份")
        )
    if duplicates:
        findings.append(
            _finding(
                "PRIMARY_KEY_DUPLICATE",
                duplicates,
                [value for (_, value), count in values.items() if count > 1],
                f"{role}对象主键存在重复",
            )
        )
    return {
        "primaryKeyNulls": missing,
        "primaryKeyBlanks": blanks,
        "primaryKeyDuplicateRows": duplicates,
    }, findings


def _read_evidence(sources, codes):
    def observed(source):
        if not isinstance(source.get("readAt"), str) or not source["readAt"].strip():
            return False
        children = source.get("dataSources") or []
        if children:
            return all(observed(child) for child in children)
        return any(source.get(key) for key in ("table", "index", "datasourceId")) or bool(
            source.get("bindingSignature")
            and type(source.get("dataVersion")) is int
            and source["dataVersion"] > 0
        )

    for code in codes:
        if not any(source.get("objectType") == code and observed(source) for source in sources):
            raise unavailable(
                "读取缺少该对象实际成功的来源证明，不能报告检查完成", "QA_TASK_SOURCE_EVIDENCE_UNAVAILABLE"
            )


async def inspect_relation(session, user, contract, step, reserve_read, row_limit=ROW_LIMIT):
    """Each checkpoint reads current captured rows; relation rereads both sides in one logical snapshot."""
    if (
        not isinstance(contract, dict)
        or contract.get("readMode") != "current"
        or "asOf" in contract
        or "as_of" in contract
    ):
        raise unavailable("本批检查只接受当前读取，不接受历史时点", "QA_TASK_READ_MODE_INVALID", 422)
    if (
        step not in {"source", "target", "relation"}
        or type(row_limit) is not int
        or not 1 <= row_limit <= ROW_LIMIT
    ):
        raise unavailable("检查步骤或行数上限无效", "QA_TASK_STEP_INVALID", 422)
    current = await inspection_contract(session, user, (contract.get("relation") or {}).get("id"))
    if current["fingerprint"] != contract.get("fingerprint"):
        raise unavailable("发布、权限或来源合同已变化，请重新核对任务", "QA_TASK_CONTRACT_CHANGED")
    findings, summary = [], {}
    roles = ("source", "target") if step == "relation" else (step,)
    data = {}
    with source_read.capture(session):
        async with shared_local_reads(session):
            for role in roles:
                data[role] = await _read_object(session, user, current[role], reserve_read, row_limit)
                stats, problems = _primary(data[role], current[role], role)
                findings.extend(problems)
                if step == "relation":
                    summary.update(
                        {role + name[0].upper() + name[1:]: value for name, value in stats.items()}
                    )
                    summary[role + "Rows"] = len(data[role])
                else:
                    summary.update(stats, checkedRows=len(data[role]), objectType=current[role]["objectType"])
            if step in {"target", "relation"}:
                target = current["target"]
                target_values = Counter(
                    _token(row[target["relationKey"]])
                    for row in data["target"]
                    if not _empty(row[target["relationKey"]])
                )
                duplicate_keys = {key for key, count in target_values.items() if count > 1}
                summary["targetKeyDuplicateRows"] = sum(target_values[key] for key in duplicate_keys)
                summary["targetKeyNulls"] = sum(row[target["relationKey"]] is None for row in data["target"])
                summary["targetKeyBlanks"] = sum(
                    isinstance(row[target["relationKey"]], str) and not row[target["relationKey"]].strip()
                    for row in data["target"]
                )
                for suffix in ("Nulls", "Blanks"):
                    if summary["targetKey" + suffix]:
                        findings.append(
                            _finding(
                                "TARGET_KEY_" + ("NULL" if suffix == "Nulls" else "BLANK"),
                                summary["targetKey" + suffix],
                                [],
                                "目标空关联键不参与匹配；不推断目标业务必填约束",
                                severity="info",
                            )
                        )
                if duplicate_keys:
                    findings.append(
                        _finding(
                            "TARGET_KEY_DUPLICATE",
                            summary["targetKeyDuplicateRows"],
                            [
                                row[target["primaryKey"]]
                                for row in data["target"]
                                if _token(row[target["relationKey"]]) in duplicate_keys
                            ],
                            "目标关联键出现重复",
                            severity="error"
                            if current["relation"]["cardinality"] in {"N : 1", "1 : 1"}
                            else "info",
                        )
                    )
            if step == "relation":
                source = current["source"]
                missing = [row for row in data["source"] if row[source["relationKey"]] is None]
                blanks = [
                    row
                    for row in data["source"]
                    if isinstance(row[source["relationKey"]], str) and not row[source["relationKey"]].strip()
                ]
                orphans = [
                    row
                    for row in data["source"]
                    if not _empty(row[source["relationKey"]])
                    and _token(row[source["relationKey"]]) not in target_values
                ]
                summary.update(
                    checkedRows=sum(len(rows) for rows in data.values()),
                    foreignKeyNulls=len(missing),
                    foreignKeyBlanks=len(blanks),
                    orphans=len(orphans),
                )
                if missing:
                    findings.append(
                        _finding(
                            "FOREIGN_KEY_NULL",
                            len(missing),
                            [row[source["primaryKey"]] for row in missing],
                            "源关联字段存在空值",
                            severity="info" if current["relation"]["nullable"] else "error",
                        )
                    )
                if orphans:
                    findings.append(
                        _finding(
                            "RELATION_ORPHAN",
                            len(orphans),
                            [row[source["primaryKey"]] for row in orphans],
                            "当前完整捕获数据中存在无目标匹配的源对象",
                        )
                    )
                if blanks:
                    findings.append(
                        _finding(
                            "FOREIGN_KEY_BLANK",
                            len(blanks),
                            [row[source["primaryKey"]] for row in blanks],
                            "源关联字段为空白文本，不作为有效匹配键",
                            severity="info" if current["relation"]["nullable"] else "error",
                        )
                    )
                if current["relation"]["cardinality"] in {"1 : N", "1 : 1"}:
                    keys = Counter(
                        _token(row[source["relationKey"]])
                        for row in data["source"]
                        if not _empty(row[source["relationKey"]])
                    )
                    duplicates = {key for key, count in keys.items() if count > 1}
                    if duplicates:
                        findings.append(
                            _finding(
                                "SOURCE_KEY_CARDINALITY",
                                sum(keys[key] for key in duplicates),
                                [
                                    row[source["primaryKey"]]
                                    for row in data["source"]
                                    if _token(row[source["relationKey"]]) in duplicates
                                ],
                                "源关联键重复，与已发布关系基数不符",
                            )
                        )
            evidence = source_read.snapshot(session)
    return await verified_result(session, user, current, step, summary, findings, evidence, roles)


async def verified_result(session, user, current, step, summary, findings, evidence, roles):
    latest = await inspection_contract(session, user, current["relation"]["id"])
    if latest["fingerprint"] != current["fingerprint"]:
        raise unavailable("检查期间发布、权限或来源合同已变化，结果不可使用", "QA_TASK_CONTRACT_CHANGED")
    sources = (evidence or {}).get("dataSources", [])
    _read_evidence(sources, {current[role]["objectType"] for role in roles})
    _complete(sources)
    warnings = [
        {
            "code": "REALTIME_FRESHNESS_UNKNOWN",
            "objectType": source.get("objectType"),
            "message": "当前捕获数据可检查，但CDC尚未处于streaming，实时新鲜度未知",
        }
        for source in mirror_sources(sources)
        if source.get("cdc") and source["cdc"].get("phase") != "streaming"
    ]
    summary["status"] = "findings" if any(item["severity"] == "error" for item in findings) else "passed"
    return {
        "step": step,
        "readMode": "current",
        "summary": summary,
        "findings": findings,
        "sources": sources,
        "sourceRead": evidence,
        "consistency": read_consistency(sources),
        "warnings": warnings,
        "contractFingerprint": current["fingerprint"],
    }
