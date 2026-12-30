"""Small in-process scheduler; checks run only while the local application runs."""
from __future__ import annotations

import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from .health import check_endpoint, utc_now

MAX_PARALLEL = 4
MIN_MANUAL_INTERVAL = 5


class MonitorManager:
    def __init__(self, store, context: ssl.SSLContext, *, check_fn=check_endpoint):
        self.store = store
        self.context = context
        self.check_fn = check_fn
        self._lock = threading.Lock()
        self._running = set()
        self._stop = threading.Event()
        self._executor = ThreadPoolExecutor(max_workers=MAX_PARALLEL, thread_name_prefix="pulse-check")
        self._scheduler = None

    def start(self):
        if self._scheduler is None:
            self._scheduler = threading.Thread(target=self._loop, daemon=True, name="pulse-scheduler")
            self._scheduler.start()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                # A temporary SQLite lock should not stop future checks.
                pass
            self._stop.wait(1)

    def tick(self):
        now = time.time()
        for monitor in self.store.due_monitors():
            latest = monitor["latest_checked_at"]
            due = not latest or now - datetime.fromisoformat(latest.replace("Z", "+00:00")).timestamp() >= monitor["interval_seconds"]
            if due:
                self._submit(monitor, automatic=True)

    def _submit(self, monitor, *, automatic=False):
        mid = monitor["id"]
        with self._lock:
            if self._stop.is_set():
                return "stopped"
            if mid in self._running:
                return "already-running"
            if len(self._running) >= MAX_PARALLEL:
                return "busy"
            # Re-read current configuration so a deleted/edited monitor cannot
            # enqueue an outdated check between a scheduler snapshot and submit.
            current = self.store.get(mid)
            if current is None:
                return "not-found"
            if current["revision"] != monitor["revision"]:
                return "changed"
            if automatic and not current["enabled"]:
                return "paused"
            history = self.store.history(mid, 1)
            latest = history["checks"][0]["checked_at"] if history and history["checks"] else None
            if latest:
                elapsed = time.time() - datetime.fromisoformat(latest.replace("Z", "+00:00")).timestamp()
                if elapsed < (current["interval_seconds"] if automatic else MIN_MANUAL_INTERVAL):
                    return "not-due" if automatic else "cooldown"
            self._running.add(mid)
            try:
                self._executor.submit(self._run, current)
            except RuntimeError:
                self._running.discard(mid)
                return "stopped"
            return "started"

    def check_now(self, mid):
        monitor = self.store.get(mid)
        if not monitor:
            return "not-found"
        return self._submit(monitor)

    def _run(self, monitor):
        try:
            result = self.check_fn(monitor, context=self.context)
            self.store.record(monitor, result)
        except Exception:
            # Store only a bounded error category, never exception bodies or secrets.
            try:
                self.store.record(monitor, {
                    "checked_at": utc_now(), "status": "down", "available": False,
                    "http_status": None, "latency_ms": None, "tls_expires_at": None,
                    "tls_days_remaining": None, "reason": "Local check failed unexpectedly.",
                    "error_kind": "internal-error",
                })
            except Exception:
                pass
        finally:
            with self._lock:
                self._running.discard(monitor["id"])

    def snapshot(self):
        result = self.store.snapshot()
        with self._lock:
            running = set(self._running)
        for monitor in result["monitors"]:
            monitor["checking"] = monitor["id"] in running
        result["running_checks"] = len(running)
        return result

    def close(self):
        self._stop.set()
        if self._scheduler:
            self._scheduler.join(timeout=3)
        self._executor.shutdown(wait=True, cancel_futures=True)
