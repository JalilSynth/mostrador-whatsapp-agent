"""SQLite storage: inbox, outbox, conversations, orders and traces.

The inbox is keyed by WhatsApp message id, so Meta's webhook retries are no-ops. A turn commits its
replies (outbox) and marks its messages done in one transaction, so a crash can't lose or repeat a turn.
"""

from __future__ import annotations

import csv
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from importlib import resources

SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox(
  wamid TEXT PRIMARY KEY, wa_id TEXT NOT NULL, ts REAL NOT NULL, type TEXT NOT NULL,
  body TEXT NOT NULL, received REAL NOT NULL, status TEXT NOT NULL DEFAULT 'pending');
CREATE INDEX IF NOT EXISTS inbox_pending ON inbox(status, wa_id);
CREATE TABLE IF NOT EXISTS conversations(
  wa_id TEXT PRIMARY KEY, name TEXT, mode TEXT NOT NULL DEFAULT 'bot',
  last_inbound REAL, handoff_reason TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS transcript(
  id INTEGER PRIMARY KEY, wa_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY, idem TEXT UNIQUE NOT NULL, wa_id TEXT NOT NULL, payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued', wamid TEXT, error TEXT, created REAL NOT NULL,
  category TEXT, billable INTEGER);
CREATE INDEX IF NOT EXISTS outbox_wamid ON outbox(wamid);
CREATE TABLE IF NOT EXISTS products(
  sku TEXT PRIMARY KEY, name TEXT, price REAL, unit TEXT, stock INTEGER, keywords TEXT);
CREATE TABLE IF NOT EXISTS orders(
  folio TEXT PRIMARY KEY, wa_id TEXT NOT NULL, status TEXT NOT NULL, items TEXT NOT NULL,
  total REAL NOT NULL, delivery TEXT NOT NULL, address TEXT, eta TEXT, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS drafts(
  token TEXT PRIMARY KEY, wa_id TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS spans(
  id INTEGER PRIMARY KEY, trace_id TEXT, span_id TEXT, parent_id TEXT, wa_id TEXT, name TEXT,
  start REAL, end REAL, attrs TEXT);
CREATE INDEX IF NOT EXISTS spans_trace ON spans(trace_id);
"""


class Store:
    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self._depth = 0
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        if not self.one("SELECT 1 FROM products LIMIT 1"):
            self._load_catalog()

    def _load_catalog(self) -> None:
        text = resources.files("mostrador").joinpath("data/catalog.csv").read_text("utf-8")
        with self.tx():
            for r in csv.DictReader(text.splitlines()):
                self.run("INSERT INTO products VALUES(?,?,?,?,?,?)", r["sku"], r["name"], float(r["price"]),
                         r["unit"], int(r["stock"]), r["keywords"])

    @contextmanager
    def tx(self):
        """Nested calls join the outer transaction."""
        with self.lock:
            outer = self._depth == 0
            if outer:
                self.db.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if outer:
                    self.db.execute("ROLLBACK")
                raise
            self._depth -= 1
            if outer:
                self.db.execute("COMMIT")

    def run(self, sql: str, *args) -> int:
        with self.lock:
            return self.db.execute(sql, args).rowcount

    def all(self, sql: str, *args) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql: str, *args) -> dict | None:
        rows = self.all(sql, *args)
        return rows[0] if rows else None

    # --- messages -------------------------------------------------------------------------------

    def add_inbound(self, wamid: str, wa_id: str, name: str, ts: float, type_: str, body: dict) -> bool:
        """Store an inbound message. False when the id was already seen (a webhook retry)."""
        now = time.time()
        with self.tx():
            new = self.run("INSERT OR IGNORE INTO inbox(wamid,wa_id,ts,type,body,received) VALUES(?,?,?,?,?,?)",
                           wamid, wa_id, ts, type_, json.dumps(body, ensure_ascii=False), now)
            if new:
                self.run("""INSERT INTO conversations(wa_id,name,last_inbound,updated) VALUES(?,?,?,?)
                            ON CONFLICT(wa_id) DO UPDATE SET name=excluded.name, updated=excluded.updated,
                            last_inbound=max(coalesce(last_inbound,0), excluded.last_inbound)""",
                         wa_id, name, ts, now)
        return bool(new)

    def pending(self, wa_id: str) -> list[dict]:
        return self.all("SELECT * FROM inbox WHERE wa_id=? AND status='pending' ORDER BY ts, received", wa_id)

    def log(self, wa_id: str, role: str, content: str) -> None:
        self.run("INSERT INTO transcript(wa_id,role,content,ts) VALUES(?,?,?,?)", wa_id, role, content, time.time())

    def queue(self, idem: str, wa_id: str, payload: dict) -> None:
        self.run("INSERT OR IGNORE INTO outbox(idem,wa_id,payload,created) VALUES(?,?,?,?)", idem, wa_id,
                 json.dumps(payload, ensure_ascii=False), time.time())

    def set_mode(self, wa_id: str, mode: str, reason: str | None = None) -> None:
        self.run("UPDATE conversations SET mode=?, handoff_reason=?, updated=? WHERE wa_id=?",
                 mode, reason, time.time(), wa_id)
