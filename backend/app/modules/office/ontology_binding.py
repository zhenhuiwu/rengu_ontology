"""Explicit read projections for the installed office application's own business records."""

from sqlalchemy import BigInteger, Boolean, String, column, select, table, text

from app.common.sql_guard import GovernedTable
from app.modules.qa.goal_models import GoalProfile
from app.modules.static.models import ObjectStatus, ObjectType

FIELDS = {
    "assets": {
        "code": String(),
        "name": String(),
        "kind": String(),
        "location": String(),
        "health": String(),
        "archived": Boolean(),
    },
    "tickets": {
        "code": String(),
        "asset_code": String(),
        "title": String(),
        "status": String(),
        "priority": String(),
        "assignee": String(),
        "repair_report": String(),
    },
}


async def bindings(session, oid):
    if not await session.scalar(text("SELECT to_regclass('public.qa_goal_profile') IS NOT NULL")):
        return {}
    profile = await session.scalar(select(GoalProfile))
    mapping = (profile.definition or {}).get("nativeObjects", {}) if profile else {}
    result = {}
    for kind, code in mapping.items():
        if kind not in FIELDS:
            continue
        name = "office_business_" + kind
        obj = await session.scalar(
            select(ObjectType).where(ObjectType.code == code, ObjectType.status == ObjectStatus.published)
        )
        if (
            obj is None
            or obj.source_table != name
            or obj.pk_property != "code"
            or obj.datasource_name != "办公业务服务"
        ):
            continue
        types = {**FIELDS[kind], "_row_id": BigInteger(), "ontology_id": BigInteger()}
        source = table(name, *(column(key, type_) for key, type_ in types.items()))
        sql = (
            "SELECT id AS _row_id,ontology_id,code,name,kind,location,health,archived "
            f"FROM public.office_asset WHERE ontology_id={int(oid)}"
            if kind == "assets"
            else "SELECT t.id AS _row_id,t.ontology_id,t.code,a.code AS asset_code,"
            "t.title,t.status,t.priority,t.assignee,t.repair_report "
            "FROM public.office_ticket t JOIN public.office_asset a "
            f"ON a.id=t.asset_id AND a.ontology_id=t.ontology_id WHERE t.ontology_id={int(oid)}"
        )
        result[name] = GovernedTable(
            source,
            code,
            {key: source.c[key] for key in FIELDS[kind]},
            ontology_id=oid,
            write_columns=frozenset(),
            projection=frozenset(FIELDS[kind]),
            source_sql=sql,
            row_identity="_row_id",
        )
    return result
