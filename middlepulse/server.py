"""Loopback-only HTTP dashboard and API."""
from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .health import MAX_MONITORS

STATIC = Path(__file__).resolve().parent / "static"
STATIC_FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
MAX_BODY = 16 * 1024
MONITOR_ID = re.compile(r"^[a-f0-9]{32}$")


class PulseServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, manager, store):
        if address[0] != "127.0.0.1":
            raise ValueError("The dashboard must bind to 127.0.0.1.")
        self.manager = manager
        self.store = store
        self.demo_lock = threading.Lock()
        super().__init__(address, PulseHandler)


class PulseHandler(BaseHTTPRequestHandler):
    server_version = "MiddlewarePulse"
    sys_version = ""

    def log_message(self, format, *args):
        # Prevent URLs or configuration from being retained in access logs.
        pass

    def _valid_host(self):
        port = self.server.server_address[1]
        return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _send(self, status, data, mime="application/json", attachment=None):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src data: 'self'; font-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        if attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status, value):
        self._send(status, json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", errors="replace"))

    def _error(self, status, message):
        self._json(status, {"error": message})

    def _id(self, value):
        if not isinstance(value, str) or not MONITOR_ID.fullmatch(value):
            raise ValueError("Invalid monitor identifier.")
        return value

    def do_GET(self):
        if not self._valid_host():
            return self._error(403, "Unexpected host.")
        target = urlsplit(self.path)
        path = target.path
        if path in STATIC_FILES:
            name, mime = STATIC_FILES[path]
            return self._send(200, (STATIC / name).read_bytes(), mime)
        # Test targets intentionally stay on the user's local dashboard server.
        if path == "/demo/healthy":
            return self._json(200, {"demo": "healthy"})
        if path == "/demo/slow":
            time.sleep(.35)
            return self._json(200, {"demo": "slow"})
        if path == "/demo/unavailable":
            return self._json(503, {"demo": "unavailable"})
        if path == "/api/state":
            return self._json(200, self.server.manager.snapshot())
        try:
            query = parse_qs(target.query, keep_blank_values=True, max_num_fields=5)
            if path == "/api/history":
                mid = self._id(query.get("id", [""])[0])
                limit = int(query.get("limit", ["120"])[0])
                result = self.server.store.history(mid, limit)
                return self._json(200, result) if result is not None else self._error(404, "Monitor not found.")
            if path == "/api/export":
                mid = self._id(query["id"][0]) if "id" in query else None
                data = self.server.store.export_csv(mid)
                if data is None:
                    return self._error(404, "Monitor not found.")
                return self._send(200, data.encode("utf-8"), "text/csv", "middleware-pulse-checks.csv")
        except (ValueError, TypeError):
            return self._error(400, "Invalid query parameters.")
        return self._error(404, "Not found.")

    def do_POST(self):
        if not self._valid_host():
            return self._error(403, "Unexpected host.")
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{self.headers.get('Host')}":
            return self._error(403, "Cross-origin requests are not allowed.")
        if self.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
            return self._error(403, "Cross-origin requests are not allowed.")
        if self.headers.get_content_type() != "application/json" or self.headers.get("X-Middleware-Pulse") != "1":
            return self._error(415, "Expected a local JSON request.")
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._error(411, "Content-Length required.")
        if not 0 <= size <= MAX_BODY:
            return self._error(413, "Request exceeds size limit.")
        try:
            self.connection.settimeout(10)
            raw = self.rfile.read(size)
            if len(raw) != size:
                return self._error(400, "Incomplete request.")
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("Request must be an object.")
            store, manager = self.server.store, self.server.manager
            if self.path == "/api/monitors":
                monitor = store.add(body)
                return self._json(201, monitor)
            if self.path == "/api/demo":
                port = self.server.server_address[1]
                configs = [
                    {"name": "Demo · healthy service", "url": f"http://127.0.0.1:{port}/demo/healthy"},
                    {"name": "Demo · slow service", "url": f"http://127.0.0.1:{port}/demo/slow", "slow_ms": 150},
                    {"name": "Demo · unavailable service", "url": f"http://127.0.0.1:{port}/demo/unavailable"},
                ]
                with self.server.demo_lock:
                    existing = store.snapshot()["monitors"]
                    urls = {m["url"] for m in existing}
                    new = [config for config in configs if config["url"] not in urls]
                    if len(existing) + len(new) > MAX_MONITORS:
                        raise ValueError("Not enough monitor slots for the demo.")
                    for config in new:
                        store.add(config)
                return self._json(200, {"created": len(new)})
            if self.path not in {"/api/monitor/update", "/api/monitor/enabled", "/api/monitor/check", "/api/monitor/delete"}:
                return self._error(404, "Not found.")
            mid = self._id(body.get("id"))
            if self.path == "/api/monitor/update":
                result = store.update(mid, body.get("config"))
                return self._json(200, result) if result else self._error(404, "Monitor not found.")
            if self.path == "/api/monitor/enabled":
                result = store.set_enabled(mid, body.get("enabled"))
                return self._json(200, result) if result else self._error(404, "Monitor not found.")
            if self.path == "/api/monitor/delete":
                if body.get("confirm_delete") is not True:
                    raise ValueError("Confirm deletion of the monitor and its check history.")
                return self._json(200, {"deleted": True}) if store.delete(mid) else self._error(404, "Monitor not found.")
            result = manager.check_now(mid)
            if result == "not-found":
                return self._error(404, "Monitor not found.")
            if result != "started":
                messages = {"already-running": "This monitor is already checking.", "busy": "All check slots are occupied. Try again shortly.",
                            "cooldown": "Wait five seconds between manual checks.", "changed": "Monitor changed. Try again.", "stopped": "Monitor service is stopping."}
                return self._error(409, messages.get(result, "Unable to start check."))
            return self._json(202, {"status": "checking"})
        except (ValueError, UnicodeError, json.JSONDecodeError) as exc:
            return self._error(400, str(exc) if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError) else "Invalid JSON.")
        except (OSError, TimeoutError):
            return
