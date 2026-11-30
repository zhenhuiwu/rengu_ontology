"""Serialize a conversation across commits without reserving a physical connection."""
import asyncio
import json
from contextlib import asynccontextmanager, suppress
from uuid import uuid4

from sqlalchemy import event, select, text

from app.db.session import get_aux_sessionmaker
from app.jobs.scope import scoped_sessions
from app.modules.qa.queue_models import AssistantMessage


class LeaseLost(RuntimeError):
    pass


MATCH = "ontology_id=:oid AND thread_key=:thread AND owner=:owner"


async def _change(statement, params):
    async with get_aux_sessionmaker()() as session:
        session.info["ontology_id"] = params["oid"]
        async with session.begin():
            return (await session.execute(text(statement), params)).rowcount


@asynccontextmanager
async def delivery_session(oid, code):
    async with scoped_sessions(oid, worker=False)() as session:
        thread = (await session.execute(select(
            AssistantMessage.created_by, AssistantMessage.channel, AssistantMessage.conversation_id,
        ).where(AssistantMessage.code == code))).one_or_none()
        await session.rollback()
        if thread is None:
            yield None
            return
        params = {"oid": oid, "thread": json.dumps(list(thread)), "owner": uuid4().hex}
        table = "public.assistant_delivery_lease"
        deadline = "clock_timestamp() + interval '90 seconds'"
        claimed = await _change(f"""INSERT INTO {table} AS lease (ontology_id,thread_key,owner,expires_at)
            VALUES (:oid,:thread,:owner,{deadline})
            ON CONFLICT (ontology_id,thread_key) DO UPDATE
            SET owner=excluded.owner,expires_at=excluded.expires_at WHERE lease.expires_at<=clock_timestamp()""", params)
        if claimed != 1:
            yield None
            return

        def fence(sync):
            if not sync.in_nested_transaction() and not sync.connection().scalar(text(
                f"SELECT 1 FROM {table} WHERE {MATCH} AND expires_at>clock_timestamp() FOR UPDATE"
            ), params):
                raise LeaseLost("消息已由其他消费者接续")

        delivery = asyncio.current_task()

        async def renew():
            try:
                while True:
                    await asyncio.sleep(25)
                    if await _change(f"UPDATE {table} SET expires_at={deadline} WHERE {MATCH} AND expires_at>clock_timestamp()", params) != 1:
                        break
            except Exception:
                pass  # Cease work on an uncertain lease; its next holder reconciles the original request.
            delivery.cancel()

        event.listen(session.sync_session, "before_commit", fence)
        session.info["assistant_delivery"] = True
        heartbeat = asyncio.create_task(renew())
        try:
            yield session
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
            event.remove(session.sync_session, "before_commit", fence)
            await session.rollback()
            await _change(f"DELETE FROM {table} WHERE {MATCH}", params)
