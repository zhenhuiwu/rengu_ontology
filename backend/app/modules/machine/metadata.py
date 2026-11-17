"""Safe machine metadata projections; never expose UI runtime samples or draft/source bodies."""

from sqlalchemy import func, select
from sqlalchemy.orm import raiseload

from app.core.errors import NotFound
from app.core.schema import _fmt_dt_seconds
from app.modules.admin.api_keys import enforce_api_allowlist
from app.modules.functions.models import FnVersion, Function
from app.modules.functions.service import version_order
from app.modules.static.capabilities import capabilities
from app.modules.static.models import DefStatus, LinkType


async def links(session, user, request, *, ver=None):
    catalog = await capabilities(session, user, request, ver=ver)
    visible = {
        obj["id"]: {
            prop["api"] for prop in obj.get("properties", []) if prop.get("governanceMask", "none") == "none"
        }
        for obj in catalog.get("objects", [])
    }
    rows = await session.scalars(
        select(LinkType)
        .where(LinkType.status == DefStatus.published)
        .options(raiseload("*"))
        .order_by(LinkType.seq, LinkType.id)
    )
    return [
        {
            "id": row.code,
            "api": row.api_name or row.code,
            "name": row.display_name,
            "from": row.from_code,
            "to": row.to_code,
            "fromProp": row.from_prop,
            "toProp": row.to_prop,
            "card": row.cardinality.value,
            "nullable": row.nullable,
            "status": row.status.value,
            "desc": row.description,
            "reverse": row.reverse_name,
        }
        for row in rows
        if row.from_prop in visible.get(row.from_code, set())
        and row.to_prop in visible.get(row.to_code, set())
    ]


async def functions(session, user, request):
    return (await capabilities(session, user, request, ver=request.query_params.get("ver"))).get(
        "functions", []
    )


async def function(session, user, request, code):
    enforce_api_allowlist(request, function_type=code)
    for row in await functions(session, user, request):
        if row["id"] == code:
            return row
    raise NotFound("函数不存在、未发布或无权查看")


async def function_versions(session, user, request, code, page):
    current = await function(session, user, request, code)
    fn_id = select(Function.id).where(Function.code == code).scalar_subquery()
    query = select(FnVersion.ver, FnVersion.at).where(FnVersion.function_id == fn_id)
    total = int(await session.scalar(select(func.count()).select_from(query.subquery())) or 0)
    page = page.clamp(total)
    rows = (
        await session.execute(query.order_by(*version_order()).offset(page.offset).limit(page.size))
    ).all()
    return {
        "items": [
            {
                "ver": row.ver,
                "time": _fmt_dt_seconds(row.at),
                "status": "当前" if row.ver == current["version"] else "历史",
            }
            for row in rows
        ],
        "total": total,
        "page": page.page,
        "size": page.size,
    }
