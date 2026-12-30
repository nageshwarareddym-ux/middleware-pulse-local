# Contributing

Contributions, especially from middleware administrators, are welcome.

1. Fork the repository and create a branch.
2. Run `python -m unittest discover -s tests -v` before and after changes.
3. Add local, deterministic tests for new behavior. Use synthetic data and temporary SQLite databases.
4. Describe the change, rationale, limitations, and test results in a pull request.

Keep runtime dependencies minimal and all checks opt-in, read-only, and bounded.
Do not disable TLS verification or follow redirects implicitly. Never commit actual company endpoints,
credentials, exported history, CA private keys, or production logs.
