import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from dotenv import load_dotenv

# 密钥模块只读进程环境变量。这里先把 backend/.env 补进环境，避免已保存的模型密钥解不开。
load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api import include_routers
from app.core.config import get_settings
from app.core.errors import install_error_handlers
from app.core.logging import setup_logging
from app.core.request_id import RequestIdMiddleware
from app.core.telemetry import TelemetryMiddleware, observe_background
from app.db.session import dispose_engine, get_sessionmaker
from app.modules.admin.api_key_calls import ApiKeyCallsMiddleware
from app.modules.data.secrets import check_secret_key
from app.modules.qa.eval.job import recover_interrupted_runs
from app.modules.versioning.sections import load_sections
from app.jobs.observability import process_lifespan


@asynccontextmanager
async def lifespan(_: FastAPI):
    check_secret_key()  # 数据源密码密钥：prod / 真实连接没配就不启动（app/modules/data/secrets.py）
    scheduler = None
    cdc_worker = None
    function_worker = None
    authoring_worker = None
    assistant_queue_worker = None
    embedded_worker = None
    try:
        settings = get_settings()
        await recover_interrupted_runs()
        from app.modules.data.external_mirror import recover_interrupted_mirrors
        await recover_interrupted_mirrors()
        from app.modules.data.mirror_scheduler import loop as mirror_loop
        scheduler = asyncio.create_task(observe_background("mirror", mirror_loop))
        from app.modules.data.external_cdc import loop as cdc_loop
        cdc_worker = asyncio.create_task(observe_background("cdc", cdc_loop))
        if settings.function_jobs_enabled:
            from app.modules.functions.worker import loop as function_loop
            # Share the API pool with foreground requests; dedicated workers retain their own concurrency.
            function_worker = asyncio.create_task(observe_background("functions", lambda: function_loop(concurrency=2)))
        from app.modules.auto_ontology.worker import loop as authoring_loop
        authoring_worker = asyncio.create_task(observe_background("authoring", authoring_loop))
        from app.modules.qa.queue_worker import loop as assistant_queue_loop
        assistant_queue_worker = asyncio.create_task(observe_background("assistant_queue", assistant_queue_loop))
        api_queues: list[str] = []
        api_concurrency = 0
        if settings.embedded_workers_enabled and settings.env != "test":
            from app.jobs.unified_worker import embedded_runtime_loop
            from app.modules.qa.task_health import queue_tag

            embedded_worker = asyncio.create_task(observe_background("unified_runtime", embedded_runtime_loop))
            api_queues = [queue_tag(None, "all", False)]
            api_concurrency = min(settings.goal_worker_concurrency, 2)
        async with process_lifespan("api", queues=api_queues, concurrency=api_concurrency):
            yield
    finally:
        if embedded_worker is not None:
            embedded_worker.cancel()
            with suppress(asyncio.CancelledError):
                await embedded_worker
        if assistant_queue_worker is not None:
            assistant_queue_worker.cancel()
            with suppress(asyncio.CancelledError):
                await assistant_queue_worker
        if authoring_worker is not None:
            authoring_worker.cancel()
            with suppress(asyncio.CancelledError):
                await authoring_worker
        if function_worker is not None:
            function_worker.cancel()
            with suppress(asyncio.CancelledError):
                await function_worker
        if cdc_worker is not None:
            cdc_worker.cancel()
            with suppress(asyncio.CancelledError):
                await cdc_worker
        if scheduler is not None:
            scheduler.cancel()
            with suppress(asyncio.CancelledError):
                await scheduler
        await dispose_engine()


def create_app() -> FastAPI:
    s = get_settings()
    setup_logging(s.log_level)
    app = FastAPI(title=s.app_name, version="0.1.0", lifespan=lifespan)
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(ApiKeyCallsMiddleware)
    app.add_middleware(TelemetryMiddleware)
    install_error_handlers(app)
    include_routers(app)
    load_sections()  # 唯一登记点：app/modules/<模块>/sections.py（幂等）

    @app.get("/healthz", tags=["系统"], summary="存活检查（不查库）")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/readyz", tags=["系统"], summary="就绪检查（查库）")
    async def readyz() -> dict:
        try:
            async with asyncio.timeout(s.ready_timeout_s):
                async with get_sessionmaker()() as session:
                    await session.execute(text("SELECT 1"))
        except Exception:
            return JSONResponse({"status": "unavailable", "db": "unavailable"}, status_code=503)
        return {"status": "ok", "db": "ok"}

    return app


app = create_app()
