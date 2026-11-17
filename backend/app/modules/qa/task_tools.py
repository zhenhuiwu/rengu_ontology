"""Small current-data tools for the goal agent; no SQL or code input."""

from typing import Annotated, Literal

from pydantic import ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.common import source_read
from app.common.auth import check_func, row_filter
from app.common.row_filter import is_deny_all
from app.core.errors import AppError
from app.core.schema import ApiModel
from app.modules.data.external_mirror import mirror_sources, read_consistency
from app.modules.qa import task_checks as checks
from app.modules.qa.explore_api import ExploreIn, _governance_access, _object_order, _out
from app.modules.qa.object_source import primary_property
from app.modules.qa.readonly import shared_local_reads
from app.modules.static.models import ObjectStatus, ObjectType

Code = Annotated[str, Field(min_length=1, max_length=64, strict=True, pattern=r"^[^\x00]+$")]


class ReadObjectsIn(ApiModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["read_objects"] = "read_objects"
    object_type: Code
    fields: list[Code] = Field(min_length=1, max_length=12)
    filters: dict = Field(default_factory=dict)
    object_ids: list[str | int] = Field(default_factory=list, max_length=50)
    purpose: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def unique_fields(self):
        if len(self.fields) != len(set(self.fields)):
            raise ValueError("读取字段不能重复")
        if any(
            type(value) not in (str, int) or not 1 <= len(str(value)) <= 64 or "\x00" in str(value)
            for value in self.object_ids
        ):
            raise ValueError("对象编号须为有界文本或整数")
        return self


async def read_objects(session, user, args, reserve_read, row_limit=200):
    try:
        body = ReadObjectsIn.model_validate(args)
    except ValidationError:
        raise AppError(
            "对象读取工具参数无效或含未支持字段", code="QA_TASK_TOOL_INVALID", status_code=422
        ) from None
    if type(row_limit) is not int or not 1 <= row_limit <= 200:
        raise AppError("对象读取上限无效", code="QA_TASK_TOOL_INVALID", status_code=422)
    check_func(user, "object-search", "view")
    obj = await session.scalar(
        select(ObjectType)
        .where(ObjectType.code == body.object_type, ObjectType.status == ObjectStatus.published)
        .options(selectinload(ObjectType.properties))
        .execution_options(populate_existing=True)
    )
    primary = primary_property(obj) if obj else None
    scope = await row_filter(user, body.object_type)
    if primary is None or is_deny_all(scope):
        raise AppError("对象或其主键当前不可读取", code="QA_TASK_ACCESS_REVOKED", status_code=403)
    fields = list(dict.fromkeys([primary.api_name, *body.fields]))
    spec = {"objectType": body.object_type, "fields": fields}
    bound = await checks._bound(session, user, spec)
    query = ExploreIn(filters=body.filters, with_facets=False)
    bound.check(query.filters, "筛选")
    await _governance_access(session, user, bound, query, property_keys=fields)
    metadata = (
        getattr(bound.source, "source_metadata", None) or getattr(bound.source, "mirror_metadata", None) or {}
    )
    if getattr(bound.source, "storage_kind", None) == "mirror" and not list(mirror_sources([metadata])):
        raise AppError("镜像缺少完整来源证明", code="QA_TASK_SOURCE_INCOMPLETE", status_code=409)
    checks._complete([metadata])
    statement = bound.where(await bound.stmt(user), query)
    if body.object_ids:
        statement = statement.where(
            bound.id_col.in_([bound.id_value(str(value)) for value in body.object_ids])
        )
    statement = statement.with_only_columns(
        *[bound.cols[key].label(key) for key in fields], maintain_column_froms=True
    )
    statement = _object_order(statement, bound, None)
    await reserve_read()
    with source_read.capture(session):
        async with shared_local_reads(session), bound.read(session) as reader:
            total = (
                await reader.execute(select(func.count()).select_from(statement.order_by(None).subquery()))
            ).scalar_one()
            if total > row_limit:
                raise AppError("对象读取超过完整结果上限", code="QA_TASK_ROW_LIMIT", status_code=422)
            rows = (await reader.execute(statement.limit(row_limit))).mappings().all()
            if len(rows) != total:
                raise AppError("对象读取不完整，不能当作完整结果", code="QA_TASK_ROW_LIMIT", status_code=422)
            evidence = source_read.snapshot(session)
    sources = (evidence or {}).get("dataSources", [])
    checks._complete(sources)
    checks._read_evidence(sources, {body.object_type})
    warnings = []
    if scope is not None:
        warnings.append(
            {"code": "PARTIAL_VISIBILITY", "message": "结果仅包含当前身份获授权的行，不能代表对象全量"}
        )
    if any(
        source.get("cdc") and source["cdc"].get("phase") != "streaming" for source in mirror_sources(sources)
    ):
        warnings.append(
            {"code": "REALTIME_FRESHNESS_UNKNOWN", "message": "仅核对当前捕获数据，CDC实时新鲜度未知"}
        )
    return {
        "objectType": body.object_type,
        "primaryKey": primary.api_name,
        "fields": fields,
        "rows": [{key: _out(row[key], bound.props[key].data_type) for key in fields} for row in rows],
        "total": total,
        "complete": True,
        "visibility": "all" if scope is None else "scoped",
        "sources": sources,
        "sourceRead": evidence,
        "consistency": read_consistency(sources),
        "warnings": warnings,
        "readMode": "current",
    }


async def inspect_relation(session, user, args, reserve_read, *, aggregate=False):
    if (
        not isinstance(args, dict)
        or set(args) - {"kind", "relationId", "purpose"}
        or args.get("kind", "inspect_relation") != "inspect_relation"
    ):
        raise AppError("关系检查工具参数无效", code="QA_TASK_TOOL_INVALID", status_code=422)
    contract = await checks.inspection_contract(session, user, args.get("relationId"))
    if aggregate:
        from app.modules.qa.quality_sql_checks import inspect_relation as aggregate_relation

        result = await aggregate_relation(session, user, contract, reserve_read)
    else:
        result = await checks.inspect_relation(session, user, contract, "relation", reserve_read)
    for finding in result.get("findings", []):
        code = finding.get("code", "")
        role = (
            "target"
            if code.startswith("TARGET_") or finding.get("message", "").startswith("target对象")
            else "source"
        )
        finding["sampleIdentity"] = {
            "role": role,
            "objectType": contract[role]["objectType"],
            "property": contract[role]["primaryKey"],
        }
    return {
        **result,
        "relationId": contract["relation"]["id"],
        **{
            role: {key: contract[role][key] for key in ("objectType", "primaryKey", "relationKey")}
            for role in ("source", "target")
        },
        "sampleIdMeaning": "sampleIds是sampleIdentity指定对象的主键；补查使用objectIds，不能当作关联键取值",
    }
