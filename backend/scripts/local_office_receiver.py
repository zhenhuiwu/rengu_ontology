"""Scoped synthetic receipt service; no database or business writes. Defaults preserve workspace 16.

Prepare: python -m scripts.local_office_receiver --prepare
Serve: python -m scripts.local_office_receiver --directory <private temporary directory>
Explicit rejection: add --outcome FAILED (default SUCCESS)
Scoped office fixture: add --ontology-id 8 --action-type submit_fixture_ticket --object-id 2 --marker office-ui-20261105
Persist then delay POST response: add --post-delay-seconds 10 (GET remains available)
Isolated no-auth HTTP fixture: add --http --no-auth (always binds loopback and the explicit synthetic scope)
Check: python -m scripts.local_office_receiver --self-check
"""
import argparse
import contextlib
import hashlib
import hmac
import json
import os
import math
import re
import secrets
import ssl
import tempfile
import time
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from scripts.local_webhook_receiver import MAX_BODY, private_directory, prepare, tls_context
from app.modules.integration.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, encode_body, resolve_secret, signature

HOST, PORT = "127.0.0.1", 8767
MARKER = "office-check-20261101"


class Receiver:
    def __init__(self, directory, outcome="SUCCESS", *, ontology_id=16, action_type="recordExternalInspection", object_kind="OfficeDevice", object_id="16002", marker=MARKER, no_auth=False, extra_object_ids=()):
        if outcome not in ("SUCCESS", "FAILED"):
            raise ValueError("Outcome must be SUCCESS or FAILED")
        if (type(ontology_id) is not int or ontology_id < 1
            or any(not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", value) for value in (action_type, object_kind))
            or any(not isinstance(value, str) or not 1 <= len(value) <= 128 or any(ord(c) < 32 for c in value) for value in (object_id, marker))):
            raise ValueError("Explicit synthetic scope/action/object/marker invalid")
        self.ontology_id, self.action_type = ontology_id, action_type
        self.object_kind, self.object_id, self.marker = object_kind, object_id, marker
        if (not isinstance(extra_object_ids, (list, tuple)) or len(extra_object_ids) > 99
                or any(not isinstance(value, str) or not 1 <= len(value) <= 128 or any(ord(c) < 32 for c in value) for value in extra_object_ids)):
            raise ValueError("Explicit extra synthetic object IDs invalid")
        self.object_ids = {object_id, *extra_object_ids}
        self.lock = threading.Lock()
        self.outcome = outcome
        self.directory = directory
        self.no_auth, self.query_count = no_auth, 0
        self.secret = None if no_auth else resolve_secret((directory / "signing-secret.txt").read_text("utf-8"))
        self.token = None if no_auth else (directory / "bearer-token.txt").read_text("utf-8")
        self.ledger = directory / "office-receipts.json"
        self.receipts = json.loads(self.ledger.read_text("utf-8")) if self.ledger.exists() else {}
        if not isinstance(self.receipts, dict):
            raise ValueError("Invalid existing receipt ledger")

    def authorized(self, headers):
        return headers.get("X-Ontology-Id") == str(self.ontology_id) and (self.no_auth or hmac.compare_digest(headers.get("Authorization", ""), "Bearer " + self.token))

    def accept(self, body, headers):
        with self.lock:
            return self._accept(body, headers)

    def _accept(self, body, headers):
        if not self.authorized(headers):
            return 401, {"error": "UNAUTHORIZED"}
        stamp = headers.get(TIMESTAMP_HEADER, "")
        try:
            valid = self.no_auth or abs(time.time() - int(stamp)) <= 300 and hmac.compare_digest(signature(self.secret, stamp, body), headers.get(SIGNATURE_HEADER, ""))
        except ValueError:
            valid = False
        if not valid:
            return 401, {"error": "INVALID_SIGNATURE"}
        try:
            value = json.loads(body)
        except (ValueError, UnicodeError):
            return 400, {"error": "INVALID_JSON"}
        if isinstance(value, dict) and set(value) == {"ontologyId", "actionRunId", "actionType", "typeVersion", "idemKey", "objKind", "objId", "params"}:
            if (not isinstance(value["typeVersion"], str) or not 1 <= len(value["typeVersion"]) <= 16
                    or not isinstance(value["params"], dict) or set(value["params"]) != {"score", "code"}):
                return 422, {"error": "UNEXPECTED_SYNTHETIC_ACTION"}
            value = {**{k: v for k, v in value.items() if k not in ("typeVersion", "params")}, **value["params"]}
        key = headers.get("Idempotency-Key", "")
        if (
            not isinstance(value, dict) or set(value) != {"ontologyId", "actionRunId", "actionType", "idemKey", "objKind", "objId", "score", "code"}
            or type(value["ontologyId"]) is not int or value["ontologyId"] != self.ontology_id
            or value["actionType"] != self.action_type or value["objKind"] != self.object_kind or not isinstance(value["objId"], str) or value["objId"] not in self.object_ids
            or value["code"] != self.marker or type(value["score"]) is not int or not 0 <= value["score"] <= 100
            or not isinstance(value["actionRunId"], str) or not value["actionRunId"].startswith("ACT-")
            or not key.startswith(f"ont-{self.ontology_id}-") or len(key) > 128 or value["idemKey"] != key
        ):
            return 422, {"error": "UNEXPECTED_SYNTHETIC_ACTION"}
        digest = hashlib.sha256(body).hexdigest()
        previous = self.receipts.get(key)
        if previous and previous["bodyHash"] != digest:
            return 409, {"error": "IDEMPOTENCY_CONFLICT"}
        receipt = previous or {
            "bodyHash": digest, "receiptId": "OFFICE-" + hashlib.sha256(key.encode()).hexdigest()[:20],
            "payload": value, "receivedAt": int(time.time()), "status": self.outcome,
            "reason": "本轮合成接收器明确拒绝办公巡检，未执行业务写入" if self.outcome == "FAILED" else None,
            "resultCode": "OFFICE_SYNTHETIC_REJECTED" if self.outcome == "FAILED" else None,
            "writeCount": 1 if self.outcome == "SUCCESS" else 0,
        }
        receipt = {**receipt, "postCount": receipt.get("postCount", 0) + 1}
        updated = {**self.receipts, key: receipt}
        temporary = self.ledger.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as output:
            json.dump(updated, output, ensure_ascii=True, indent=2)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, self.ledger)
        self.receipts = updated
        result = {"status": receipt.get("status", "SUCCESS"), "receiptId": receipt["receiptId"]}
        if result["status"] == "FAILED":
            result.update(reason=receipt["reason"], code=receipt["resultCode"])
        return 200, result

    def query(self, key, headers):
        if not self.authorized(headers):
            return 401, {"error": "UNAUTHORIZED"}
        with self.lock:
            self.query_count += 1
            receipt = self.receipts.get(key)
        if not self.in_scope(key, receipt):
            receipt = None
        status = "查无" if not receipt else "查到·未执行" if receipt.get("status") == "FAILED" else "查到·成功"
        return 200, {"extStatus": status, "extRef": receipt["receiptId"] if receipt else None}

    def in_scope(self, key, receipt):
        payload = (receipt or {}).get("payload", {})
        return (key.startswith(f"ont-{self.ontology_id}-")
                and payload.get("ontologyId") == self.ontology_id and payload.get("actionType") == self.action_type
                and payload.get("objKind") == self.object_kind and isinstance(payload.get("objId"), str) and payload["objId"] in self.object_ids
                and payload.get("code") == self.marker)

    def public_receipts(self, headers):
        if not self.authorized(headers):
            return 401, {"error": "UNAUTHORIZED"}
        with self.lock:
            items = [{"idemKey": key, "marker": self.marker, "runId": row["payload"]["actionRunId"],
                      "receiptId": row["receiptId"], "outcome": row.get("status", "SUCCESS"),
                      "postCount": row.get("postCount"), "writeCount": row.get("writeCount") if row.get("status", "SUCCESS") == "SUCCESS" else 0}
                     for key, row in self.receipts.items() if self.in_scope(key, row)]
        return 200, {"synthetic": True, "ontologyId": self.ontology_id, "items": items}


def serve(directory, outcome="SUCCESS", *, port=PORT, post_delay_seconds=0, http=False, **scope):
    if (type(port) is not int or not 1 <= port <= 65535
        or not math.isfinite(post_delay_seconds) or not 0 <= post_delay_seconds <= 120):
        raise ValueError("Port or POST delay invalid")
    private_directory(directory)
    receiver = Receiver(directory, outcome, **scope)

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, value):
            body = encode_body(value)
            with contextlib.suppress(BrokenPipeError, ConnectionResetError, ssl.SSLError):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def do_POST(self):
            self.connection.settimeout(5)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.path != "/office/receipt":
                    return self.respond(404, {"error": "NOT_FOUND"})
                if self.headers.get("Transfer-Encoding") or not 0 < size <= MAX_BODY:
                    return self.respond(413, {"error": "INVALID_BODY_LENGTH"})
                body = self.rfile.read(size)
                status, result = receiver.accept(body, self.headers) if len(body) == size else (400, {"error": "INCOMPLETE_BODY"})
            except (OSError, ValueError):
                return self.respond(503, {"error": "RECEIPT_NOT_PERSISTED"})
            if status == 200 and post_delay_seconds:
                time.sleep(post_delay_seconds)
            self.respond(status, result)

        def do_GET(self):
            self.connection.settimeout(5)
            url = urlsplit(self.path)
            if url.path == "/office/health" and not url.query:
                with receiver.lock:
                    rows = [row for key, row in receiver.receipts.items() if receiver.in_scope(key, row)]
                    counts = {"receipts": len(rows), "posts": sum(row.get("postCount", 0) for row in rows),
                              "writes": sum(row.get("writeCount", 0) for row in rows if row.get("status", "SUCCESS") == "SUCCESS"),
                              "queries": receiver.query_count, "queryCounterScope": "current process"}
                return self.respond(200, {"status": "ready", "ontologyId": receiver.ontology_id, "synthetic": True, "postDelaySeconds": post_delay_seconds, **counts})
            if url.path == "/office/receipts" and not url.query:
                return self.respond(*receiver.public_receipts(self.headers))
            args = parse_qs(url.query)
            if url.path != "/office/status" or set(args) != {"idemKey"} or len(args["idemKey"]) != 1:
                return self.respond(404, {"error": "NOT_FOUND"})
            self.respond(*receiver.query(args["idemKey"][0], self.headers))

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer((HOST, port), Handler) as server:
        if not http:
            server.socket = tls_context(directory).wrap_socket(server.socket, server_side=True)
        print(json.dumps({"listening": f"{'http' if http else 'https'}://{HOST}:{port}", "ontologyId": receiver.ontology_id, "actionType": receiver.action_type, "objectKind": receiver.object_kind, "objectId": receiver.object_id, "outcome": outcome, "synthetic": True, "postDelaySeconds": post_delay_seconds}), flush=True)
        server.serve_forever()


def self_check():
    with tempfile.TemporaryDirectory(prefix="rengu-webhook-office-check-") as name:
        directory = Path(name)
        (directory / "signing-secret.txt").write_text("local-check-secret", "utf-8")
        (directory / "bearer-token.txt").write_text("local-check-token", "utf-8")
        receiver = Receiver(directory)
        key = "ont-16-act-local-check"
        payload = {"ontologyId": 16, "actionRunId": "ACT-LOCAL-CHECK", "actionType": "recordExternalInspection", "idemKey": key, "objKind": "OfficeDevice", "objId": "16002", "score": 90, "code": MARKER}
        def send(value, **overrides):
            body = encode_body(value)
            stamp = str(int(time.time()))
            headers = {"X-Ontology-Id": "16", "Authorization": "Bearer local-check-token", "Idempotency-Key": key, TIMESTAMP_HEADER: stamp, SIGNATURE_HEADER: signature(receiver.secret, stamp, body), **overrides}
            return receiver.accept(body, headers)
        assert send(payload, Authorization="Bearer wrong")[0] == 401
        assert send(payload, **{SIGNATURE_HEADER: "invalid"})[0] == 401
        for changed in ({"ontologyId": 1}, {"objId": "16001"}, {"actionType": "other"}, {"score": True}, {"code": "other"}):
            assert send({**payload, **changed})[0] == 422
        first = send(payload)
        assert first[0] == 200 and send(payload) == first
        assert send({**payload, "score": 91})[0] == 409
        assert len(receiver.receipts) == 1 and Receiver(directory).receipts[key]["postCount"] == 2
        assert receiver.query(key, {"X-Ontology-Id": "16", "Authorization": "Bearer local-check-token"})[1]["extRef"] == first[1]["receiptId"]
        original_key, original_payload = key, payload
        receiver = Receiver(directory, "FAILED")
        assert send(original_payload) == first, "Mode changes must not rewrite an existing idempotent result"
        key = "ont-16-act-local-rejected"
        payload = {**payload, "idemKey": key, "actionRunId": "ACT-LOCAL-REJECTED"}
        assert send(payload, Authorization="Bearer wrong")[0] == 401
        assert send(payload, **{SIGNATURE_HEADER: "invalid"})[0] == 401
        assert send({**payload, "objId": "16001"})[0] == 422
        failed = send(payload)
        assert failed[0] == 200 and failed[1]["status"] == "FAILED"
        assert failed[1]["reason"] and failed[1]["code"] == "OFFICE_SYNTHETIC_REJECTED" and failed[1]["receiptId"]
        assert send(payload) == failed
        reopened = Receiver(directory)
        assert reopened.receipts[key]["postCount"] == 2 and len(reopened.receipts) == 2
        headers = {"X-Ontology-Id": "16", "Authorization": "Bearer local-check-token"}
        assert reopened.query(key, headers)[1] == {"extStatus": "查到·未执行", "extRef": failed[1]["receiptId"]}
        assert reopened.query(original_key, headers)[1]["extStatus"] == "查到·成功"
        receiver = Receiver(directory, ontology_id=8, action_type="submit_fixture_ticket", object_id="2", marker="office-ui-20261105")
        headers = {"X-Ontology-Id": "8", "Authorization": "Bearer local-check-token"}
        assert receiver.query(original_key, headers)[1] == {"extStatus": "查无", "extRef": None}
        key = "ont-8-act-local-ticket"
        payload = {**payload, "ontologyId": 8, "actionType": "submit_fixture_ticket", "objId": "2", "code": "office-ui-20261105", "idemKey": key}
        def send_fixture(value):
            body = encode_body(value)
            stamp = str(int(time.time()))
            return receiver.accept(body, {**headers, "Idempotency-Key": key, TIMESTAMP_HEADER: stamp, SIGNATURE_HEADER: signature(receiver.secret, stamp, body)})
        assert send_fixture({**payload, "objId": "3"})[0] == 422
        saved = send_fixture(payload)
        assert saved[0] == 200 and send_fixture(payload) == saved
        assert send_fixture({**payload, "score": 91})[0] == 409
        assert receiver.public_receipts({})[0] == 401
        items = receiver.public_receipts(headers)[1]["items"]
        assert len(items) == 1 and items[0]["writeCount"] == 1 and items[0]["postCount"] == 2
        assert not {"payload", "bodyHash", "token", "secret"}.intersection(items[0])
        assert receiver.query(key, headers)[1] == {"extStatus": "查到·成功", "extRef": saved[1]["receiptId"]}
        key = "ont-8-manual-8-U010001-local-ticket"
        payload = {**payload, "idemKey": key}
        manual = send_fixture(payload)
        assert manual[0] == 200 and send_fixture(payload) == manual
        assert receiver.query(key, headers)[1]["extRef"] == manual[1]["receiptId"]
        key = "ont-80-manual-cross-scope"
        assert send_fixture({**payload, "idemKey": key})[0] == 422
        unsigned = Receiver(directory, no_auth=True)
        key = "ont-16-unsigned-fixture"
        envelope = {"ontologyId": 16, "actionRunId": "ACT-LOCAL-UNSIGNED", "actionType": "recordExternalInspection",
                    "typeVersion": "v1", "idemKey": key, "objKind": "OfficeDevice", "objId": "16002",
                    "params": {"score": 40, "code": MARKER}}
        headers = {"X-Ontology-Id": "16", "Idempotency-Key": key}
        assert unsigned.accept(encode_body(envelope), headers)[0] == 200
        assert unsigned.accept(encode_body(envelope), {})[0] == 401
        assert unsigned.accept(encode_body({**envelope, "params": {"score": 40, "code": MARKER, "other": True}}), headers)[0] == 422
        multiple = Receiver(directory, no_auth=True, extra_object_ids=["16003"])
        key = "ont-16-extra-fixture"
        extra = {**envelope, "objId": "16003", "idemKey": key}
        headers = {"X-Ontology-Id": "16", "Idempotency-Key": key}
        assert multiple.accept(encode_body(extra), headers)[0] == 200
        assert multiple.accept(encode_body({**extra, "objId": "16004"}), headers)[0] == 422
        assert multiple.query(key, headers)[1]["extStatus"] == "查到·成功"
    print("Office receipt checks passed; no sockets or business writes.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare", action="store_true")
    mode.add_argument("--directory", type=Path)
    mode.add_argument("--self-check", action="store_true")
    parser.add_argument("--outcome", choices=("SUCCESS", "FAILED"), default="SUCCESS")
    parser.add_argument("--ontology-id", type=int, default=16)
    parser.add_argument("--action-type", default="recordExternalInspection")
    parser.add_argument("--object-kind", default="OfficeDevice")
    parser.add_argument("--object-id", default="16002")
    parser.add_argument("--extra-object-id", action="append", default=[])
    parser.add_argument("--marker", default=MARKER)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--post-delay-seconds", type=float, default=0)
    parser.add_argument("--http", action="store_true")
    parser.add_argument("--no-auth", action="store_true")
    args = parser.parse_args()
    if args.self_check:
        self_check()
    elif args.prepare:
        directory = Path(tempfile.mkdtemp(prefix="rengu-webhook-office-"))
        prepare(directory, ca_common_name=f"Rengu office fixture {secrets.token_hex(8)} CA")
        (directory / "bearer-token.txt").write_text(secrets.token_hex(32), "utf-8")
        print(json.dumps({"directory": str(directory), "caFile": str(directory / "ca.pem"), "origin": f"https://{HOST}:{args.port}"}))
    else:
        serve(args.directory, args.outcome, port=args.port, post_delay_seconds=args.post_delay_seconds, http=args.http, no_auth=args.no_auth,
              ontology_id=args.ontology_id, action_type=args.action_type, object_kind=args.object_kind,
              object_id=args.object_id, marker=args.marker, extra_object_ids=args.extra_object_id)
