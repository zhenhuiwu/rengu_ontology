"""Explicit queue metadata grants and indexes, without consuming any work."""

import argparse
import asyncio
from pathlib import Path
import sys

OPERATIONS_GRANTS = """
GRANT USAGE ON SCHEMA public TO rengu_ontology_scoped;
GRANT SELECT, UPDATE ON public.procrastinate_jobs, public.procrastinate_workers TO rengu_ontology_scoped;
GRANT SELECT, INSERT ON public.procrastinate_events TO rengu_ontology_scoped;
GRANT USAGE, SELECT ON SEQUENCE public.procrastinate_events_id_seq TO rengu_ontology_scoped;
GRANT USAGE ON TYPE public.procrastinate_job_status, public.procrastinate_job_event_type TO rengu_ontology_scoped;
GRANT EXECUTE ON FUNCTION public.procrastinate_finish_job_v1(bigint,public.procrastinate_job_status,boolean)
TO rengu_ontology_scoped;
CREATE INDEX IF NOT EXISTS ix_procrastinate_events_ops_recent
ON public.procrastinate_events(at,job_id) WHERE type IN ('succeeded','failed','cancelled','aborted');
"""


async def prepare_queue_operations(connector):
    async with connector.pool.connection() as connection, connection.transaction():
        await connection.execute("SET LOCAL lock_timeout='2000ms'")
        await connection.execute("SET LOCAL statement_timeout='15000ms'")
        await connection.execute(OPERATIONS_GRANTS)


async def main(install_schema=False):
    import procrastinate
    from app.core.config import get_settings

    url = get_settings().database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    app = procrastinate.App(connector=procrastinate.PsycopgConnector(conninfo=url, min_size=1, max_size=1))
    async with app.open_async():
        row = await app.connector.execute_query_one_async(
            query="SELECT to_regclass('public.procrastinate_jobs') IS NOT NULL AS installed")
        if not row["installed"]:
            if not install_schema:
                raise RuntimeError("队列结构尚未安装，请先使用--install-schema")
            await app.schema_manager.apply_schema_async()
        await prepare_queue_operations(app.connector)
    print("队列运维授权与索引已就绪。", flush=True)


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)
    parser = argparse.ArgumentParser(description="仅准备队列运维结构、授权与索引。")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare", action="store_true")
    mode.add_argument("--install-schema", action="store_true")
    arguments = parser.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main(arguments.install_schema))
