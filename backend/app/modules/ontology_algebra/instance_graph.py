"""Explore real ontology instances while keeping both endpoints of every relationship."""

from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import ConfigDict, Field, StringConstraints
from sqlalchemy import Enum as SqlEnum, case, func, select, tuple_
from sqlalchemy.exc import DBAPIError

from app.common.auth import CurrentUserDep, check_func, require_func
from app.common.context import ViewContextDep, readonly_extra
from app.common.source_read import capture, snapshot
from app.core.errors import AppError
from app.core.schema import ApiModel, _tz
from app.db.session import SessionDep
from app.modules.admin.api_keys import require_api_scope
from app.modules.dynamic.models import Alert, AlertLevel, AlertStatus
from app.modules.dynamic.row_scope import scoped_instances
from app.modules.governance.policy import enforce
from app.modules.ontology_algebra.compiler import _load_bound_object
from app.modules.ontology_algebra.federated import field_kind, sources_complete
from app.modules.qa import resource_catalog, service
from app.modules.qa.explore_api import _governance_access
from app.modules.qa.readonly import shared_local_reads
from app.modules.qa.workshop_history import WorkshopHistory
from app.modules.static.explorer import scalar_filter
from app.modules.static.lineage import identity
from app.modules.static.models import DefStatus, LinkType
from app.modules.versioning.repo import ReleaseRepo

router = APIRouter(dependencies=[Depends(require_func("object-search", "view")), Depends(require_api_scope("objects:read"))],
                   tags=["instance-graph"])
MAX_NODES = 300
MAX_EDGES = 1200
MAX_READS = 180
MAX_ROWS = 1000
Code = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[^\x00]+$")]
ObjectId = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r"^[^\x00]+$")]


class GraphModel(ApiModel):
    model_config = ConfigDict(extra="forbid")


class NodeRef(GraphModel):
    object_type: Code
    object_id: ObjectId

    def key(self):
        return self.object_type, self.object_id


class Expansion(GraphModel):
    hops: int = Field(1, ge=1, le=3, strict=True)
    relation_ids: list[Code] | None = Field(None, max_length=64)


class ExpandIn(Expansion):
    seeds: list[NodeRef] = Field(min_length=1, max_length=50)


class PathIn(Expansion):
    hops: int = Field(6, ge=1, le=6, strict=True)
    source: NodeRef
    target: NodeRef


class AlertsIn(GraphModel):
    nodes: list[NodeRef] = Field(max_length=MAX_NODES)


def ref(key):
    return {"objectType": key[0], "objectId": key[1]}


def join_token(value, kind):
    if value is None:
        return None
    value = getattr(value, "value", value)
    try:
        if kind == "number":
            number = Decimal(str(value))
            if number.is_finite() and abs(number.adjusted()) < 10_000:
                return number
        elif kind == "datetime":
            instant = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
            return (instant if instant.tzinfo else instant.replace(tzinfo=_tz())).astimezone(UTC)
        elif kind == "date":
            return value.date() if isinstance(value, datetime) else date.fromisoformat(str(value))
        elif kind == "boolean" and type(value) is bool:
            return value
        elif kind == "string" and isinstance(value, str):
            return value
    except (InvalidOperation, ValueError, OverflowError):
        pass
    raise AppError("关联属性缺少可比较的标量值", code="GRAPH_LINK_TYPE_INVALID", status_code=409)


def filter_value(token, kind):
    if kind == "number":
        return format(token, "f")
    return token.isoformat() if kind in ("date", "datetime") else token


def bind_value(column, value, lookup):
    if isinstance(value, str) and not isinstance(column.type, SqlEnum):
        try:
            if column.type.python_type is str:
                value.encode("utf-8")
                if "\x00" not in value:
                    return value
        except (NotImplementedError, UnicodeEncodeError):
            pass
    return scalar_filter(column, value, lookup)


class Graph:
    def __init__(self, session, user, history=None):
        self.session, self.user, self.history = session, user, history
        self.nodes, self.edges, self.issues = {}, {}, {}
        self.bindings, self.relations = {}, {}
        self.reads = 0

    def issue(self, code, message, relation_id=None):
        self.issues[(code, relation_id)] = {"code": code, "message": message,
                                           **({"relationId": relation_id} if relation_id else {})}

    def result(self):
        return {"nodes": list(self.nodes.values()), "edges": list(self.edges.values()),
                "complete": not self.issues, "issues": list(self.issues.values())}

    async def binding(self, kind):
        if kind not in self.bindings:
            obj, bound, primary = await _load_bound_object(self.session, self.user, kind,
                                                           history=self.history, scope_fields=True)
            self.bindings[kind] = obj.display_name, bound, primary, bound.out[:]
        return self.bindings[kind]

    async def read(self, kind, lookup, values, fields=(), *, relation_id=None, display=False):
        if not values:
            return []
        if self.reads >= MAX_READS:
            self.issue("GRAPH_READ_LIMIT", "已达到本次展开的查询上限，可选择节点继续展开")
            return []
        label, bound, primary, available = await self.binding(kind)
        self.reads += 1
        lookup = lookup or primary
        plain = list(dict.fromkeys([primary, lookup, *fields]))
        if any(key not in available for key in plain):
            raise AppError("关系字段缺少读取权限或可用绑定", code="GRAPH_LINK_FIELDS_UNAVAILABLE", status_code=409)
        title = bound.title if display and bound.title in available else None
        await enforce(self.session, self.user, [identity("property", kind, key) for key in plain], unmasked=True)
        if title and title not in plain:
            resource = identity("property", kind, title)
            if (await enforce(self.session, self.user, [resource]))[resource]["mask"] != "none":
                title = None
        selected = [*plain, title] if title and title not in plain else plain
        bound.out = available[:]
        await _governance_access(self.session, self.user, bound, property_keys=selected)
        column = bound.cols[lookup]
        converted = []
        for value in values:
            try:
                converted.append(bind_value(column, value, lookup))
            except AppError:
                # A value outside the storage column's range cannot match it.
                if lookup == primary and not relation_id:
                    self.issue("GRAPH_INVALID_OBJECT_ID", "部分实例编号与主键类型不符")
                elif field_kind(bound, lookup) != "number":
                    self.issue("GRAPH_LINK_VALUE_INVALID", "部分已发布关系值无法匹配目标属性", relation_id)
        if not converted:
            return []
        limit = MAX_ROWS if relation_id else MAX_NODES
        stmt = (await bound.stmt(self.user)).where(column.in_(converted)).with_only_columns(
            *(bound.cols[key].label(key) for key in selected), maintain_column_froms=True,
        )
        if not getattr(bound.source, "is_elasticsearch", False):
            stmt = stmt.order_by(bound.id_col)
        with capture(self.session):
            try:
                async with bound.read(self.session) as reader:
                    rows = (await reader.execute(stmt.limit(limit + 1))).mappings().all()
            except DBAPIError as error:
                raise AppError("实例来源当前读取失败", code="GRAPH_SOURCE_UNAVAILABLE", status_code=503) from error
            proof = snapshot(self.session) or {}
        if len(rows) > limit:
            self.issue("GRAPH_ROW_LIMIT", "部分关联超过单次展开上限，可继续逐节点探索", relation_id)
        if not sources_complete(proof.get("dataSources", []), [bound]) or (
            self.history and kind in self.history.recorded_objects
        ):
            self.issue("GRAPH_SOURCE_PARTIAL", "部分来源仅提供已留存或尚未完整的数据", relation_id)
        data, ambiguous = {}, set()
        for row in rows[:limit]:
            value = row[primary]
            if value is None:
                self.issue("GRAPH_ID_UNAVAILABLE", "部分实例缺少可读取的唯一主键", relation_id)
                continue
            key = kind, str(getattr(value, "value", value))
            if key in data:
                ambiguous.add(key)
                continue
            title_value = row.get(title) if title else None
            node = {**ref(key), "label": str(title_value) if title_value not in (None, "") else key[1],
                    "objectName": label}
            data[key] = (key, node, row)
        if ambiguous:
            self.issue("GRAPH_OBJECT_AMBIGUOUS", "部分主键对应多条实例，已跳过这些节点", relation_id)
        return [item for key, item in data.items() if key not in ambiguous]

    def issue_for(self, error, relation_id=None):
        if error.status_code in (403, 404):
            return
        from app.modules.qa.task_service import contains_credentials

        message = "部分关系来源当前无法读取" if relation_id else "部分实例来源当前无法读取"
        if error.message and not contains_credentials(error.message):
            message = f"{message}。{error.message}"
        self.issue(error.code, message, relation_id)

    async def seeds(self, refs):
        groups = defaultdict(list)
        for node in refs:
            groups[node.object_type].append(node.object_id)
        found = {}
        for kind, ids in groups.items():
            try:
                for key, node, _ in await self.read(kind, None, list(dict.fromkeys(ids)), display=True):
                    self.nodes[key] = node
                    found[key] = key
            except AppError as error:
                self.issue_for(error)
        if len(found) < sum(len(set(ids)) for ids in groups.values()):
            self.issue("GRAPH_SEED_UNAVAILABLE", "部分入口实例不存在、尚无保留记录或当前不可见")
        return found

    async def relation(self, code):
        if code not in self.relations:
            try:
                await enforce(self.session, self.user, [identity("relation", code)], unmasked=True)
                value = (await self.history.relation(self.session, self.user, code) if self.history else
                         await resource_catalog.definition(self.session, self.user, "relations", code))
            except AppError as error:
                self.issue_for(error, code)
                value = None
            self.relations[code] = value
        return self.relations[code]

    async def directions(self, groups, relation_ids):
        if not groups or self.user.func.get("link-types") not in ("view", "manage") or relation_ids == []:
            return
        if self.history:
            rows = [(code, row.get("from"), row.get("to")) for code, row in
                    sorted((self.history.release.snapshot or {}).get("links", {}).items())
                    if row.get("status") == "已发布" and (row.get("from") in groups or row.get("to") in groups)
                    and (relation_ids is None or code in relation_ids)]
        else:
            query = select(LinkType.code, LinkType.from_code, LinkType.to_code).where(
                LinkType.status == DefStatus.published, (LinkType.from_code.in_(groups) | LinkType.to_code.in_(groups)),
            ).order_by(LinkType.seq, LinkType.id)
            if relation_ids is not None:
                query = query.where(LinkType.code.in_(relation_ids))
            rows = (await self.session.execute(query)).all()
        for code, _, _ in rows:
            if self.reads >= MAX_READS:
                self.issue("GRAPH_READ_LIMIT", "已达到本次展开的查询上限，可选择节点继续展开")
                break
            relation = await self.relation(code)
            if relation:
                source, target = relation["from"], relation["to"]
                if source in groups:
                    yield relation, True, groups[source]
                if target in groups:
                    yield relation, False, groups[target]

    async def neighbors(self, link, forward, source_ids):
        lid = link["id"]
        source, target = (link["from"], link["to"]) if forward else (link["to"], link["from"])
        left, right = (link["fromProp"], link["toProp"]) if forward else (link["toProp"], link["fromProp"])
        _, src, _, _ = await self.binding(source)
        _, dst, _, _ = await self.binding(target)
        if left not in src.cols or right not in dst.cols:
            raise AppError("关系属性未绑定到来源", code="GRAPH_LINK_UNBOUND", status_code=409)
        left_kind, right_kind = field_kind(src, left), field_kind(dst, right)
        incoming = defaultdict(set)
        for key, _, row in await self.read(source, None, source_ids, [left], relation_id=lid):
            token = join_token(row[left], left_kind)
            if token is not None:
                incoming[token].add(key)
        if not incoming:
            return
        if via := link.get("via"):
            bridge_left, bridge_right = (link["viaFromProp"], link["viaToProp"]) if forward else (link["viaToProp"], link["viaFromProp"])
            _, bridge, _, _ = await self.binding(via)
            if bridge_left not in bridge.cols or bridge_right not in bridge.cols:
                raise AppError("中间关系属性未绑定到来源", code="GRAPH_LINK_UNBOUND", status_code=409)
            via_left, via_right = field_kind(bridge, bridge_left), field_kind(bridge, bridge_right)
            if (left_kind, right_kind) != (via_left, via_right):
                raise AppError("中间关系两端属性类型不一致", code="GRAPH_LINK_TYPE_MISMATCH", status_code=409)
            outgoing = defaultdict(set)
            values = [filter_value(token, via_left) for token in incoming]
            for _, _, row in await self.read(via, bridge_left, values, [bridge_right], relation_id=lid):
                token = join_token(row[bridge_right], via_right)
                if token is not None:
                    outgoing[token].update(incoming.get(join_token(row[bridge_left], via_left), []))
            incoming = outgoing
        elif left_kind != right_kind:
            raise AppError("关系两端属性类型不一致", code="GRAPH_LINK_TYPE_MISMATCH", status_code=409)
        values = [filter_value(token, right_kind) for token in incoming]
        for key, node, row in await self.read(target, right, values, relation_id=lid, display=True):
            for origin in sorted(incoming.get(join_token(row[right], right_kind), [])):
                a, b = (origin, key) if forward else (key, origin)
                edge = {"id": resource_catalog.digest([lid, a, b]), "relationId": lid, "label": link["name"],
                        "source": ref(a), "target": ref(b)}
                if key not in self.nodes and len(self.nodes) >= MAX_NODES:
                    self.issue("GRAPH_NODE_LIMIT", "已达到画布单次展开容量，可选择节点继续展开")
                    continue
                if edge["id"] not in self.edges and len(self.edges) >= MAX_EDGES:
                    self.issue("GRAPH_EDGE_LIMIT", "已达到画布单次关系容量，可选择节点继续展开")
                    return
                self.nodes[key] = node
                self.edges[edge["id"]] = edge
                yield origin, key, edge["id"]

    async def level(self, frontier, relation_ids):
        groups = defaultdict(list)
        for kind, code in frontier:
            groups[kind].append(code)
        async for relation, forward, ids in self.directions(groups, relation_ids):
            try:
                async for edge in self.neighbors(relation, forward, ids):
                    yield edge
            except AppError as error:
                self.issue_for(error, relation["id"])


def trace_path(parents, target):
    nodes, edges = [], []
    current = target
    while current is not None:
        nodes.append(ref(current))
        parent, edge = parents[current]
        if edge is not None:
            edges.append(edge)
        current = parent
    return {"nodes": nodes[::-1], "edges": edges[::-1]}


async def graph_context(session, user, ctx):
    _, _, viewer = await service.effective_viewer(session, user, ctx)
    check_func(viewer, "object-search", "view")
    session.info["governance_user"] = viewer
    history = WorkshopHistory(await ReleaseRepo(session).by_ver_or_404(ctx.ver)) if ctx.ver else None
    return Graph(session, viewer, history)


async def read_instance(session, user, object_type, object_id):
    """Check one current target through the same visibility boundary as graph roots."""
    graph = Graph(session, user)
    rows = await graph.read(object_type, None, [object_id], display=True)
    if ("GRAPH_OBJECT_AMBIGUOUS", None) in graph.issues:
        raise AppError("实例主键无法唯一定位", code="GRAPH_OBJECT_AMBIGUOUS", status_code=409)
    return rows[0][1] if rows else None


@router.post("/instance-graph:expand", openapi_extra=readonly_extra("history", "preview"))
async def expand(body: ExpandIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    graph = await graph_context(session, user, ctx)
    async with shared_local_reads(session):
        frontier = list(await graph.seeds(body.seeds))
        seen = set(frontier)
        for _ in range(body.hops):
            following = []
            async for _, target, _ in graph.level(frontier, body.relation_ids):
                if target not in seen:
                    seen.add(target)
                    following.append(target)
            frontier = following
            if not frontier:
                break
    return graph.result()


@router.post("/instance-graph:path", openapi_extra=readonly_extra("history", "preview"))
async def shortest(body: PathIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    graph = await graph_context(session, user, ctx)
    source, target = body.source.key(), body.target.key()
    path = None
    proven = False
    async with shared_local_reads(session):
        visible = await graph.seeds([body.source, body.target])
        if source in visible and target in visible:
            parents = {source: (None, None)}
            frontier = [source]
            proven = source == target
            for depth in range(body.hops):
                if target in parents or not frontier:
                    break
                shorter_covered = depth == 0 or not graph.issues
                following = []
                async for origin, node, edge in graph.level(frontier, body.relation_ids):
                    if node not in parents:
                        parents[node] = (origin, edge)
                        following.append(node)
                frontier = following
                if target in parents:
                    proven = shorter_covered
            if target in parents:
                path = trace_path(parents, target)
    return {**graph.result(), "found": path is not None, "path": path, "shortestProven": proven, "hops": body.hops}


@router.post("/instance-graph:alerts", openapi_extra=readonly_extra("history", "preview"))
async def alerts(body: AlertsIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    graph = await graph_context(session, user, ctx)
    if ctx.ver or graph.user.func.get("alerts") not in ("view", "manage"):
        return {"alerts": [], "available": False, "complete": False}
    async with shared_local_reads(session):
        keys = await graph.seeds(body.nodes)
    if not keys:
        return {"alerts": [], "available": True, "complete": not graph.issues}
    severity = case((Alert.level == AlertLevel.high, 0), (Alert.level == AlertLevel.medium, 1), else_=2)
    newest = (severity, Alert.triggered_at.desc(), Alert.id.desc())
    partition = (Alert.obj_kind, Alert.obj_id)
    query = select(Alert.code, Alert.obj_kind, Alert.obj_id, Alert.status, Alert.level,
                   func.count().over(partition_by=partition).label("total"),
                   func.row_number().over(partition_by=partition, order_by=newest).label("rank")).where(
                       tuple_(*partition).in_(list(keys)), Alert.deleted_at.is_(None),
                       Alert.status.in_((AlertStatus.open, AlertStatus.processing)))
    visible = (await scoped_instances(session, query, graph.user, Alert.obj_kind, Alert.obj_id)).subquery()
    rows = (await session.execute(select(visible).where(visible.c.rank <= 5)
                                  .order_by(visible.c.obj_kind, visible.c.obj_id, visible.c.rank))).all()
    output = {}
    for row in rows:
        key = row.obj_kind, row.obj_id
        item = output.setdefault(key, {**ref(key), "count": row.total, "alerts": []})
        item["alerts"].append({"id": row.code, "title": row.code, "status": row.status.value, "level": row.level.value})
    return {"alerts": list(output.values()), "available": True, "complete": not graph.issues}
