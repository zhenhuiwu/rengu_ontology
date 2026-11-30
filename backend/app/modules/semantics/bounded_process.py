"""Run a pure planner in a warm reusable child process pool so timeouts still hard-kill hung solvers
without paying Windows `spawn` + `unified_planning` cold-import overhead on every validation."""

from __future__ import annotations

import asyncio
import atexit
import multiprocessing
import threading
from typing import Any

_MAX_IDLE_WORKERS = 2
_pool_lock = threading.Lock()
_idle_workers: list[_WarmWorker] = []


def sleep_for(seconds):
    import time

    time.sleep(seconds)
    return "done"


def _worker_loop(conn) -> None:
    try:
        # Pre-warm unified_planning inside the reusable worker process
        try:
            import unified_planning.environment  # noqa: F401
        except Exception:
            pass
        while True:
            try:
                msg = conn.recv()
            except EOFError:
                break
            if msg is None:
                break
            function, args = msg
            try:
                conn.send(("ok", function(*args)))
            except Exception as error:
                conn.send(("error", type(error).__name__, str(error)))
    finally:
        try:
            conn.close()
        except Exception:
            pass


class _WarmWorker:
    def __init__(self) -> None:
        ctx = multiprocessing.get_context("spawn")
        self.parent, child = ctx.Pipe(duplex=True)
        self.process = ctx.Process(target=_worker_loop, args=(child,), daemon=True)
        self.process.start()
        child.close()

    def is_healthy(self) -> bool:
        return self.process.is_alive() and not self.parent.closed

    def shutdown(self, *, force: bool = False) -> None:
        if not self.parent.closed:
            if not force:
                try:
                    self.parent.send(None)
                except Exception:
                    pass
            try:
                self.parent.close()
            except Exception:
                pass
        if self.process.is_alive():
            if force:
                self.process.terminate()
                self.process.join(1)
                if self.process.is_alive():
                    self.process.kill()
                    self.process.join(1)
            else:
                self.process.join(0.5)
                if self.process.is_alive():
                    self.process.terminate()
                    self.process.join(0.5)


def _acquire_worker() -> _WarmWorker:
    with _pool_lock:
        while _idle_workers:
            worker = _idle_workers.pop()
            if worker.is_healthy():
                return worker
            worker.shutdown(force=True)
    return _WarmWorker()


def _release_worker(worker: _WarmWorker) -> None:
    if not worker.is_healthy():
        worker.shutdown(force=True)
        return
    with _pool_lock:
        if len(_idle_workers) < _MAX_IDLE_WORKERS:
            _idle_workers.append(worker)
            return
    worker.shutdown(force=False)


def _cleanup_all_workers() -> None:
    with _pool_lock:
        workers = list(_idle_workers)
        _idle_workers.clear()
    for worker in workers:
        worker.shutdown(force=True)


atexit.register(_cleanup_all_workers)


async def run_bounded(function, args, limit_s) -> Any:
    worker = await asyncio.to_thread(_acquire_worker)

    def communicate():
        worker.parent.send((function, args))
        if not worker.parent.poll(limit_s):
            return ("timeout",)
        if not worker.parent.poll(0):
            return ("empty",)
        return ("reply", worker.parent.recv())

    try:
        outcome = await asyncio.to_thread(communicate)
    except (EOFError, OSError, BrokenPipeError):
        await asyncio.to_thread(worker.shutdown, force=True)
        raise ValueError("推演进程没有返回结果") from None

    if outcome[0] == "timeout":
        await asyncio.to_thread(worker.shutdown, force=True)
        raise TimeoutError
    if outcome[0] == "empty":
        await asyncio.to_thread(worker.shutdown, force=True)
        raise ValueError("推演进程没有返回结果")

    _release_worker(worker)
    kind, *payload = outcome[1]
    if kind == "ok":
        return payload[0]
    name, message = payload
    if name == "Unverifiable":
        from app.modules.semantics.plan_validation import Unverifiable

        raise Unverifiable(message)
    raise ValueError(message)
