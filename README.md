# Middleware Pulse Local

A local-first, open-source HTTP and HTTPS health monitor for middleware administrators. Monitor authorized JBoss EAP, WildFly, Spring Boot, Tomcat, and other HTTP service endpoints from one dashboard without sending endpoint data to an external service.

## Quick start

**Requirements:** Python 3.10 or newer and a modern web browser. No runtime Python dependencies.

```bash
git clone https://github.com/nageshwarareddym-ux/middleware-pulse-local.git
cd middleware-pulse-local
python -m middlepulse serve
```

Open [http://127.0.0.1:8770](http://127.0.0.1:8770). On Windows, use `py -m middlepulse serve` if `python` is unavailable.

Choose **Load local demo** to add three synthetic endpoints served by the same process: healthy, slow and unavailable. The demo does not contact third-party services. Then add your own authorized health endpoint with **Add monitor**. Stop monitoring with Ctrl+C.

Optional installation: `python -m pip install .`, then run `middlepulse serve`.

## What it does

- Schedule checks every 60 seconds to 24 hours, or trigger a manual check.
- Check HTTP status against a configurable expected range, duration through response headers, and verified HTTPS leaf certificate expiration.
- Display healthy, degraded, down, pending and paused states.
- View recent latency samples, status history, monitor-specific details and sampled availability over the last 24 hours.
- Edit, pause, resume or remove monitors; export current-configuration check history to CSV.
- Keep monitor configurations and results locally in SQLite; no cloud account, telemetry or external frontend dependencies.

### Example endpoint configuration

These are illustrative localhost URLs, not discovered or enabled endpoints. Add them only if your server exposes an authorized read-only health route. Ports and paths vary with your installation.

| Middleware | Example URL | Notes |
| --- | --- | --- |
| JBoss EAP / WildFly | `http://localhost:8080/myapp/health` | Application-provided health endpoint; deployment and management health availability vary by server and configuration. |
| Spring Boot | `http://localhost:8080/actuator/health` | Requires Actuator and access to the health endpoint. |
| Apache Tomcat | `http://localhost:8080/myapp/health` | Supply an application's health route. |
| HTTPS reverse proxy | `https://localhost:8443/health` | Certificate must be trusted and match the hostname. |

Start with expected status 200–299, a 5-second network timeout, 1,500 ms slow threshold and 30-day certificate warning. Use appropriate values for your environment.

## Dashboard and one-shot CLI

```bash
python -m middlepulse serve --port 8770 --data-dir middlepulse-data
# In a second terminal, while the dashboard runs:
python -m middlepulse check http://127.0.0.1:8770/demo/healthy --format json
```

The CLI supports `--timeout`, `--expected-min`, `--expected-max`, `--slow-ms`, `--tls-warn-days`, and `--format text|json`. Exit codes: 0 healthy, 1 down or invalid configuration, 2 degraded. One-shot checks don't write history.

For a private CA, use a PEM-format CA certificate approved by your administrator:
```bash
python -m middlepulse serve --ca-file /path/to/approved-ca.pem
```
The same `--ca-file` option is available for `check`. It adds a trust anchor to the system default trust store for this process; hostname and certificate verification remain enabled.

## Interpreting results

| State | Meaning |
| --- | --- |
| Healthy | Expected HTTP status and valid TLS if HTTPS; no configured warning threshold crossed. |
| Degraded | Expected response, but latency or verified leaf certificate expiry crossed the warning threshold. |
| Down | Network/TLS failure, timeout, or unexpected status. |
| Pending | No current-configuration result yet. |
| Paused | Automatic checks disabled; manual checks are still available. |

Sample availability is (healthy + degraded checks) / all retained checks for the current configuration within 24 hours. It is **not continuous uptime**, a time-weighted SLO, or evidence that every internal component is healthy. Paused periods and time when the process is stopped are not sampled. A successful HTTP status alone says nothing about the body, database pools, JVM, or deployment health unless the endpoint itself reports failures through its HTTP status.

## Data and limits

The dashboard listens only on IPv4 loopback (127.0.0.1). The local SQLite database defaults to `middlepulse-data/monitor.sqlite3`. Up to 50 monitors, four concurrent checks, and 5,000 retained checks per monitor across configuration revisions are supported. Changing URL or check acceptance parameters starts a new reporting revision; changing a display name or schedule does not. Older revisions are retained until pruning or monitor removal, but excluded from current reports. Removing a monitor deletes its stored results. CSV exports can contain internal URLs and operational details; handle them as confidential.

Only a direct GET through response headers is performed. Redirects are not followed, response bodies are not read or persisted, and URL credentials, query strings and fragments are rejected. DNS resolution and socket timeouts are not an absolute end-to-end deadline. For an invalid TLS certificate a check fails; expiry is reported only when a TLS connection is verified. Only the presented leaf certificate's expiration is measured.

This is a single-user local tool, not a shared or hardened server. It does not provide authentication, role-based access, encrypted storage, notifications, background OS service installation, JMX/JBoss CLI metrics, authenticated checks or continuous monitoring when the process is stopped. Do not proxy or expose the dashboard to other users or the internet. Use only authorized, non-mutating endpoints and approved networks. Never add secrets to names, URLs, or public issues.

## Development and testing

```bash
python -m unittest discover -s tests -v
```

The tests use local HTTP servers and temporary SQLite databases. OpenSSL is needed for the generated-certificate TLS tests (those tests skip if unavailable). The optional browser smoke test requires Playwright and Chromium:

```bash
python -m pip install playwright
python -m playwright install chromium
python -m tests.browser_check
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## Roadmap

- Read-only JBoss/WildFly management metrics (server state, deployments, datasource pools, JVM and thread pools) with explicitly configured access.
- Spring Boot Actuator health component and metrics adapters.
- Configurable alerts, longer-term reporting and service grouping.
- Additional tests and platform validation.

These are planned, not implemented in v0.1.0.

## License

[MIT](LICENSE). This independent project is not affiliated with middleware vendors.
