"""Run the packaged API and static application on the same origin."""

import argparse
import asyncio
from ipaddress import ip_address
import os
from pathlib import Path
import subprocess
import sys
import threading

from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.engine import make_url
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles
import uvicorn


ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend" / "dist"
STATIC_CONTENT_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".wasm": "application/wasm",
}


class ApplicationFiles(StaticFiles):
    async def get_response(self, path, scope):
        file_path = Path(path)
        parts = file_path.parts
        if parts and parts[0] in {"api", "internal"}:
            raise HTTPException(status_code=404)
        try:
            response = await super().get_response(path, scope)
        except HTTPException as error:
            if (error.status_code != 404 or scope["method"] not in {"GET", "HEAD"}
                    or (parts and parts[0] == "assets") or file_path.suffix):
                raise
            response = await super().get_response("index.html", scope)
        if isinstance(response, FileResponse):
            content_type = STATIC_CONTENT_TYPES.get(Path(response.path).suffix.lower())
            if content_type:
                response.headers["Content-Type"] = content_type
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Cache-Control"] = "no-cache"
        return response


class StartupError(Exception):
    pass


def configure():
    sys.path.insert(0, str(BACKEND))
    os.chdir(ROOT)
    if not (ROOT / ".env").is_file():
        raise StartupError("请将 .env.example 复制为 .env，并填写数据库配置。")
    load_dotenv(ROOT / ".env", encoding="utf-8-sig")
    for name in ("RENGU_DATABASE_URL", "RENGU_QA_READONLY_DATABASE_URL"):
        try:
            url = make_url(os.environ.get(name, ""))
        except Exception:
            raise StartupError(f"{name} 未填写或连接地址格式有误。") from None
        if url.drivername != "postgresql+asyncpg" or not (url.host and url.database and url.username):
            raise StartupError(f"{name} 需要 PostgreSQL 的主机、库名及登录账号。")
    try:
        configured_host = os.environ.get("RENGU_BIND_ADDRESS", "127.0.0.1").strip()
        host = "127.0.0.1" if configured_host.lower() == "localhost" else str(ip_address(configured_host))
        port = int(os.environ.get("RENGU_WEB_PORT", "8080"))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise StartupError("监听地址需填写 IP 地址，端口需为 1–65535。") from None
    if not (FRONTEND / "index.html").is_file():
        raise StartupError("缺少前端文件，请完整解压部署包。")
    from app.modules.data.secrets import check_secret_key

    try:
        check_secret_key()
    except Exception:
        raise StartupError("可选配置 RENGU_DS_SECRET_KEY 格式无效。请修正，或直接删除该配置项以使用内置密钥。") from None
    browser_host = "127.0.0.1" if host == "0.0.0.0" else "[::1]" if host == "::" else f"[{host}]" if ":" in host else host
    return host, port, f"http://{browser_host}:{port}/"


async def verify_schema():
    from alembic.script import ScriptDirectory
    from app.db.session import get_engine, get_qa_readonly_engine

    expected = ScriptDirectory(str(BACKEND / "migrations")).get_current_head()
    try:
        async with asyncio.timeout(12), get_engine().connect() as db:
            versions = (await db.execute(text("SELECT version_num FROM public.alembic_version"))).scalars().all()
    except Exception as error:
        raise StartupError(f"无法核对平台数据库（{type(error).__name__}）。请检查连接配置以及是否已导入数据库。") from None
    if versions != [expected]:
        raise StartupError(f"数据库版本与程序不匹配。请核对数据库迁移链尾 {expected}。")
    try:
        async with asyncio.timeout(12), get_qa_readonly_engine().connect() as db:
            await db.execute(text("SELECT 1"))
    except Exception as error:
        raise StartupError(f"问数只读数据库连接失败（{type(error).__name__}）。请检查只读账号配置。") from None


async def await_stop(path):
    if path is None:
        await asyncio.Future()
    while not path.exists():
        await asyncio.sleep(.2)


async def managed_eval():
    """Keep the psycopg consumer on its Windows selector loop in its own process."""
    command = [sys.executable, "-I", "-B", "-u", "-X", "utf8", str(Path(__file__).resolve()), "--managed-qa-eval"]
    retry_seconds = 2
    while True:
        worker = subprocess.Popen(command, stdin=subprocess.PIPE, cwd=ROOT,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            exit_code = await asyncio.to_thread(worker.wait)
        finally:
            # EOF also signals the consumer when the launcher is killed unexpectedly.
            worker.stdin.close()
            try:
                await asyncio.wait_for(asyncio.to_thread(worker.wait), timeout=12)
            except TimeoutError:
                worker.kill()
                await asyncio.to_thread(worker.wait)
        print(f"问答评测进程退出（{exit_code}），{retry_seconds} 秒后恢复。", flush=True)
        await asyncio.sleep(retry_seconds)
        retry_seconds = min(60, retry_seconds * 2)


async def consume_packaged_queue():
    from app.db.dialects import get_adapter
    from app.db.session import get_engine
    from app.modules.qa.eval.worker import main as consume
    from sqlalchemy.ext.asyncio import AsyncSession

    # The EXE and the existing Start-QAEvaluation.cmd share one consumer per database.
    async with get_engine().connect() as connection, AsyncSession(bind=connection) as session:
        async with get_adapter(session).session_lock(connection, "qa.eval.windows.consumer"):
            await consume()


async def eval_until_parent_stops():
    loop = asyncio.get_running_loop()
    finished = asyncio.Event()

    def read_parent():
        sys.stdin.buffer.read(1)
        if not loop.is_closed():
            loop.call_soon_threadsafe(finished.set)

    threading.Thread(target=read_parent, daemon=True).start()

    stopped, consumer = asyncio.create_task(finished.wait()), asyncio.create_task(consume_packaged_queue())
    try:
        await asyncio.wait({stopped, consumer}, return_when=asyncio.FIRST_COMPLETED)
        if consumer.done():
            await consumer
    finally:
        for task in (stopped, consumer):
            task.cancel()
        await asyncio.gather(stopped, consumer, return_exceptions=True)


async def run(host, port, browser_url, state_file, stop_file):
    from app.core.config import get_settings
    from app.db.session import dispose_engine

    stop = asyncio.create_task(await_stop(stop_file))
    verification = asyncio.create_task(verify_schema())
    evaluator = None
    try:
        await asyncio.wait({stop, verification}, return_when=asyncio.FIRST_COMPLETED)
        if stop.done():
            return
        await verification
        from app.main import app

        app.mount("/", ApplicationFiles(directory=FRONTEND, html=True), name="frontend")
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, timeout_graceful_shutdown=15))
        serving = asyncio.create_task(server.serve())
        while not serving.done() and not stop.done() and not server.started:
            await asyncio.sleep(.1)
        if server.started and not stop.done():
            settings = get_settings()
            run_evaluations = settings.packaged_qa_eval_enabled
            if run_evaluations is None:
                run_evaluations = settings.embedded_workers_enabled
            if run_evaluations and settings.env != "test":
                evaluator = asyncio.create_task(managed_eval())
            if state_file is not None:
                temporary = state_file.with_suffix(".tmp")
                temporary.write_text(browser_url, encoding="utf-8")
                temporary.replace(state_file)
            print(f"应用已启动：{browser_url}", flush=True)
            await asyncio.wait({stop, serving}, return_when=asyncio.FIRST_COMPLETED)
        if stop.done():
            server.should_exit = True
        await serving
        if not server.started and not stop.done():
            raise StartupError("后端未能启动。请检查是否存在端口占用或数据库权限问题。")
    finally:
        if evaluator is not None:
            evaluator.cancel()
            await asyncio.gather(evaluator, return_exceptions=True)
        for task in (stop, verification):
            if not task.done():
                task.cancel()
        await asyncio.gather(stop, verification, return_exceptions=True)
        await dispose_engine()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-file", type=Path)
    parser.add_argument("--stop-file", type=Path)
    parser.add_argument("--qa-eval", action="store_true")
    parser.add_argument("--managed-qa-eval", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        host, port, browser_url = configure()
        if args.managed_qa_eval or args.qa_eval:
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
            asyncio.run(eval_until_parent_stops() if args.managed_qa_eval else consume_packaged_queue())
        else:
            asyncio.run(run(host, port, browser_url, args.state_file, args.stop_file))
    except StartupError as error:
        print(error, file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
