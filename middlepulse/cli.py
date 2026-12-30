"""Command line and local dashboard launcher."""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .health import check_endpoint, tls_context
from .scheduler import MonitorManager
from .server import PulseServer
from .store import Store


def serve(port, directory, ca_file):
    if not 1024 <= port <= 65535:
        raise ValueError("Port must be from 1024 to 65535.")
    context = tls_context(ca_file)
    store = Store(directory)
    manager = MonitorManager(store, context)
    try:
        with PulseServer(("127.0.0.1", port), manager, store) as server:
            print(f"Middleware Pulse Local is running at http://127.0.0.1:{port}", flush=True)
            print("Checks are performed only while this process is running. Ctrl+C to stop.", flush=True)
            manager.start()
            try:
                server.serve_forever(poll_interval=.25)
            except KeyboardInterrupt:
                print("\nMonitoring stopped.")
    finally:
        manager.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="middlepulse", description="Local HTTP/HTTPS middleware health checks.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    dashboard = sub.add_parser("serve", help="Start dashboard and scheduler")
    dashboard.add_argument("--port", type=int, default=8770)
    dashboard.add_argument("--data-dir", default="middlepulse-data", help="Directory for local SQLite history")
    dashboard.add_argument("--ca-file", help="Add a trusted PEM CA certificate (verification stays enabled)")
    check = sub.add_parser("check", help="Check one authorized endpoint once (does not persist data)")
    check.add_argument("url")
    check.add_argument("--timeout", type=int, default=5)
    check.add_argument("--expected-min", type=int, default=200)
    check.add_argument("--expected-max", type=int, default=299)
    check.add_argument("--slow-ms", type=int, default=1500)
    check.add_argument("--tls-warn-days", type=int, default=30)
    check.add_argument("--ca-file", help="Add a trusted PEM CA certificate")
    check.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            serve(args.port, args.data_dir, args.ca_file)
            return 0
        config = {"name": "CLI check", "url": args.url, "timeout_seconds": args.timeout,
                  "expected_min": args.expected_min, "expected_max": args.expected_max,
                  "slow_ms": args.slow_ms, "tls_warn_days": args.tls_warn_days}
        result = check_endpoint(config, context=tls_context(args.ca_file))
        if args.format == "json":
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(f"{result['status'].upper()} | HTTP {result['http_status'] or '—'} | {result['latency_ms']} ms")
            print(result["reason"])
            if result["tls_expires_at"]:
                print(f"TLS expiry: {result['tls_expires_at']} ({result['tls_days_remaining']:.1f} days remaining)")
        return {"up": 0, "down": 1, "degraded": 2}[result["status"]]
    except (OSError, ValueError) as exc:
        print(f"middlepulse: {exc}", file=sys.stderr)
        return 1
