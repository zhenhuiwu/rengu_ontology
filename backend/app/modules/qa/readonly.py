"""qa 原生只读连接的本体收窄：SET LOCAL ROLE rengu_ontology_scoped + rengu.ontology_id。

ORM 会话由 app/common/ontology 的 after_begin 监听统一降权；qa 自己开的只读连接（问数执行、
评测任务、对象外部源）不走 ORM 会话，在这里补同样的两步。助手放在 qa 模块内（不改公共模块）。

规则：
- 连接账号是 rengu_ontology_scoped 的成员 → SET LOCAL ROLE（事务结束自动复原），RLS 按本体生效；
- 不是成员（外部库没有这个角色，或运维没授）且账号是超级用户 / BYPASSRLS → 拒绝（503），
  否则 RLS 形同虚设；
- 不是成员的普通账号 → 照旧只设 rengu.ontology_id（RLS 策略按它过滤）。
必须在事务里调用（SET LOCAL / set_config(..., true) 只在当前事务有效）。
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AsyncExitStack, aclosing, asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.common.ontology import RUNTIME_ROLE
from app.core.errors import AppError


class LocalReader:
    """Retain the ORM governance preflight when executing through a readonly connection."""
    def __init__(self, session, connection, sources=(), *, actual_sources=None):
        self.session, self.connection, self.sources = session, connection, sources
        self.actual_sources = actual_sources

    async def _authorize(self, statement):
        from app.modules.governance.query_guard import check_orm_read

        await check_orm_read(self.session, statement)
        if self.sources:
            from app.modules.data.external_mirror import validate_read_snapshot

            await validate_read_snapshot(self.session, self.sources)

    def _record(self, statement):
        from app.common.source_read import record, statement_sources
        from app.core.clock import now
        from app.core.schema import _fmt_dt_seconds

        read_at = _fmt_dt_seconds(now())
        sources = self.actual_sources if self.actual_sources is not None else statement_sources(self.session, statement)
        record(self.session, [{**source, "readAt": read_at} for source in sources])

    async def execute(self, statement, *args, **kwargs):
        await self._authorize(statement)
        result = await self.connection.execute(statement, *args, **kwargs)
        self._record(statement)
        return result

    async def stream_rows(self, statement, size):
        await self._authorize(statement)
        if hasattr(self.connection, "stream_rows"):
            async with aclosing(self.connection.stream_rows(statement, size)) as chunks:
                recorded = False
                async for rows in chunks:
                    if not recorded:
                        self._record(statement)
                        recorded = True
                    yield rows
                if not recorded:
                    self._record(statement)
            return
        async with self.connection.stream(statement) as result:
            self._record(statement)
            async for rows in result.mappings().partitions(size):
                yield rows


@asynccontextmanager
async def shared_local_reads(session):
    """Keep one local MVCC snapshot for a logical request, including nested readers."""
    if session.info.get("local_read_stack") is not None:
        yield
        return
    async with AsyncExitStack() as stack:
        session.info["local_read_stack"] = stack
        try:
            yield
        finally:
            for key in ("local_read_stack", "local_read_connection", "local_mirror_snapshot", "es_read_snapshots"):
                session.info.pop(key, None)


async def reset_local_reads(session) -> None:
    """Release cached readonly connections before DDL on tables sampled in the same request."""
    stack = session.info.get("local_read_stack")
    try:
        if stack is not None:
            await stack.aclose()
    finally:
        for key in ("local_read_connection", "local_mirror_snapshot", "es_read_snapshots"):
            session.info.pop(key, None)


@asynccontextmanager
async def local_read(session, connection=None):
    """Use the platform readonly connection, retaining a caller-owned readonly transaction."""
    from app.common.ontology import require_ontology_id
    from app.db.session import QaReadonlyNotConfigured, get_engine, get_qa_readonly_engine
    from app.modules.data.external_mirror import load_read_snapshot

    if session.info.get("scenario_capture") is not None or session.info.get("qa_definition_trial"):
        conn = await session.connection()
        if "local_mirror_snapshot" not in session.info:
            oid = require_ontology_id(session)
            session.info["local_mirror_snapshot"] = oid, await load_read_snapshot(conn, oid)
        yield conn
        return
    async with shared_local_reads(session):
        oid = require_ontology_id(session)
        cached = session.info.get("local_read_connection")
        if cached is not None:
            if cached[0] != oid:
                raise AppError("本地读取快照与当前本体不一致", code="ONTOLOGY_SCOPE_CONFLICT", status_code=409)
            if cached[1].closed or not cached[1].in_transaction():
                raise AppError("本地读取快照已结束，请重新读取", code="READ_SNAPSHOT_UNAVAILABLE", status_code=409)
            yield cached[1]
            return
        owned = connection is None or connection.engine is get_engine()
        if owned:
            stack = session.info["local_read_stack"]
            try:
                engine = get_qa_readonly_engine()
            except QaReadonlyNotConfigured:
                raise AppError("平台只读数据连接未配置", code="QA_EXEC_UNAVAILABLE", status_code=503) from None
            connection = await stack.enter_async_context(engine.connect())
            await stack.enter_async_context(connection.begin())
            await scope_readonly_conn(connection, oid)
        isolation = await connection.get_isolation_level()
        if isolation not in ("REPEATABLE READ", "SERIALIZABLE"):
            raise AppError("本地组合读取需要可重复读事务", code="READ_SNAPSHOT_UNAVAILABLE", status_code=409)
        states = await load_read_snapshot(connection, oid)
        session.info["local_read_connection"] = oid, connection
        session.info["local_mirror_snapshot"] = oid, states
        session.info.pop("governed_loaded", None)
        try:
            yield connection
        finally:
            if not owned:
                session.info.pop("local_read_connection", None)
                session.info.pop("local_mirror_snapshot", None)


class QaScopeUnavailable(AppError):
    status_code = 503
    code = "QA_EXEC_UNAVAILABLE"
    message = "问数只读账号不能是超级用户或绕过行权限，且未授予本体收窄角色"


_PROBE = text(
    "SELECT r.oid IS NOT NULL AS role_exists, "
    "COALESCE(pg_has_role(current_user, r.oid, 'MEMBER'), false) AS is_member, "
    "u.rolsuper, u.rolbypassrls "
    "FROM pg_roles u LEFT JOIN pg_roles r ON r.rolname = :role "
    "WHERE u.rolname = current_user"
)


async def scope_readonly_conn(
    conn: AsyncConnection,
    ontology_id: int,
    *,
    error: Callable[[], Exception] = QaScopeUnavailable,
) -> bool:
    """在 conn 当前事务里收窄到本体。返回是否切换了角色。"""
    if type(ontology_id) is not int or ontology_id <= 0:
        raise AppError("本体工作空间编号无效", code="VALIDATION_FAILED", status_code=422)
    row = (await conn.execute(_PROBE, {"role": RUNTIME_ROLE})).mappings().one()
    switched = bool(row["is_member"])
    if switched:
        await conn.exec_driver_sql(f"SET LOCAL ROLE {RUNTIME_ROLE}")
    elif row["rolsuper"] or row["rolbypassrls"]:
        raise error()
    await conn.execute(
        text("SELECT set_config('rengu.ontology_id', :ontology_id, true)"),
        {"ontology_id": str(ontology_id)},
    )
    return switched
