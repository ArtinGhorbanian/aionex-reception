"""Run with python -B check_example.py. No n8n instance or credentials needed."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, closing
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock
from uuid import UUID

from ledger import Handler, initialize, reserve, server


ROOT = Path(__file__).resolve().parent
WORKFLOW = json.loads((ROOT / "booking-retry.json").read_text(encoding="utf-8"))
NODES = [n for n in WORKFLOW["nodes"] if n["type"] != "n8n-nodes-base.stickyNote"]
START, FIELDS, HTTP, CODE = NODES
SAMPLE = {f["name"]: f["value"] for f in FIELDS["parameters"]["assignments"]["assignments"]}


@contextmanager
def running(path):
    with server(path, port=0) as http:
        thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield http.server_port
        finally:
            http.shutdown()
            thread.join()


def post(port, body):
    with closing(HTTPConnection("127.0.0.1", port, timeout=6)) as client:
        client.request("POST", "/reserve", json.dumps(body), {"Content-Type": "application/json"})
        response = client.getresponse()
        return response.status, json.loads(response.read())


def verdict(item):
    # Execute the included Code node verbatim with only its one n8n input stubbed.
    code = ("const $json = JSON.parse(process.argv[1]);"
            "const run = () => {\n" + CODE["parameters"]["jsCode"] +
            "\n};console.log(JSON.stringify(run().json));")
    return json.loads(subprocess.check_output(["node", "-e", code, json.dumps(item)], timeout=8))


class BookingExample(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "scratch.sqlite3"

    def test_workflow_structure_and_body_mapping(self):
        nodes = WORKFLOW["nodes"]
        self.assertIs(WORKFLOW["active"], False)
        self.assertEqual(WORKFLOW["settings"]["executionOrder"], "v1")
        self.assertEqual(WORKFLOW["pinData"], {})
        self.assertEqual(CODE["parameters"]["mode"], "runOnceForEachItem")
        self.assertEqual(SAMPLE, {"request_id": "req_00000001", "slot_id": "slot_A"})
        self.assertEqual(len(nodes), len({UUID(n["id"]) for n in nodes}))
        self.assertEqual(len(nodes), len({n["name"] for n in nodes}))
        for node in nodes:
            self.assertNotIn("credentials", node)
            self.assertIsInstance(node["parameters"], dict)
            self.assertEqual(len(node["position"]), 2)
            self.assertTrue(all(isinstance(value, (int, float)) for value in node["position"]))
            self.assertTrue(node["name"].strip())
            self.assertTrue(node["type"].startswith("n8n-nodes-base."))
            if node["type"] == "n8n-nodes-base.stickyNote":
                self.assertTrue(node["parameters"]["content"].strip())
        self.assertEqual([(n["type"].split(".")[-1], n["typeVersion"]) for n in NODES],
                         [("manualTrigger", 1), ("set", 3.4), ("httpRequest", 4.2), ("code", 2)])
        self.assertEqual(WORKFLOW["connections"], {
            a["name"]: {"main": [[{"node": b["name"], "type": "main", "index": 0}]]}
            for a, b in zip(NODES, NODES[1:])
        })
        http = HTTP["parameters"]
        self.assertIs(HTTP["retryOnFail"], True)
        self.assertEqual((HTTP["maxTries"], HTTP["waitBetweenTries"], http["options"]["timeout"]),
                         (2, 1000, 6000))
        self.assertEqual(http["url"], "http://127.0.0.1:8768/reserve")
        self.assertEqual((http["method"], http["sendBody"], http["contentType"]), ("POST", True, "json"))
        self.assertEqual(http["bodyParameters"]["parameters"], [
            {"name": key, "value": "={{ $json." + key + " }}"} for key in ("request_id", "slot_id")
        ])

    def test_reply_lost_after_commit(self):
        initialize(self.path)
        handler = Handler.__new__(Handler)
        handler.requestline = "POST /reserve HTTP/1.1"
        handler.request_version = "HTTP/1.1"
        handler.wfile = Mock()
        handler.wfile.write.side_effect = [None, BrokenPipeError()]
        handler.reply(200, reserve(self.path, SAMPLE))
        self.assertTrue(handler.close_connection)
        self.assertEqual(handler.wfile.write.call_count, 2)
        self.assertEqual(reserve(self.path, SAMPLE), {"status": "booked", "replayed": True})

    def test_restart_and_replay_through_http_and_javascript(self):
        with running(self.path) as port:
            code, first = post(port, SAMPLE)
            self.assertEqual(code, 200)
            self.assertTrue(verdict(first)["created"])
        with running(self.path) as port:
            other = dict(SAMPLE, request_id="req_00000002")
            for payload, outcome, replay in (
                (SAMPLE, "booked", True),
                (dict(SAMPLE, slot_id="slot_B"), "key_conflict", False),
                (other, "slot_taken", False),
                (other, "slot_taken", True),
            ):
                code, result = post(port, payload)
                self.assertEqual(code, 200)
                self.assertEqual(result, {"status": outcome, "replayed": replay})
                self.assertFalse(verdict(result)["created"])
            self.assertEqual(post(port, dict(SAMPLE, extra="reject"))[0], 400)
            self.assertEqual(post(port, dict(SAMPLE, request_id="bad"))[0], 400)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 2)

    def test_simultaneous_retries_and_rival_attempts(self):
        initialize(self.path)
        for slot, distinct in (("slot_A", False), ("slot_B", True)):
            gate = threading.Barrier(6, timeout=5)

            def attempt(i):
                gate.wait()
                identifier = f"req_{i + 10:08x}" if distinct else "req_00000001"
                return reserve(self.path, {"request_id": identifier, "slot_id": slot})

            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(attempt, range(6)))
            self.assertEqual(results.count({"status": "booked", "replayed": False}), 1)
            expected = {"status": "slot_taken" if distinct else "booked", "replayed": not distinct}
            self.assertEqual(results.count(expected), 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
