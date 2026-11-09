"""Durable reference compute service. Run independently from the ontology API."""

import argparse
import hmac
import importlib
import json
import math
import multiprocessing
import os
import re
import socket
import sqlite3
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from contextlib import contextmanager
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

MAX_BYTES = 65536
MAX_REQUEST_BYTES = MAX_BYTES + 2048
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
TERMINAL = {"succeeded", "failed", "cancelled"}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def deadline(request):
    value = datetime.fromisoformat(request["deadlineAt"])
    if value.tzinfo is None:
        raise ValueError("A timezone is required")
    return value.timestamp()


@contextmanager
def connection(filename):
    conn = sqlite3.connect(filename, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def reference_compute(inputs, progress, cancelled):
    """A real iterative CPU calculation with cooperative cancellation."""
    values, iterations, delay = inputs.get("values"), inputs.get("iterations", 100), inputs.get("delayS", 0)
    if (not isinstance(values, list) or not 1 <= len(values) <= 100
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in values)
            or type(iterations) is not int or not 1 <= iterations <= 1000000
            or type(delay) not in (int, float) or not math.isfinite(delay) or not 0 <= delay <= 120):
        raise ValueError("Invalid compute input")
    if inputs.get("fail") is True:
        raise ValueError("Requested reference computation failure")
    result, batch = 0.0, max(1, iterations // 100)
    for index in range(iterations):
        if index % batch == 0:
            if cancelled():
                raise InterruptedError
            progress(index / iterations * 100)
            if delay:
                time.sleep(delay * min(batch, iterations - index) / iterations)
        result += math.fsum(value * value for value in values)
    if cancelled():
        raise InterruptedError
    return {"sumSquares": result, "iterations": iterations}


def compute_child(filename, request_id, implementation):
    with connection(filename) as conn:
        row = conn.execute("SELECT request FROM jobs WHERE request_id=?", (request_id,)).fetchone()
    request = json.loads(row[0])

    def cancelled():
        with connection(filename) as conn:
            job = conn.execute("SELECT cancel_requested FROM jobs WHERE request_id=?", (request_id,)).fetchone()
        return bool(job[0]) or time.time() >= deadline(request)

    def progress(value):
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 100:
            raise ValueError("Invalid progress")
        with connection(filename) as conn:
            conn.execute("UPDATE jobs SET progress=?, heartbeat=? WHERE request_id=? AND status='running'",
                         (value, time.time(), request_id))

    try:
        function = reference_compute
        if implementation:
            module, name = implementation.split(":", 1)
            function = getattr(importlib.import_module(module), name)
        output = encoded(function(request["input"], progress, cancelled))
        envelope = {"v": 1, "requestId": request_id, "revision": request["revision"],
                    "status": "succeeded", "jobId": request_id, "progress": 100, "output": json.loads(output)}
        if len(encoded(envelope).encode()) > MAX_BYTES:
            raise ValueError("Output too large")
        status, error = "succeeded", None
    except InterruptedError:
        status, output, error = "cancelled", None, None
    except BaseException:
        status, output, error = "failed", None, "COMPUTE_FAILED"
    with connection(filename) as conn:
        conn.execute("UPDATE jobs SET status=?, output=?, error_code=?, heartbeat=?, "
                     "progress=CASE WHEN ?='succeeded' THEN 100 ELSE progress END "
                     "WHERE request_id=? AND status='running'",
                     (status, output, error, time.time(), status, request_id))


def supervise(filename, implementation, stop, instance_id):
    children = {}
    try:
        while not stop.wait(0.1):
            with connection(filename) as conn:
                for request_id, child in list(children.items()):
                    row = conn.execute("SELECT status,cancel_requested,request FROM jobs WHERE request_id=?", (request_id,)).fetchone()
                    expired = time.time() >= deadline(json.loads(row[2]))
                    if (row[1] or expired) and child.is_alive() and row[0] not in TERMINAL:
                        child.terminate()
                        child.join(timeout=2)
                        if not child.is_alive():
                            conn.execute("UPDATE jobs SET status='cancelled', heartbeat=? "
                                         "WHERE request_id=? AND status='running'", (time.time(), request_id))
                    if not child.is_alive():
                        child.join()
                        conn.execute("UPDATE jobs SET status='failed', error_code='COMPUTE_PROCESS_INTERRUPTED' "
                                     "WHERE request_id=? AND status='running'", (request_id,))
                        del children[request_id]
                if len(children) >= 2:
                    continue
                conn.commit()
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT request_id,request FROM jobs WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
                if row and time.time() >= deadline(json.loads(row[1])):
                    conn.execute("UPDATE jobs SET status='failed', error_code='COMPUTE_DEADLINE_EXCEEDED' WHERE request_id=?",
                                 (row[0],))
                    row = None
                if row:
                    conn.execute("UPDATE jobs SET status='running', heartbeat=?, owner=? WHERE request_id=? AND status='queued'",
                                 (time.time(), instance_id, row[0]))
                conn.commit()
            if row:
                with connection(filename) as conn:
                    conn.execute("INSERT INTO counters(key,value) VALUES(?,1) ON CONFLICT(key) DO UPDATE SET value=value+1",
                                 ("compute/" + row[0],))
                process = multiprocessing.Process(target=compute_child, args=(filename, row[0], implementation), daemon=True)
                try:
                    process.start()
                except Exception:
                    with connection(filename) as conn:
                        conn.execute("UPDATE jobs SET status='failed', error_code='COMPUTE_PROCESS_START_FAILED' "
                                     "WHERE request_id=? AND status='running' AND owner=?", (row[0], instance_id))
                    continue
                children[row[0]] = process
    finally:
        for child in children.values():
            if child.is_alive():
                child.terminate()
            child.join(timeout=2)


def handler_for(filename, revision, token, drop_first, instance_id, supervisor):
    class Handler(BaseHTTPRequestHandler):
        lost_ack = False
        ack_lock = threading.Lock()

        def log_message(self, *_):
            pass

        def reply(self, status, body):
            raw = encoded(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def authorized(self):
            expected = f"Bearer {token}"
            return not token or hmac.compare_digest(self.headers.get("Authorization", ""), expected)

        def result(self, request_id, status=200):
            with connection(filename) as conn:
                row = conn.execute("SELECT * FROM jobs WHERE request_id=?", (request_id,)).fetchone()
            if row and row["status"] not in TERMINAL and (not supervisor.is_alive()
                    or row["status"] == "running" and row["owner"] != instance_id):
                return self.reply(503, {"error": "COMPUTE_PROCESS_UNCONFIRMED"})
            body = {"v": 1, "requestId": request_id, "revision": revision,
                    "status": row["status"] if row else "not_found", "jobId": request_id if row else None}
            if row and row["progress"] is not None:
                body["progress"] = row["progress"]
            if row and row["status"] == "succeeded":
                body["output"] = json.loads(row["output"])
            if row and row["status"] == "failed":
                body["errorCode"] = row["error_code"] or "COMPUTE_FAILED"
            return self.reply(status, body)

        def do_GET(self):
            if not self.authorized():
                return self.reply(401, {"error": "UNAUTHORIZED"})
            url = urlsplit(self.path)
            if url.path == "/health":
                return self.reply(200 if supervisor.is_alive() else 503, {"ok": supervisor.is_alive()})
            if url.path == "/_evidence":
                with connection(filename) as conn:
                    counters = dict(conn.execute("SELECT key,value FROM counters"))
                return self.reply(200, {"counters": counters})
            params = parse_qs(url.query, keep_blank_values=True)
            values = params.get("requestId", [])
            if url.path != "/jobs" or set(params) != {"requestId"} or len(values) != 1 or not IDENTIFIER.fullmatch(values[0]):
                return self.reply(400, {"error": "INVALID_REQUEST"})
            self.result(values[0])

        def do_POST(self):
            if not self.authorized():
                return self.reply(401, {"error": "UNAUTHORIZED"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 <= length <= MAX_REQUEST_BYTES:
                    raise ValueError
                raw = self.rfile.read(length)
                url = urlsplit(self.path)
                if url.query or url.fragment:
                    raise ValueError
                cancel = re.fullmatch(r"/jobs/([A-Za-z0-9_-]{1,128})/cancel", url.path)
                if cancel:
                    request_id = cancel[1]
                    with connection(filename) as conn:
                        conn.execute("INSERT INTO counters(key,value) VALUES(?,1) ON CONFLICT(key) DO UPDATE SET value=value+1",
                                     ("cancel/" + request_id,))
                        conn.execute("UPDATE jobs SET cancel_requested=1, "
                                     "status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END "
                                     "WHERE request_id=? AND status NOT IN ('succeeded','failed','cancelled')", (request_id,))
                    return self.result(request_id)
                request = json.loads(raw)
                if (url.path != "/jobs" or not isinstance(request, dict)
                        or set(request) != {"v", "requestId", "functionId", "version", "revision", "input", "deadlineAt"}
                        or type(request["v"]) is not int or request["v"] != 1 or request["revision"] != revision
                        or not isinstance(request["requestId"], str) or not IDENTIFIER.fullmatch(request["requestId"])
                        or not isinstance(request["functionId"], str) or not 1 <= len(request["functionId"]) <= 64
                        or not isinstance(request["version"], str) or not 1 <= len(request["version"]) <= 32
                        or not isinstance(request["deadlineAt"], str) or not 1 <= len(request["deadlineAt"]) <= 64
                        or not isinstance(request["input"], dict)
                        or len(encoded(request["input"]).encode()) > MAX_BYTES
                        or self.headers.get("Idempotency-Key") != request["requestId"]):
                    raise ValueError
                request_id, canonical = request["requestId"], encoded(request)
                deadline(request)
                with connection(filename) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute("INSERT INTO counters(key,value) VALUES(?,1) ON CONFLICT(key) DO UPDATE SET value=value+1",
                                 ("submit/" + request_id,))
                    old = conn.execute("SELECT request FROM jobs WHERE request_id=?", (request_id,)).fetchone()
                    if old and old[0] != canonical:
                        return self.reply(409, {"error": "IDEMPOTENCY_CONFLICT"})
                    conn.execute("INSERT OR IGNORE INTO jobs(request_id,request,status,created,heartbeat) "
                                 "VALUES(?,?,'queued',?,?)", (request_id, canonical, time.time(), time.time()))
                    conn.commit()
                with self.ack_lock:
                    if drop_first and not Handler.lost_ack:
                        Handler.lost_ack = True
                        self.connection.shutdown(socket.SHUT_RDWR)
                        self.connection.close()
                        return
                self.result(request_id, 202)
            except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError):
                self.reply(400, {"error": "INVALID_REQUEST"})

    return Handler


def main():
    parser = argparse.ArgumentParser(description="独立持久计算服务，默认运行受控CPU示例，支持部署可信算法入口")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8898)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--revision", default="cpu-v1")
    parser.add_argument("--implementation", help="部署的可信 module:function，签名(input, progress, cancelled)")
    parser.add_argument("--drop-first-submit-response", action="store_true", help="仅用于验证提交回执丢失，不重置持久任务")
    args = parser.parse_args()
    token = os.environ.get("RENGU_FUNCTION_RECEIVER_TOKEN", "")
    if (not 1 <= args.port <= 65535 or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", args.revision)
            or args.host not in ("127.0.0.1", "::1", "localhost") and not token
            or args.implementation and not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*", args.implementation)):
        parser.error("请核对端口、修订及可信算法入口，非回环服务必须配置令牌")
    args.state.parent.mkdir(parents=True, exist_ok=True)
    with connection(args.state) as conn:
        conn.executescript("""PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS jobs (
request_id TEXT PRIMARY KEY, request TEXT NOT NULL, status TEXT NOT NULL,
output TEXT, error_code TEXT, progress REAL, cancel_requested INTEGER NOT NULL DEFAULT 0,
created REAL NOT NULL, heartbeat REAL NOT NULL);
CREATE TABLE IF NOT EXISTS counters (key TEXT PRIMARY KEY,value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS service_meta (id INTEGER PRIMARY KEY CHECK(id=1), revision TEXT NOT NULL, implementation TEXT);
""")
        saved = conn.execute("SELECT revision,implementation FROM service_meta WHERE id=1").fetchone()
        if saved and tuple(saved) != (args.revision, args.implementation):
            parser.error("状态目录属于另一算法修订，请保留原服务并为新修订使用独立状态目录")
        if saved is None:
            legacy = conn.execute("SELECT request FROM jobs").fetchall()
            if legacy and (args.implementation or any(json.loads(row[0])["revision"] != args.revision for row in legacy)):
                parser.error("已有任务无法证明与当前算法入口一致，请为新修订使用独立状态目录")
            conn.execute("INSERT INTO service_meta(id,revision,implementation) VALUES(1,?,?)", (args.revision, args.implementation))
        if "owner" not in {row["name"] for row in conn.execute("PRAGMA table_info(jobs)")}:
            conn.execute("ALTER TABLE jobs ADD COLUMN owner TEXT")
    instance_id = uuid4().hex
    stop = threading.Event()
    thread = threading.Thread(target=supervise, args=(str(args.state), args.implementation, stop, instance_id), daemon=True)
    server = ThreadingHTTPServer((args.host, args.port), handler_for(str(args.state), args.revision, token, args.drop_first_submit_response, instance_id, thread))
    thread.start()
    try:
        print(f"Function job receiver listening on {args.host}:{args.port}", flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        thread.join(timeout=5)
        server.server_close()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
