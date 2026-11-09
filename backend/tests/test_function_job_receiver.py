"""Standalone receiver checks using only stdlib mocks, without database or process fixtures."""

import importlib.util
import io
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

module_path = Path(__file__).resolve().parents[1] / "scripts" / "function_job_receiver.py"
spec = importlib.util.spec_from_file_location("function_job_receiver", module_path)
receiver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receiver)


def request(**changes):
    return {"v": 1, "requestId": "FJ-one", "functionId": "FN-one", "version": "v1.0.0",
            "revision": "cpu-v1", "input": {}, "deadlineAt": "2099-01-01T00:00:00+00:00", **changes}


def post_handler(value):
    raw = receiver.encoded(value).encode()
    handler_type = receiver.handler_for("unused.sqlite", "cpu-v1", "", False, "instance", Mock())
    handler = handler_type.__new__(handler_type)
    handler.path = "/jobs"
    handler.headers = {"Content-Length": str(len(raw)), "Idempotency-Key": value["requestId"]}
    handler.rfile = io.BytesIO(raw)
    handler.reply = Mock()
    handler.result = Mock()
    return handler


class ReceiverContractTests(unittest.TestCase):
    def test_full_input_budget_has_separate_bounded_envelope_space(self):
        overhead = len(receiver.encoded({"payload": ""}).encode())
        inputs = {"payload": "a" * (receiver.MAX_BYTES - overhead)}
        value = request(input=inputs)
        self.assertEqual(len(receiver.encoded(inputs).encode()), receiver.MAX_BYTES)
        self.assertGreater(len(receiver.encoded(value).encode()), receiver.MAX_BYTES)
        self.assertLessEqual(len(receiver.encoded(value).encode()), receiver.MAX_REQUEST_BYTES)
        handler, conn = post_handler(value), MagicMock()
        conn.execute.return_value.fetchone.return_value = None
        with patch.object(receiver, "connection", return_value=nullcontext(conn)):
            handler.do_POST()
        handler.reply.assert_not_called()
        handler.result.assert_called_once_with("FJ-one", 202)

    def test_input_cannot_consume_the_envelope_allowance(self):
        overhead = len(receiver.encoded({"payload": ""}).encode())
        handler = post_handler(request(input={"payload": "a" * (receiver.MAX_BYTES - overhead + 1)}))
        with patch.object(receiver, "connection") as connect:
            handler.do_POST()
        self.assertEqual(handler.reply.call_args.args[0], 400)
        handler.result.assert_not_called()
        connect.assert_not_called()

    def test_entire_request_remains_bounded(self):
        handler = post_handler(request())
        handler.headers["Content-Length"] = str(receiver.MAX_REQUEST_BYTES + 1)
        with patch.object(receiver, "connection") as connect:
            handler.do_POST()
        self.assertEqual(handler.reply.call_args.args[0], 400)
        connect.assert_not_called()

    def test_metadata_is_typed_and_bounded_before_persistence(self):
        cases = [("functionId", ""), ("functionId", "x" * 65), ("functionId", []),
                 ("version", ""), ("version", "x" * 33), ("version", []),
                 ("deadlineAt", "x" * 65), ("deadlineAt", [])]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                handler = post_handler(request(**{field: value}))
                with patch.object(receiver, "connection") as connect:
                    handler.do_POST()
                self.assertEqual(handler.reply.call_args.args[0], 400)
                connect.assert_not_called()

    def test_supervisor_cleans_owned_children_on_normal_and_exceptional_exit(self):
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted):
                conn, child, stop = MagicMock(), Mock(), Mock()
                conn.execute.return_value.fetchone.return_value = ("FJ-one", receiver.encoded(request()))
                child.is_alive.return_value = True
                stop.wait.side_effect = [False, False if interrupted else True]
                connections = [nullcontext(conn), nullcontext(MagicMock())]
                if interrupted:
                    connections.append(RuntimeError("supervisor interrupted"))
                with patch.object(receiver, "connection", side_effect=connections), \
                        patch.object(receiver.multiprocessing, "Process", return_value=child):
                    if interrupted:
                        with self.assertRaises(RuntimeError):
                            receiver.supervise("unused.sqlite", None, stop, "instance")
                    else:
                        receiver.supervise("unused.sqlite", None, stop, "instance")
                child.start.assert_called_once()
                child.terminate.assert_called_once()
                child.join.assert_called_once_with(timeout=2)


if __name__ == "__main__":
    unittest.main()
