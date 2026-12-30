# Security

The current version is intended only for personal, local monitoring on loopback.
Do not expose the dashboard to remote clients or use it as a multi-user monitoring server.
Only configure read-only health endpoints that you have permission to access.
Local users/processes with access to the dashboard or SQLite files may see sensitive infrastructure metadata.
Use OS permissions to protect your data directory.

If you discover a vulnerability, use the repository's private vulnerability reporting feature if enabled.
Otherwise contact a maintainer privately through their available GitHub contact channel.
Do not publicly post exploitable details, real endpoints, credentials, or logs.
Include a reproducible example with local synthetic data, impact, and affected version.

No supported enterprise security guarantees are implied.
