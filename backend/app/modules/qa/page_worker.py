"""QA page scheduler: python -m app.modules.qa.page_worker."""

# ruff: noqa: E402

import asyncio
import sys
from pathlib import Path

if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[3] / ".env", override=False)

import procrastinate

from app.core.config import get_settings
from app.db import models as _models  # noqa: F401
from app.db.session import dispose_engine
from app.jobs.recovery import ReliableApp
from app.modules.biz import governance as _governance  # noqa: F401
from app.modules.qa import page_schedule

QUEUE = page_schedule.QUEUE


def build_app():
    url = get_settings().database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    app = ReliableApp(
        connector=procrastinate.PsycopgConnector(conninfo=url, min_size=1, max_size=4),
        worker_defaults={"queues": [QUEUE], "concurrency": 1, "shutdown_graceful_timeout": 5},
    )
    page_schedule.register(app)
    return app


app = build_app()


async def main():
    try:
        async with app.open_async():
            await app.run_worker_async()
    finally:
        await dispose_engine()


if __name__ == "__main__":
    from app.core.logging import setup_logging

    setup_logging(get_settings().log_level)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
