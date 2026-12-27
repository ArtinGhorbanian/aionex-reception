"""Loopback-only booking exercise. The SQLite write is the entire reservation."""
import argparse
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3


def initialize(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS attempts (
                request_id TEXT PRIMARY KEY NOT NULL,
                slot_id TEXT NOT NULL,
                outcome TEXT NOT NULL CHECK(outcome IN ('booked', 'slot_taken'))
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_booking_per_slot
                ON attempts(slot_id) WHERE outcome = 'booked';
        """)


def reserve(path, item):
    if (not isinstance(item, dict) or set(item) != {"request_id", "slot_id"}
            or not isinstance(item["request_id"], str)
            or not re.fullmatch(r"req_[0-9a-f]{8}", item["request_id"])
            or not isinstance(item["slot_id"], str)
            or not re.fullmatch(r"slot_[A-Z]", item["slot_id"])):
        raise ValueError("Invalid sample identifiers")

    request, slot = item["request_id"], item["slot_id"]
    # Each worker gets its own connection. Take the writer lock before looking
    # up either key so rival requests cannot both observe a free slot.
    with closing(sqlite3.connect(path, timeout=3)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute(
            "SELECT slot_id, outcome FROM attempts WHERE request_id=?", (request,)
        ).fetchone()
        if previous:
            if previous[0] != slot:
                return {"status": "key_conflict", "replayed": False}
            return {"status": previous[1], "replayed": True}

        taken = db.execute(
            "SELECT 1 FROM attempts WHERE slot_id=? AND outcome='booked'", (slot,)
        ).fetchone()
        outcome = "slot_taken" if taken else "booked"
        db.execute("INSERT INTO attempts VALUES (?, ?, ?)", (request, slot, outcome))
        return {"status": outcome, "replayed": False}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, result):
        body = json.dumps(result).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionError, TimeoutError):
            # A client can disconnect after commit. Its retry reads the saved decision.
            self.close_connection = True

    def do_POST(self):
        self.connection.settimeout(4)
        if (self.path != "/reserve" or "Origin" in self.headers
                or self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"):
            return self.reply(403, {"status": "local_only"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if (not 0 < size <= 256 or "Transfer-Encoding" in self.headers
                    or self.headers.get_content_type() != "application/json"):
                raise ValueError
            result = reserve(self.server.database, json.loads(self.rfile.read(size)))
        except (ValueError, TimeoutError):
            return self.reply(400, {"status": "invalid_request"})
        except sqlite3.Error:
            return self.reply(503, {"status": "storage_error"})
        self.reply(200, result)


def server(path, port=8768):
    initialize(path)
    instance = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    instance.database = path
    return instance


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(__file__).with_name("sample.sqlite3"))
    args = parser.parse_args()
    with server(args.db) as http:
        print("Listening on http://127.0.0.1:8768/reserve. Press Ctrl+C to stop.")
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
