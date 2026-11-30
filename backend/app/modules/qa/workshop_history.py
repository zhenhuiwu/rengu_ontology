"""Bind Workshop reads to captured data at an ontology release's publication time."""

from sqlalchemy import select

from app.common.ontology import require_ontology_id
from app.common.sql_guard import ensure_governed_tables, governed_tables
from app.core.errors import AppError, NotFound
from app.modules.data.mirror_history import historical_source
from app.modules.governance.policy import enforce
from app.modules.ontology_algebra.bitemporal import bitemporal_historical_source
from app.modules.qa.explore_api import Bound
from app.modules.qa.object_source import object_definition, primary_property
from app.modules.qa.resource_catalog import definition
from app.modules.static.lineage import identity
from app.modules.static.models import LinkType


class WorkshopHistoryUnavailable(AppError):
    status_code = 409
    code = "WORKSHOP_HISTORY_UNAVAILABLE"


class WorkshopHistory:
    def __init__(self, release):
        self.release = release
        self.as_of = release.published_at
        self.recorded_objects = set()

    async def bind(self, session, user, code):
        await enforce(session, user, [identity("object", code)], "read")
        try:
            published = await object_definition(session, code, self.release.ver)
            current = await object_definition(session, code)
        except NotFound as exc:
            raise WorkshopHistoryUnavailable("该版本与当前可用定义没有共同的已发布对象") from exc

        primary = primary_property(published)
        current_primary = primary_property(current)
        if (not primary or not current_primary or primary.api_name != current_primary.api_name
                or (published.datasource_name, published.source_table) != (current.datasource_name, current.source_table)):
            raise WorkshopHistoryUnavailable("该版本的主键或来源与当前可用绑定不一致")

        def mapping(prop, *, include_backing: bool):
            return (
                prop.data_type,
                prop.source_column,
                prop.backing_column if include_backing else None,
                prop.transform or "",
                bool(prop.is_sensitive),
                prop.visibility == "hidden",
            )

        current_by_api = {p.api_name: p for p in current.properties}
        for prop in published.properties:
            cur = current_by_api.get(prop.api_name)
            if cur is None:
                raise WorkshopHistoryUnavailable("该版本的对象属性映射与当前可用绑定不一致")
            has_backing = prop.backing_column is not None
            if mapping(cur, include_backing=has_backing) != mapping(prop, include_backing=has_backing):
                raise WorkshopHistoryUnavailable("该版本的对象属性映射与当前可用绑定不一致")
            if not has_backing and cur.backing_column is not None:
                prop.backing_column = cur.backing_column

        await ensure_governed_tables(session)
        ontology_id = require_ontology_id(session)
        local = next((binding for binding in governed_tables(ontology_id, session).values()
                      if binding.object_type == code and binding.projection is not None), None)
        if local is None:
            raise WorkshopHistoryUnavailable("该对象暂无已接入的可回放数据源")
        captured = ((self.release.snapshot or {}).get("objectBindings") or {}).get(code) or {}
        if ((captured.get("table") and captured["table"] != local.name)
                or (captured.get("mainKind") and captured["mainKind"] != local.storage_kind)
                or captured.get("supplementary") or code in session.info.get("supplementary_bindings", {})
                or code in session.info.get("object_compositions", {})):
            raise WorkshopHistoryUnavailable("该版本的来源组合暂无可独立回放的历史")
        scope = {}
        if local.storage_kind == "local" and not local.source_sql:
            if not captured and published.source_table not in (local.name, f"public.{local.name}"):
                raise WorkshopHistoryUnavailable("该版本没有记录此对象的受控表绑定")
            source = await bitemporal_historical_source(session, published, local, self.as_of, recorded_only=True)
            if local.scope_column:
                scope[local.scope_column] = ontology_id
            self.recorded_objects.add(code)
        elif local.storage_kind == "mirror":
            source = await historical_source(session, published, self.as_of, binding_object=current)
        else:
            raise WorkshopHistoryUnavailable("该数据源暂无发布前捕获的历史数据")

        return published, Bound(published, {
            "table": source.table.name, "id": source.id_column, "columns": source.columns, "where": scope,
        }, source, links=local.links)

    async def relation(self, session, user, code):
        current = await definition(session, user, "relations", code)
        saved = ((self.release.snapshot or {}).get("links") or {}).get(code) or {}
        model = await session.scalar(select(LinkType).where(LinkType.code == code))
        if (not model or saved.get("status") != "已发布" or
                (saved.get("from"), saved.get("to"), saved.get("fromProp"), saved.get("toProp"), saved.get("via")) !=
                (model.from_code, model.to_code, model.from_prop, model.to_prop, model.via)):
            raise WorkshopHistoryUnavailable("该关系在所选版本没有兼容的遍历定义")
        return current


def history_gap(error):
    return isinstance(error, WorkshopHistoryUnavailable) or error.code in {
        "HISTORY_NOT_CAPTURED", "HISTORY_CONTRACT_CHANGED", "HISTORY_UNAVAILABLE",
    }
