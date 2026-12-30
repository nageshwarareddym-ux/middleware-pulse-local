"""SQLite-backed monitor configuration and bounded local check history."""
from __future__ import annotations

import csv
import io
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .health import MAX_MONITORS, utc_now, validate_config

MAX_HISTORY = 5000
MAX_HISTORY_RESPONSE = 500
CONFIG_FIELDS = ("name", "url", "interval_seconds", "timeout_seconds", "expected_min", "expected_max", "slow_ms", "tls_warn_days")
RESULT_FIELDS = ("checked_at", "status", "available", "http_status", "latency_ms", "tls_expires_at", "tls_days_remaining", "reason", "error_kind")

SCHEMA = """
CREATE TABLE IF NOT EXISTS monitors (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL,
  interval_seconds INTEGER NOT NULL, timeout_seconds INTEGER NOT NULL,
  expected_min INTEGER NOT NULL, expected_max INTEGER NOT NULL,
  slow_ms INTEGER NOT NULL, tls_warn_days INTEGER NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1, revision INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  monitor_id TEXT NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
  revision INTEGER NOT NULL, checked_at TEXT NOT NULL, status TEXT NOT NULL,
  available INTEGER NOT NULL, http_status INTEGER, latency_ms REAL,
  tls_expires_at TEXT, tls_days_remaining REAL,
  reason TEXT NOT NULL, error_kind TEXT
);
CREATE INDEX IF NOT EXISTS check_monitor_revision ON checks(monitor_id,revision,id DESC);
CREATE INDEX IF NOT EXISTS check_monitor_time ON checks(monitor_id,revision,checked_at);
CREATE INDEX IF NOT EXISTS check_monitor_id ON checks(monitor_id,id DESC);
"""


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "monitor.sqlite3"
        self._write_lock = threading.Lock()
        with self.connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _monitor(row):
        result = dict(row)
        result["enabled"] = bool(result["enabled"])
        return result

    @staticmethod
    def _check(row):
        if row is None:
            return None
        result = dict(row)
        result["available"] = bool(result["available"])
        return result

    def add(self, config):
        cfg = validate_config(config)
        mid = uuid.uuid4().hex
        now = utc_now()
        with self._write_lock, self.connect() as conn:
            if conn.execute("SELECT COUNT(*) FROM monitors").fetchone()[0] >= MAX_MONITORS:
                raise ValueError(f"Limit of {MAX_MONITORS} monitors reached.")
            conn.execute("INSERT INTO monitors (id," + ",".join(CONFIG_FIELDS) + ",created_at,updated_at) VALUES (" + ",".join(["?"] * 11) + ")",
                         [mid, *(cfg[k] for k in CONFIG_FIELDS), now, now])
        return self.get(mid)

    def get(self, mid):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM monitors WHERE id=?", (mid,)).fetchone()
        return self._monitor(row) if row else None

    def update(self, mid, config):
        cfg = validate_config(config)
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT * FROM monitors WHERE id=?", (mid,)).fetchone()
            if row is None:
                return None
            # Keep old history isolated from a materially changed configuration.
            changed = any(row[k] != cfg[k] for k in CONFIG_FIELDS if k not in {"name", "interval_seconds"})
            conn.execute("UPDATE monitors SET " + ",".join(k + "=?" for k in CONFIG_FIELDS) +
                         ",revision=revision+?,updated_at=? WHERE id=?",
                         [*(cfg[k] for k in CONFIG_FIELDS), int(changed), utc_now(), mid])
        return self.get(mid)

    def set_enabled(self, mid, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("Enabled must be true or false.")
        with self._write_lock, self.connect() as conn:
            cursor = conn.execute("UPDATE monitors SET enabled=?,updated_at=? WHERE id=?", (int(enabled), utc_now(), mid))
            if not cursor.rowcount:
                return None
        return self.get(mid)

    def delete(self, mid):
        with self._write_lock, self.connect() as conn:
            return bool(conn.execute("DELETE FROM monitors WHERE id=?", (mid,)).rowcount)

    def record(self, monitor, result):
        mid, revision = monitor["id"], monitor["revision"]
        with self._write_lock, self.connect() as conn:
            row = conn.execute("SELECT revision FROM monitors WHERE id=?", (mid,)).fetchone()
            if row is None or row["revision"] != revision:
                return False
            conn.execute("INSERT INTO checks (monitor_id,revision," + ",".join(RESULT_FIELDS) + ") VALUES (" + ",".join(["?"] * 11) + ")",
                         [mid, revision, *(result[k] for k in RESULT_FIELDS)])
            conn.execute("DELETE FROM checks WHERE monitor_id=? AND id < COALESCE((SELECT id FROM checks WHERE monitor_id=? ORDER BY id DESC LIMIT 1 OFFSET ?),0)", (mid, mid, MAX_HISTORY-1))
        return True

    def due_monitors(self):
        with self.connect() as conn:
            rows = conn.execute("""SELECT m.*, (
              SELECT checked_at FROM checks c WHERE c.monitor_id=m.id AND c.revision=m.revision
              ORDER BY c.id DESC LIMIT 1) AS latest_checked_at FROM monitors m WHERE enabled=1
              ORDER BY latest_checked_at ASC, created_at ASC""").fetchall()
        return [self._monitor(row) for row in rows]

    def snapshot(self):
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        monitors = []
        summary = {"total": 0, "up": 0, "degraded": 0, "down": 0, "pending": 0, "paused": 0,
                   "samples_24h": 0, "available_24h": 0, "availability_pct": None}
        with self.connect() as conn:
            for row in conn.execute("SELECT * FROM monitors ORDER BY created_at ASC,id ASC").fetchall():
                monitor = self._monitor(row)
                mid, rev = monitor["id"], monitor["revision"]
                latest = self._check(conn.execute("SELECT * FROM checks WHERE monitor_id=? AND revision=? ORDER BY id DESC LIMIT 1", (mid, rev)).fetchone())
                count, available = conn.execute("SELECT COUNT(*), COALESCE(SUM(available),0) FROM checks WHERE monitor_id=? AND revision=? AND checked_at>=?", (mid, rev, cutoff)).fetchone()
                monitor["latest"] = latest
                monitor["samples_24h"] = count
                monitor["available_24h"] = available
                monitor["availability_pct"] = round(100 * available / count, 2) if count else None
                summary["total"] += 1
                summary["paused" if not monitor["enabled"] else latest["status"] if latest else "pending"] += 1
                summary["samples_24h"] += count
                summary["available_24h"] += available
                monitors.append(monitor)
        if summary["samples_24h"]:
            summary["availability_pct"] = round(100 * summary["available_24h"] / summary["samples_24h"], 2)
        return {"monitors": monitors, "summary": summary, "generated_at": utc_now()}

    def history(self, mid, limit=120):
        limit = max(1, min(MAX_HISTORY_RESPONSE, int(limit)))
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM monitors WHERE id=?", (mid,)).fetchone()
            if row is None:
                return None
            rows = conn.execute("SELECT * FROM checks WHERE monitor_id=? AND revision=? ORDER BY id DESC LIMIT ?", (mid, row["revision"], limit)).fetchall()
            return {"monitor": self._monitor(row), "checks": [self._check(r) for r in rows]}

    def export_csv(self, mid=None):
        def cell(value):
            text = "" if value is None else str(value)
            return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text
        output = io.StringIO()
        fields = ("monitor_id", "name", "url", "revision") + RESULT_FIELDS
        writer = csv.writer(output)
        writer.writerow(fields)
        with self.connect() as conn:
            if mid is not None and not conn.execute("SELECT 1 FROM monitors WHERE id=?", (mid,)).fetchone():
                return None
            sql = "SELECT c.*, m.name, m.url FROM checks c JOIN monitors m ON c.monitor_id=m.id AND c.revision=m.revision"
            params = ()
            if mid is not None:
                sql += " WHERE m.id=?"
                params = (mid,)
            sql += " ORDER BY c.id DESC"
            for row in conn.execute(sql, params):
                writer.writerow([cell(row[k]) for k in fields])
        return output.getvalue()
