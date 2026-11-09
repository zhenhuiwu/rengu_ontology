"""Focused timing contracts, retained without running backend tests in this task."""

from types import SimpleNamespace

import pytest

from app.core import telemetry
from app.core.config import Settings


def test_bounded_histogram_is_not_an_exact_percentile(monkeypatch):
    monkeypatch.setattr(telemetry, "_metrics", {})
    telemetry._record("db", "main", 260)
    telemetry._record("db", "main", 70000, failed=True)
    value = telemetry.snapshot()["db"][0]
    assert value["count"] == 2
    assert value["errors"] == 1
    assert value["maxMs"] == 70000
    assert value["p95UpperMs"] is None
    for number in range(200):
        telemetry._record("http", "GET /route-" + str(number), number)
    assert len(telemetry._metrics) <= 98


def test_pool_capacity_is_explicit():
    settings = Settings(_env_file=None)
    assert settings.db_max_overflow == settings.qa_db_max_overflow == 0
    assert settings.db_pool_size > 0 and settings.qa_db_pool_size > 0
    assert settings.ready_timeout_s < settings.db_pool_timeout_s


async def test_routes_keep_group_prefix_and_hide_parameter_values(monkeypatch):
    import re

    observed = []
    monkeypatch.setattr(telemetry, "_record", lambda *args, **kwargs: observed.append(args))

    async def application(scope, receive, send):
        scope["route"] = SimpleNamespace(path="/tasks/{id}", path_regex=re.compile(r"^/tasks/[^/]+$"))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def send(message):
        pass

    scope = {"type": "http", "method": "GET", "path": "/api/qa/v1/tasks/private-value",
             "path_params": {"id": "private-value"}, "headers": [], "query_string": b"secret=hidden"}
    await telemetry.TelemetryMiddleware(application)(scope, None, send)
    assert observed[0][1] == "GET /api/qa/v1/tasks/{id}"
    assert "private-value" not in str(observed) and "hidden" not in str(observed)


async def test_parameter_equal_to_static_segment_keeps_route_template(monkeypatch):
    import re

    observed = []
    monkeypatch.setattr(telemetry, "_record", lambda *args, **kwargs: observed.append(args))

    async def application(scope, receive, send):
        scope["route"] = SimpleNamespace(path="/metrics/{id}", path_regex=re.compile(r"^/metrics/[^/]+$"))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def send(message):
        pass

    scope = {"type": "http", "method": "GET", "path": "/api/ontology/v1/metrics/metrics",
             "path_params": {"id": "metrics"}, "headers": [], "query_string": b""}
    await telemetry.TelemetryMiddleware(application)(scope, None, send)
    assert observed[0][1] == "GET /api/ontology/v1/metrics/{id}"


def test_finished_request_is_not_updated_by_inherited_context(monkeypatch):
    callbacks = {}

    def listen(_, name):
        def register(callback):
            callbacks[name] = callback
            return callback
        return register

    monkeypatch.setattr(telemetry.event, "listens_for", listen)
    telemetry.instrument_engine(SimpleNamespace(sync_engine=object()), "main")
    current = {"active": False, "queries": 0, "milliseconds": 0}
    token = telemetry._request.set(current)
    try:
        connection = SimpleNamespace(info={})
        callbacks["before_cursor_execute"](connection)
        callbacks["after_cursor_execute"](connection)
        assert current["queries"] == current["milliseconds"] == 0
    finally:
        telemetry._request.reset(token)
