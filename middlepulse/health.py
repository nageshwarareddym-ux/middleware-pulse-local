"""Bounded, direct HTTP/HTTPS checks. No redirects, credentials or response-body storage."""
from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

MAX_MONITORS = 50
MIN_INTERVAL = 60
MAX_INTERVAL = 86_400
MAX_TIMEOUT = 15
DEFAULTS = {
    "interval_seconds": 60, "timeout_seconds": 5, "expected_min": 200,
    "expected_max": 299, "slow_ms": 1_500, "tls_warn_days": 30,
}
FIELD_NAMES = set(DEFAULTS) | {"name", "url"}
HOST_LABEL = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _clean_host(host):
    if "%" in host:
        raise ValueError("Scoped or escaped hostnames are not supported.")
    try:
        ip = ipaddress.ip_address(host)
        return ip.compressed
    except ValueError:
        pass
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError("Invalid hostname.") from exc
    if len(host) > 253 or not all(HOST_LABEL.fullmatch(part) for part in host.rstrip(".").split(".")):
        raise ValueError("Invalid hostname.")
    return host


def normalize_url(value):
    """Accept only a manually supplied HTTP(S) health URL; never accept embedded auth."""
    if not isinstance(value, str):
        raise ValueError("URL must be text.")
    value = value.strip()
    if not value or len(value) > 2048 or any(ord(c) < 33 or ord(c) == 127 for c in value) or "\\" in value:
        raise ValueError("Enter a valid HTTP or HTTPS URL without spaces.")
    # Query strings frequently carry credentials, so v0.1 intentionally rejects them.
    if "?" in value or "#" in value:
        raise ValueError("Query strings and fragments are not supported. Use a dedicated health endpoint.")
    try:
        parts = urlsplit(value)
        port = parts.port
        host = parts.hostname
    except ValueError as exc:
        raise ValueError("Invalid URL or port.") from exc
    if parts.scheme.lower() not in {"http", "https"} or not host or not parts.netloc:
        raise ValueError("Use an http:// or https:// URL.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("URLs must not contain usernames, passwords or tokens.")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Port must be from 1 to 65535.")
    host = _clean_host(host)
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    path = parts.path or "/"
    if not path.isascii() or re.search(r"%(?![a-fA-F0-9]{2})", path):
        raise ValueError("Paths must use percent encoding for non-ASCII characters.")
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError("Use an absolute health endpoint path.")
    return urlunsplit((parts.scheme.lower(), authority, path, "", ""))


def _integer(value, label, low, high):
    # Reject booleans, floats, NaN and silently truncated values.
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError(f"{label} must be a whole number from {low} to {high}.")
    return value


def validate_config(config):
    if not isinstance(config, dict):
        raise ValueError("Monitor configuration must be an object.")
    unknown = config.keys() - FIELD_NAMES
    if unknown:
        raise ValueError("Unexpected monitor configuration fields.")
    name = config.get("name", "")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80 or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValueError("Name must contain 1–80 printable characters.")
    result = {"name": name.strip(), "url": normalize_url(config.get("url", ""))}
    for key, low, high, label in [
        ("interval_seconds", MIN_INTERVAL, MAX_INTERVAL, "Check interval (seconds)"),
        ("timeout_seconds", 1, MAX_TIMEOUT, "Timeout (seconds)"),
        ("expected_min", 100, 599, "Minimum expected HTTP status"),
        ("expected_max", 100, 599, "Maximum expected HTTP status"),
        ("slow_ms", 50, 60_000, "Slow response threshold (ms)"),
        ("tls_warn_days", 1, 365, "TLS warning threshold (days)"),
    ]:
        result[key] = _integer(config.get(key, DEFAULTS[key]), label, low, high)
    if result["expected_min"] > result["expected_max"]:
        raise ValueError("Minimum expected status cannot exceed maximum.")
    return result


def tls_context(ca_file=None):
    context = ssl.create_default_context()
    if ca_file:
        # Add administrator-supplied trust anchors; never turn verification off.
        context.load_verify_locations(cafile=ca_file)
    return context


def check_endpoint(config, *, context=None):
    """One direct GET, timed through response headers. No follow-up requests."""
    cfg = validate_config({k: config[k] for k in FIELD_NAMES if k in config})
    parts = urlsplit(cfg["url"])
    start = time.monotonic()
    conn = None
    tls_expires_at = None
    tls_days_remaining = None
    http_status = None

    def finish(status, reason, error_kind=None, available=False):
        return {
            "checked_at": utc_now(), "status": status, "available": available,
            "http_status": http_status, "latency_ms": round((time.monotonic() - start) * 1000, 1),
            "tls_expires_at": tls_expires_at, "tls_days_remaining": tls_days_remaining,
            "reason": reason, "error_kind": error_kind,
        }

    try:
        if parts.scheme == "https":
            ctx = context or tls_context()
            if ctx.verify_mode != ssl.CERT_REQUIRED or not ctx.check_hostname:
                raise ValueError("TLS verification must remain enabled.")
            conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=cfg["timeout_seconds"], context=ctx)
        else:
            conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=cfg["timeout_seconds"])
        conn.connect()
        if parts.scheme == "https":
            cert = conn.sock.getpeercert()
            if cert.get("notAfter"):
                expires = ssl.cert_time_to_seconds(cert["notAfter"])
                tls_expires_at = datetime.fromtimestamp(expires, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
                tls_days_remaining = round((expires - time.time()) / 86400, 3)
        conn.request("GET", parts.path, headers={"User-Agent": "MiddlewarePulseLocal/0.1.0", "Accept": "*/*", "Connection": "close"})
        response = conn.getresponse()
        http_status = response.status
        # Close without reading or retaining potentially sensitive response bodies.
        response.close()
        if not cfg["expected_min"] <= http_status <= cfg["expected_max"]:
            return finish("down", f"Unexpected HTTP {http_status} (expected {cfg['expected_min']}–{cfg['expected_max']}).", "unexpected-status")
        warnings = []
        if (time.monotonic() - start) * 1000 >= cfg["slow_ms"]:
            warnings.append("Response headers exceeded the latency threshold.")
        if tls_days_remaining is not None and tls_days_remaining <= cfg["tls_warn_days"]:
            warnings.append("Verified TLS certificate expires within the warning threshold.")
        if warnings:
            return finish("degraded", " ".join(warnings), "threshold-warning", True)
        return finish("up", f"HTTP {http_status} matched the expected range.", available=True)
    except ssl.SSLCertVerificationError:
        return finish("down", "TLS certificate or hostname verification failed. Check the trust chain and expiry.", "tls-verification")
    except ssl.SSLError:
        return finish("down", "TLS handshake failed.", "tls-error")
    except (socket.timeout, TimeoutError):
        return finish("down", "Connection or response timed out.", "timeout")
    except socket.gaierror:
        return finish("down", "DNS lookup failed.", "dns-failure")
    except (OSError, http.client.HTTPException):
        return finish("down", "Connection or HTTP protocol failed.", "connection-error")
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
