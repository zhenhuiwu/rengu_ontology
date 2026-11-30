"""Paged, metadata-only source diagnostics plus an explicit governed read probe."""
from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, literal, literal_column, or_, select, type_coerce
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import selectinload

from app.common.auth import CurrentUserDep, check_func
from app.common.context import ViewContextDep
from app.common.ontology import require_ontology_id
from app.common.pagination import Page, PageParamsDep
from app.core.config import get_settings
from app.core.errors import AppError, NotFound, VersionConflict
from app.core.clock import now
from app.db.session import SessionDep
from app.modules.data import external_cdc, external_mirror
from app.modules.data.cdc_router import subscription_status
from app.modules.data.governed_router import authorize, router
from app.modules.data.mirror_overlay import (
    USER_CREATED_KEY,
    USER_DELETED_KEY,
    USER_EDIT_KEY,
    USER_EDIT_META_KEY,
    is_editable_mirror_object,
    mirror_writable_columns,
)
from app.modules.data.models import (
    Datasource,
    ExternalCdcSubscription,
    ExternalMirrorRow,
    ExternalMirrorState,
    ExternalReadBinding,
)
from app.modules.static.models import ObjectType


def _default_overlay(editable: bool) -> dict:
    return {
        'editable': editable,
        'conflictStrategy': 'user_edit_wins' if editable else 'latest_source_ts',
        'editedRows': 0,
        'createdRows': 0,
        'deletedRows': 0,
        'conflictRows': 0,
        'recentConflicts': [],
    }


def health_value(obj, binding, source, state, sub, *, mirror_ready, cdc_ready, overlay=None, worker=None):
    editable = is_editable_mirror_object(obj)
    writable_cols = mirror_writable_columns(obj)
    if source and source.type.value == 'Elasticsearch':
        from app.modules.data.elasticsearch_native import binding_issue
        message = binding_issue(obj, binding, source)
        from app.modules.qa.object_source import primary_property
        primary = primary_property(obj)
        fields = [{'api': p.api_name, 'name': p.display_name, 'source': p.source_column, 'type': p.data_type,
                   'primary': p is primary, 'writable': False} for p in obj.properties if binding and p.source_column in (binding.read_columns or [])
                  and not p.is_sensitive and p.visibility != 'hidden' and not p.transform]
        return {
            'objectId': obj.code, 'api': obj.api_name, 'name': obj.display_name, 'objectVersion': obj.lock_version,
            'source': {'datasourceId': source.code, 'name': source.name, 'type': source.type.value,
                       'objectTable': obj.source_table, 'schema': binding.schema_name if binding else None,
                       'table': binding.table_name if binding else None},
            'binding': {'version': binding.lock_version if binding else None, 'primaryColumn': primary.source_column if primary else None,
                        'declaredUniqueKey': None, 'conflictStrategy': 'latest_source_ts', 'fields': fields},
            'readState': 'blocked' if message else 'ready', 'readMode': 'native', 'factMode': 'native',
            'issues': [{'code': 'ES_BINDING_UNAVAILABLE', 'message': message, 'blocksRead': True}] if message else [],
            'actions': ['open_object', 'configure_binding'],
            'mirror': {'status': 'not_applicable', 'complete': False, 'processed': 0, 'runId': None,
                       'dataCheckedAt': None, 'dataUpdatedAt': None, 'dataPublishedAt': None},
            'cdc': subscription_status(binding, source, None, obj, cdc_ready),
            'overlay': _default_overlay(False),
        }
    issue = external_mirror.mirror_read_issue(obj, binding, source, state)
    if not mirror_ready:
        issue = AppError('镜像存储需要增量升级，请应用 data_0048_mirror_scan_visibility', code='MIRROR_UPGRADE_REQUIRED', status_code=409)
    elif issue is None and not get_settings().qa_readonly_database_url:
        issue = AppError('平台问数只读连接尚未配置', code='MIRROR_READ_CONNECTION_REQUIRED', status_code=409)
    capture = subscription_status(binding, source, sub, obj, cdc_ready, worker)
    cursor = (state.cursor_value or {}) if state else {}
    complete = bool(state and state.complete and cursor.get('deletionsAligned') and not issue)
    issues = [{'code': issue.code, 'message': issue.message, 'blocksRead': True}] if issue else []
    if state and state.error:
        issues.append({'code': 'MIRROR_SCAN_FAILED', 'message': state.error, 'blocksRead': bool(issue)})
    if sub and capture['error']:
        issues.append({'code': capture['errorCode'] or 'CDC_FAILED', 'message': capture['error'], 'blocksRead': False})
    elif sub and sub.enabled and not capture['workerActive']:
        issues.append({'code': 'CDC_HEARTBEAT_STALE', 'message': '未收到近期采集心跳，不能确认增量仍在推进', 'blocksRead': False})
    actions = ['open_object', 'configure_binding', 'history']
    if capture['supported'] and (sub or not (binding and binding.declared_unique_key)):
        actions.append('configure_cdc')
    if (binding and mirror_ready and source and not capture['enabled']
            and (issue is None or issue.code in {'MIRROR_NOT_STARTED', 'MIRROR_BASELINE_PENDING', 'MIRROR_INCOMPLETE', 'MIRROR_STALE'})):
        if state and state.status in ('queued', 'running'):
            actions.append('cancel_mirror')
        else:
            actions.append('resume_mirror' if state and not state.complete and not cursor.get('restartRequired') and cursor.get('scanId')
                           and issue is None else 'restart_mirror')
    primary = None
    if binding:
        from app.modules.qa.object_source import primary_property
        primary = primary_property(obj)
    fields = [{'api': p.api_name, 'name': p.display_name, 'source': p.source_column, 'type': p.data_type,
               'primary': p is primary, 'writable': bool(editable and p.source_column in writable_cols)} for p in obj.properties
              if binding and p.source_column in (binding.read_columns or []) and not p.is_sensitive and p.visibility != 'hidden']
    resolved_overlay = overlay if overlay is not None else _default_overlay(editable)
    return {
        'objectId': obj.code, 'api': obj.api_name, 'name': obj.display_name, 'objectVersion': obj.lock_version,
        'source': {'datasourceId': source.code if source else None, 'name': source.name if source else None,
                   'type': source.type.value if source else None, 'objectTable': obj.source_table,
                   'schema': binding.schema_name if binding else None, 'table': binding.table_name if binding else None},
        'binding': {'version': binding.lock_version if binding else None, 'primaryColumn': primary.source_column if primary else None,
                    'declaredUniqueKey': binding.declared_unique_key if binding else None,
                    'conflictStrategy': 'user_edit_wins' if editable else 'latest_source_ts', 'fields': fields},
        'readState': 'blocked' if issue else 'ready' if complete else 'partial',
        'issues': issues, 'actions': actions,
        'mirror': {'status': state.status if state else 'not_started', 'complete': complete,
                   'processed': state.processed if state else 0, 'runId': state.active_run_id if state else None,
                   'dataCheckedAt': cursor.get('dataCheckedAt'), 'dataUpdatedAt': cursor.get('dataUpdatedAt'),
                   'dataPublishedAt': cursor.get('dataPublishedAt')},
        'cdc': capture,
        'overlay': resolved_overlay,
        'factMode': 'committed_row_images' if capture['installed'] and capture.get('rowImagesAvailable') else
                    'current_row_refresh' if capture['installed'] else 'snapshot',
    }


async def _load_overlay_summaries(session, oid: int, objects: list, *, include_samples: bool = False) -> dict[str, dict]:
    editable_objs = {obj.code: obj for obj in objects if is_editable_mirror_object(obj)}
    if not editable_objs or not hasattr(session, 'execute'):
        return {}
    payload_jsonb = type_coerce(ExternalMirrorRow.payload, JSONB)
    has_edit = payload_jsonb.has_key(USER_EDIT_KEY)
    is_created = payload_jsonb.contains({USER_CREATED_KEY: True})
    is_deleted = payload_jsonb.contains({USER_DELETED_KEY: True})
    has_conflict = func.jsonb_path_exists(
        payload_jsonb, literal_column("'$.__rengu_user_edit_meta__.*.lastSourceValue'::jsonpath")
    )
    rows = (
        await session.execute(
            select(
                ExternalMirrorRow.object_code,
                func.coalesce(
                    func.sum(case((ExternalMirrorRow.is_current & has_edit & ~is_created, 1), else_=0)),
                    0,
                ).label('edited_rows'),
                func.coalesce(
                    func.sum(case((ExternalMirrorRow.is_current & is_created, 1), else_=0)),
                    0,
                ).label('created_rows'),
                func.coalesce(
                    func.sum(case((~ExternalMirrorRow.is_current & is_deleted, 1), else_=0)),
                    0,
                ).label('deleted_rows'),
                func.coalesce(
                    func.sum(case((ExternalMirrorRow.is_current & has_conflict, 1), else_=0)),
                    0,
                ).label('conflict_rows'),
            )
            .where(
                ExternalMirrorRow.ontology_id == oid,
                ExternalMirrorRow.object_code.in_(list(editable_objs)),
            )
            .group_by(ExternalMirrorRow.object_code)
        )
    ).mappings().all()
    summaries = {code: _default_overlay(True) for code in editable_objs}
    for row in rows:
        code = row['object_code']
        summaries[code] = {
            'editable': True,
            'conflictStrategy': 'user_edit_wins',
            'editedRows': int(row['edited_rows'] or 0),
            'createdRows': int(row['created_rows'] or 0),
            'deletedRows': int(row['deleted_rows'] or 0),
            'conflictRows': int(row['conflict_rows'] or 0),
            'recentConflicts': [],
        }
    if include_samples:
        for code, summary in summaries.items():
            if summary['conflictRows'] <= 0:
                continue
            obj = editable_objs[code]
            writable = mirror_writable_columns(obj)
            by_src = {
                p.source_column: (p.api_name, p.display_name)
                for p in obj.properties
                if p.source_column in writable
            }
            sample_payloads = list(
                await session.scalars(
                    select(ExternalMirrorRow.payload)
                    .where(
                        ExternalMirrorRow.ontology_id == oid,
                        ExternalMirrorRow.object_code == code,
                        ExternalMirrorRow.is_current.is_(True),
                        has_conflict,
                    )
                    .order_by(ExternalMirrorRow.id.desc())
                    .limit(6)
                )
            )
            samples = []
            for pl in sample_payloads:
                meta_map = pl.get(USER_EDIT_META_KEY) if isinstance(pl, dict) else None
                if not isinstance(meta_map, dict):
                    continue
                for col, meta in meta_map.items():
                    if col in by_src and isinstance(meta, dict) and 'lastSourceValue' in meta:
                        api_name, display_name = by_src[col]
                        samples.append({
                            'field': api_name,
                            'name': display_name,
                            'runId': meta.get('runId') if isinstance(meta.get('runId'), str) else None,
                            'editedAt': meta.get('editedAt') if isinstance(meta.get('editedAt'), str) else None,
                        })
                        if len(samples) >= 6:
                            break
                if len(samples) >= 6:
                    break
            summary['recentConflicts'] = samples
    return summaries


async def health_rows(session, objects, *, include_conflict_samples: bool = False):
    oid = require_ontology_id(session)
    codes = [obj.code for obj in objects]
    from app.modules.data.object_composition import external_composition_available
    from sqlalchemy.orm import undefer
    with_composition = bool(codes) and await external_composition_available(session)
    mirror_ready = await external_mirror.scan_schema_ready(session)
    cdc_ready = await external_cdc.schema_ready(session)
    stmt = select(ExternalReadBinding).where(ExternalReadBinding.ontology_id == oid, ExternalReadBinding.object_code.in_(codes))
    if with_composition:
        stmt = stmt.options(undefer(ExternalReadBinding.supplementary))
    bindings = {b.object_code: b for b in await session.scalars(stmt)} if codes else {}
    composed = {code for code, binding in bindings.items() if with_composition and binding.supplementary}
    if composed:
        from app.common.sql_guard import ensure_governed_tables
        await ensure_governed_tables(session)
    required = {b.datasource_code for b in bindings.values()} | {obj.datasource_name for obj in objects if obj.datasource_name}
    sources = list(await session.scalars(select(Datasource).where(Datasource.ontology_id == oid,
        or_(Datasource.code.in_(required), Datasource.name.in_(required))))) if required else []
    states = {s.object_code: s for s in await session.scalars(select(ExternalMirrorState).where(
        ExternalMirrorState.ontology_id == oid, ExternalMirrorState.object_code.in_(codes)))} if codes and mirror_ready else {}
    subs = {s.object_code: s for s in await session.scalars(select(ExternalCdcSubscription).where(
        ExternalCdcSubscription.ontology_id == oid, ExternalCdcSubscription.object_code.in_(codes)))} if codes and cdc_ready else {}
    overlays = await _load_overlay_summaries(session, oid, objects, include_samples=include_conflict_samples) if codes and mirror_ready else {}
    from app.jobs.observability import scheduler_observation
    worker = await scheduler_observation(session, 'cdc') if subs else None
    result = []
    for obj in objects:
        binding = bindings.get(obj.code)
        matches = [s for s in sources if (s.code == binding.datasource_code if binding else obj.datasource_name in (s.code, s.name))]
        source = matches[0] if len(matches) == 1 else None
        health = health_value(obj, binding, source, states.get(obj.code), subs.get(obj.code),
                              mirror_ready=mirror_ready, cdc_ready=cdc_ready, overlay=overlays.get(obj.code),
                              worker=worker)
        if obj.code in composed and obj.code not in session.info.get("composition_templates", {}):
            issue = session.info.get("mirror_composition_issues", {}).get(obj.code, "多来源对象未能建立有效的受控读取绑定")
            health["readState"] = "blocked"
            health["issues"].append({"code": "COMPOSITION_BINDING_UNAVAILABLE", "message": issue, "blocksRead": True})
        result.append(health)
    return result


def current_only(ctx):
    if ctx.ver or ctx.preview_as:
        raise AppError('同步诊断使用当前工作空间配置，请返回当前版本查看', code='SYNC_CURRENT_ONLY', status_code=409)


@router.get('/datasources/{ds_id}/sync-status', response_model=Page[dict])
async def datasource_sync_status(ds_id: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep,
                                 page: PageParamsDep, kw: str = Query(default='', max_length=100)):
    authorize(user)
    current_only(ctx)
    oid = require_ontology_id(session)
    source = await session.scalar(select(Datasource).where(Datasource.ontology_id == oid, Datasource.code == ds_id))
    if source is None:
        raise NotFound('数据连接不存在')
    filters = [ObjectType.ontology_id == oid, ObjectType.datasource_name.in_((source.code, source.name))]
    if kw.strip():
        filters.append(or_(*(column.icontains(kw.strip(), autoescape=True)
                             for column in (ObjectType.code, ObjectType.display_name, ObjectType.source_table))))
    total = await session.scalar(select(func.count()).select_from(ObjectType).where(*filters)) or 0
    actual = page.clamp(total)
    objects = list(await session.scalars(select(ObjectType).where(*filters).order_by(ObjectType.code)
                                        .offset(actual.offset).limit(actual.size).options(selectinload(ObjectType.properties))))
    return Page[dict].of(await health_rows(session, objects), total, actual)


async def one_health(session, user, code):
    authorize(user)
    oid = require_ontology_id(session)
    obj = await session.scalar(select(ObjectType).where(ObjectType.ontology_id == oid, ObjectType.code == code)
                               .options(selectinload(ObjectType.properties)))
    if obj is None:
        raise NotFound('对象类型不存在')
    return (await health_rows(session, [obj], include_conflict_samples=True))[0]


@router.get('/external-read-bindings/{code}/health')
async def object_health(code: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    current_only(ctx)
    return await one_health(session, user, code)


class ReadProbeIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: int = Field(ge=1)


@router.post('/external-read-bindings/{code}/health/read-probe')
async def read_probe(code: str, body: ReadProbeIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.common.sql_guard import ensure_governed_tables, governed_tables
    from app.modules.qa.explore_api import ExploreIn, _bind, _governance_access

    current_only(ctx)
    before = await one_health(session, user, code)
    if before['binding']['version'] != body.version:
        raise VersionConflict()
    if before['readState'] == 'blocked':
        first = next(i for i in before['issues'] if i['blocksRead'])
        raise AppError(first['message'], code=first['code'], status_code=409)
    check_func(user, 'object-search', 'view')
    session.info["composition_viewer"] = user
    await ensure_governed_tables(session)
    if not any(g.object_type == code for g in governed_tables(require_ontology_id(session), session).values()):
        raise AppError('对象未进入当前受控查询目录，请核对读取授权与镜像', code='MIRROR_QUERY_UNAVAILABLE', status_code=409)
    _, bound = await _bind(session, code, allow_dm=True)
    if bound is None or bound.source is None or bound.source.is_dm:
        raise AppError('镜像查询绑定不可用，未退回源库读取', code='MIRROR_QUERY_UNAVAILABLE', status_code=409)
    await _governance_access(session, user, bound, ExploreIn(size=1, with_facets=False))
    statement = (await bound.stmt(user)).with_only_columns(literal(1), maintain_column_froms=True).limit(1)
    async with bound.read(session) as reader:
        found = (await reader.execute(statement)).first() is not None
    version = await session.scalar(select(ExternalReadBinding.lock_version).where(
        ExternalReadBinding.ontology_id == require_ontology_id(session), ExternalReadBinding.object_code == code))
    if version != body.version:
        raise VersionConflict()
    return {'ok': True, 'hasVisibleRows': found, 'checkedAt': now(), 'bindingVersion': body.version,
            'readState': before['readState'], 'message': '读取成功' if found else '读取成功，当前权限下没有记录'}
