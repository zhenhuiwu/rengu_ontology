"""Return a clean ORM transaction to its pool while a model request is in flight."""
import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import wraps

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


_pause = ContextVar("assistant_model_pause", default=None)


def model_call(fn):
    @wraps(fn)
    async def wrapped(*args, **kwargs):
        pause = _pause.get()
        if pause is None:
            return await fn(*args, **kwargs)
        token = _pause.set(None)
        try:
            async with pause():
                return await fn(*args, **kwargs)
        finally:
            _pause.reset(token)
    return wrapped


@asynccontextmanager
async def model_read_phase(session, resume, *, savepoint=False, enabled=True):
    """Only detach reads. Mutating tool calls and caller-owned snapshots stay atomic."""
    if not enabled or not isinstance(session, AsyncSession) or session.in_nested_transaction():
        if savepoint:
            async with session.begin_nested():
                yield
        else:
            yield
        return
    owner = asyncio.current_task()
    nested = await session.begin_nested() if savepoint else None
    resume_error = None

    @asynccontextmanager
    async def pause():
        nonlocal nested, resume_error
        if resume_error is not None:
            raise resume_error
        if (asyncio.current_task() is not owner or session.new or session.dirty or session.deleted
                or session.get_nested_transaction() is not nested):
            yield
            return
        # Also catches writes flushed before this phase, raw DML and SELECT FOR UPDATE.
        connection = await session.connection()
        if not await connection.scalar(text("SELECT pg_current_xact_id_if_assigned() IS NULL")):
            yield
            return
        had_bindings = session.info.get("governed_loaded") is not None
        if nested is not None:
            await nested.commit()
            nested = None
        await session.commit()
        try:
            yield
        finally:
            try:
                await resume()
                if had_bindings:
                    from app.common.sql_guard import ensure_governed_tables
                    await ensure_governed_tables(session)
            except Exception as error:
                resume_error = error
                raise
            if savepoint:
                nested = await session.begin_nested()

    token = _pause.set(pause)
    try:
        yield
        if resume_error is not None:
            raise resume_error
        if nested is not None:
            await nested.commit()
    except BaseException:
        if nested is not None:
            await nested.rollback()
        raise
    finally:
        _pause.reset(token)
