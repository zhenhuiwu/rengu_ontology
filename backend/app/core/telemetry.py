"""Bounded process-local timing, without SQL, request bodies or concrete URLs."""

from collections import deque
from contextvars import ContextVar
from math import ceil
from threading import Lock
from time import monotonic, perf_counter

from sqlalchemy import event

WINDOW_SECONDS = 300
LATENCY_BOUNDS = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 15000, 60000)
_lock = Lock()
_started = monotonic()
_in_flight = 0
_metrics = {}
_request = ContextVar("request_performance", default=None)
_workload = ContextVar("database_workload", default="other")


async def observe_background(name, operation):
    token = _workload.set(name)
    try:
        return await operation()
    finally:
        _workload.reset(token)


def _record(category, name, milliseconds, failed=False, **extra):
    minute = int(monotonic() // 60)
    with _lock:
        key = category, name
        if key not in _metrics and len(_metrics) >= 96:
            key = category, "other"
        buckets = _metrics.setdefault(key, deque(maxlen=6))
        if not buckets or buckets[-1][0] != minute:
            buckets.append((minute, {"count": 0, "errors": 0, "totalMs": 0, "maxMs": 0,
                                     "histogram": [0] * (len(LATENCY_BOUNDS) + 1)}))
        value = buckets[-1][1]
        value["count"] += 1
        value["errors"] += int(failed)
        value["totalMs"] += milliseconds
        value["maxMs"] = max(value["maxMs"], milliseconds)
        index = next((i for i, bound in enumerate(LATENCY_BOUNDS) if milliseconds <= bound), len(LATENCY_BOUNDS))
        value["histogram"][index] += 1
        for field, amount in extra.items():
            value[field] = value.get(field, 0) + amount


def snapshot():
    cutoff = int(monotonic() // 60) - 4
    result = {"uptimeSeconds": round(monotonic() - _started), "windowSeconds": WINDOW_SECONDS,
              "http": [], "db": []}
    with _lock:
        result["inFlight"] = _in_flight
        for (category, name), buckets in _metrics.items():
            rows = [value for minute, value in buckets if minute >= cutoff]
            count = sum(value["count"] for value in rows)
            if not count:
                continue
            histogram = [sum(value["histogram"][i] for value in rows) for i in range(len(LATENCY_BOUNDS) + 1)]
            threshold, cumulative, percentile = ceil(count * .95), 0, None
            for i, amount in enumerate(histogram):
                cumulative += amount
                if cumulative >= threshold:
                    percentile = LATENCY_BOUNDS[i] if i < len(LATENCY_BOUNDS) else None
                    break
            item = {"name": name, "count": count, "errors": sum(value["errors"] for value in rows),
                    "meanMs": round(sum(value["totalMs"] for value in rows) / count, 2),
                    "maxMs": round(max(value["maxMs"] for value in rows), 2), "p95UpperMs": percentile}
            if category == "http":
                item["dbQueries"] = sum(value.get("dbQueries", 0) for value in rows)
                item["dbMs"] = round(sum(value.get("dbMs", 0) for value in rows), 2)
                item["meanFirstByteMs"] = round(sum(value.get("firstByteMs", 0) for value in rows) / count, 2)
            result[category].append(item)
    return result


def instrument_engine(engine, name):
    def completed(connection, failed):
        started = connection.info.pop("operations_query_started", None)
        if started is None:
            return
        elapsed = max(0, (perf_counter() - started) * 1000)
        current = _request.get()
        workload = _workload.get()
        if workload == "http" and current is not None and not current["active"]:
            workload = "background"
        _record("db", name + "/" + workload, elapsed, failed)
        if current is not None and current["active"]:
            current["queries"] += 1
            current["milliseconds"] += elapsed

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def before(connection, *_):
        connection.info["operations_query_started"] = perf_counter()

    @event.listens_for(engine.sync_engine, "after_cursor_execute")
    def after(connection, *_):
        completed(connection, False)

    @event.listens_for(engine.sync_engine, "handle_error")
    def failed(context):
        if context.connection is not None:
            completed(context.connection, True)


class TelemetryMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        global _in_flight
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = perf_counter()
        status, first_byte = 500, None
        current = {"active": True, "queries": 0, "milliseconds": 0}
        token = _request.set(current)
        workload_token = _workload.set("http")
        with _lock:
            _in_flight += 1

        async def observe(message):
            nonlocal status, first_byte
            if message["type"] == "http.response.start":
                status = message["status"]
                first_byte = (perf_counter() - started) * 1000
            await send(message)

        try:
            await self.app(scope, receive, observe)
        finally:
            current["active"] = False
            _request.reset(token)
            _workload.reset(workload_token)
            with _lock:
                _in_flight -= 1
            from starlette.requests import Request
            from app.common.auth import full_route_path

            route = full_route_path(Request(scope)) or "unmatched"
            if route not in ("/healthz", "/readyz") and "/operations/" not in route:
                _record("http", scope["method"] + " " + route, max(0, (perf_counter() - started) * 1000),
                        status >= 500, dbQueries=current["queries"], dbMs=current["milliseconds"],
                        firstByteMs=first_byte or 0)
