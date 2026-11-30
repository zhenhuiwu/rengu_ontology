from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy import select

from app.common.auth import CurrentUserDep, check_func
from app.core.errors import AppError, Forbidden
from app.db.session import SessionDep
from app.modules.admin.api_keys import require_api_scope
from app.modules.semantics import service
from app.modules.semantics.models import BusinessCondition, ConditionObservation
from app.modules.semantics.schemas import Definition, Evaluation, Maintenance, Version

router = APIRouter(prefix="/business-conditions", tags=["business-conditions"])


@router.get("/fact-maintenance", dependencies=[Depends(require_api_scope("objects:read"))])
async def maintenance_status(session: SessionDep, user: CurrentUserDep):
    from app.modules.semantics.maintenance import status
    return await status(session, user)


@router.put("/fact-maintenance")
async def maintenance_configure(body: Maintenance, session: SessionDep, user: CurrentUserDep):
    human_editor(user)
    from app.modules.semantics.maintenance import configure
    return await configure(session, user, body.enabled, body.expected_version)


@router.get("/{code}/facts", dependencies=[Depends(require_api_scope("objects:read"))])
async def maintained_facts(code: str, session: SessionDep, user: CurrentUserDep,
                           after: int = Query(0, ge=0), size: int = Query(20, ge=1, le=50)):
    from app.modules.semantics.maintenance import facts
    return await facts(session, user, code, after=after, size=size)


def human_editor(user):
    from app.common.auth import can_author_ontology

    check_func(user, "rules", "manage")
    if user.ontology_role not in ("owner", "editor"):
        raise Forbidden("当前本体成员身份不可编辑业务条件")
    if not can_author_ontology(user):
        raise Forbidden("业务条件的编辑与发布使用正常登录的建模账号或具备 ontology:build 权限的用户密钥")


@router.get("", dependencies=[Depends(require_api_scope("meta:read"))])
async def listing(
    session: SessionDep,
    user: CurrentUserDep,
    q: str = Query("", max_length=120),
    after: int = Query(0, ge=0),
    object_type: str | None = Query(None, alias="objectType"),
    retired: bool = False,
):
    check_func(user, "rules", "view")
    statement = select(BusinessCondition).where(
        BusinessCondition.id > after, BusinessCondition.retired == retired
    )
    if q:
        statement = statement.where(BusinessCondition.name.contains(q, autoescape=True))
    if object_type:
        statement = statement.where(BusinessCondition.object_code == object_type)
    rows = list(await session.scalars(statement.order_by(BusinessCondition.id).limit(26)))
    items = []
    for row in rows[:25]:
        try:
            await service.compile_definition(session, user, row.draft, root=row.code, inactive_refs=True)
        except AppError as error:
            if error.status_code in (403, 404):
                continue
            # Invalidated dependencies remain visible to their authorized editor.
            from app.modules.qa import resource_catalog

            await resource_catalog.definition(session, user, "objects", row.object_code)
        item = service.public(row)
        if row.published_version and row.enabled:
            from app.modules.semantics.contracts import expression, resolve
            try:
                expression(await resolve(session, row.code, row.published_version, row.object_code, user=user), "Object")
                item["inlineBinding"] = True
            except AppError:
                item["inlineBinding"] = False
        items.append(item)
    return {"items": items, "nextAfter": rows[24].id if len(rows) > 25 else None}


@router.get("/{code}/objects", dependencies=[Depends(require_api_scope("objects:read"))])
async def object_choices(
    code: str,
    session: SessionDep,
    user: CurrentUserDep,
    q: str = Query("", max_length=100),
    page: int = Query(1, ge=1),
):
    from app.modules.qa import goal_reads, resource_catalog

    check_func(user, "rules", "view")
    row = await service.row_for(session, code)
    metadata = await resource_catalog.definition(session, user, "objects", row.object_code)
    title = next((p["api"] for p in metadata["properties"] if p.get("title") and isinstance(p.get("api"), str)), None)
    if not isinstance(title, str):
        primary = metadata.get("primaryKey")
        title = primary if isinstance(primary, str) and primary else next(
            (p["api"] for p in metadata["properties"] if isinstance(p.get("api"), str)), None
        )
    if not isinstance(title, str):
        return {"items": [], "nextPage": None}
    try:
        result = await goal_reads.objects(
            session, user, {"objectType": row.object_code, "fields": [title], "kw": q, "page": page, "size": 20}
        )
    except AppError as error:
        if error.code == "DATA_NOT_CONFIGURED":
            return {"items": [], "nextPage": None}
        raise
    return {
        "items": [
            {
                "id": str(item[result["primaryKey"]]),
                "name": str(item.get(title) or item[result["primaryKey"]]),
            }
            for item in result["rows"]
        ],
        "nextPage": result.get("nextPage"),
    }


@router.post("")
async def create(
    body: Definition,
    session: SessionDep,
    user: CurrentUserDep,
    key: str | None = Header(
        None, alias="Idempotency-Key", min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$"
    ),
):
    human_editor(user)
    return await service.save(session, user, body, key=key)


@router.put("/{code}")
async def edit(code: str, body: Definition, session: SessionDep, user: CurrentUserDep):
    human_editor(user)
    return await service.save(session, user, body, code)


@router.post("/{code}/publish")
async def publish(code: str, body: Version, session: SessionDep, user: CurrentUserDep):
    human_editor(user)
    return await service.publish(session, user, code, body.expected_version)


@router.post("/{code}/enable")
async def enable(code: str, body: Version, session: SessionDep, user: CurrentUserDep):
    human_editor(user)
    return await service.set_enabled(session, user, code, body.expected_version, enabled=True)


@router.post("/{code}/disable")
async def disable(code: str, body: Version, session: SessionDep, user: CurrentUserDep):
    human_editor(user)
    return await service.set_enabled(session, user, code, body.expected_version)


@router.delete("/{code}")
async def remove(
    code: str,
    session: SessionDep,
    user: CurrentUserDep,
    expected_version: int = Query(..., ge=1, alias="expectedVersion"),
):
    human_editor(user)
    return await service.set_enabled(session, user, code, expected_version, retired=True)


@router.post("/{code}/evaluate", dependencies=[Depends(require_api_scope("objects:read"))])
async def evaluate(code: str, body: Evaluation, session: SessionDep, user: CurrentUserDep):
    return await service.evaluate(session, user, code, body.version, body.object_id)


@router.get("/{code}/observations", dependencies=[Depends(require_api_scope("objects:read"))])
async def observations(code: str, session: SessionDep, user: CurrentUserDep):
    check_func(user, "rules", "view")
    rows = list(
        await session.scalars(
            select(ConditionObservation)
            .where(
                ConditionObservation.condition_code == code,
                ConditionObservation.actor == user.id,
                ConditionObservation.purpose.is_not_distinct_from(session.info.get("data_purpose")),
            )
            .order_by(ConditionObservation.id.desc())
            .limit(20)
        )
    )
    output = []
    for row in rows:
        await service.snapshot(session, user, code, row.condition_version, inactive=True)
        from app.modules.qa import resource_catalog

        metadata = await resource_catalog.definition(session, user, "objects", row.object_code)
        allowed_fields = {
            p["api"] for p in metadata["properties"] if p.get("governanceMask", "none") == "none"
        }
        saved_fields = {key for key, fact in row.result.get("facts", {}).items() if fact.get("field") == key}
        if not saved_fields <= allowed_fields:
            continue
        definition = await service.snapshot(session, user, code, row.condition_version, inactive=True)
        validation_issue = None
        try:
            await service.compile_definition(session, user, definition, root=code, inactive_refs=True)
        except AppError as error:
            if error.status_code in (401, 403, 404):
                continue
            if error.status_code >= 500:
                raise
            if row.result.get("globalDependencyObjectTypes"):
                continue
            validation_issue = error.message
        from app.modules.qa.goal_reads import objects

        visible = await objects(
            session,
            user,
            {
                "objectType": row.object_code,
                "objectIds": [row.object_id],
                "fields": sorted(saved_fields) or [metadata["primaryKey"]],
                "size": 1,
            },
        )
        if not visible.get("rows"):
            continue
        validity, reason = service.observation_validity(row, metadata)
        if validation_issue:
            validity, reason = "invalidated", validation_issue
        codes = row.result.get("conditionCodes", [code])
        enabled = set(
            await session.scalars(
                select(BusinessCondition.code).where(
                    BusinessCondition.code.in_(codes),
                    BusinessCondition.enabled.is_(True),
                    BusinessCondition.retired.is_(False),
                )
            )
        )
        if set(codes) - enabled:
            validity, reason = "invalidated", "依赖的业务条件已停用或删除，需要重新核验"
        output.append(
            {
                "id": row.code,
                "result": row.result,
                "observedAt": row.observed_at.isoformat(),
                "validity": validity,
                "reason": reason,
                "meaning": "保留当时证据；需重新核验才能声明当前仍成立",
            }
        )
    return {"items": output}
