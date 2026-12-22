# Security Notes

This page summarizes how authentication, enrollment, webhooks, and model retraining are handled across `aegis_server/app/config.py`, `security.py`, `bundle.py`, `pipeline.py`, `retention.py`, `scripts/backup_db.py`, and `deploy/nginx.conf`.

| Area | How It Works | Covered By Tests |
|---|---|---|
| **Login & Password Hashing** | Passwords use `argon2-cffi` (`PasswordHasher`) plus constant-time dummy verification (`DUMMY_HASH`). Login locks out for `300s` after `10` failed attempts (`AUTH_RATE_LIMITED`, HTTP `429`). | `tests/test_api_and_security.py`, `tests/test_error_taxonomy.py` |
| **Refresh Token Reuse** | Refresh tokens track family lineage; reusing an older token revokes the entire session family (`AUTH_REFRESH_REUSE`). | `tests/test_api_and_security.py`, `tests/test_production_hardening.py` |
| **WebSocket Auth** | WebSockets exchange a `60s` single-use ticket (`WS_TICKET_EXPIRED`) rather than passing JWTs in the URL query string. | `tests/test_api_and_security.py` |
| **Node Ownership** | Non-admin users can only inspect and manage their own machines (`OWNERSHIP_DENIED`, HTTP `403`). | `tests/test_api_and_security.py` |
| **Webhook SSRF Checks** | `validate_webhook_url()` resolves DNS targets and blocks loopback, link-local, multicast, and private RFC-1918 IPs (`WEBHOOK_SSRF_BLOCKED`) unless `AEGIS_ALLOW_PRIVATE_WEBHOOKS=true`. | `tests/test_api_and_security.py` |
| **Wi-Fi Agent Bundles** | Generated ZIPs strip `.secret_key`, `.db`, and admin passwords, embed a `30m` / `25`-use JWT, and agents remove `enroll_key` after registration. | `tests/test_deployment_and_services.py` |
| **Production Config Guards** | `AEGIS_ENV=production` rejects placeholder/weak secrets (`_WEAK_MARKERS`) and forces `AEGIS_DEV_SEED` off. | `tests/test_production_hardening.py` |
| **Retrain Safety Gate** | Candidate models are rejected if fleet EMA (`>0.50`), PW (`>0.10`), drift (`>0.35`), slope (`>0.50`), or benchmark validation checks fail. | `tests/test_pipeline_and_ml.py` |

## Deployment Reminders

- Keep Uvicorn on `--workers 1` (`deploy/Dockerfile`, `deploy/aegis-server.service`, `aegis_server/app/service_win.py`) so drift windows and WebSocket state stay in sync.
- Put `deploy/nginx.conf` in front of the server for TLS when running across shared campus Wi-Fi.
- Use `scripts/backup_db.py` for scheduled SQLite backups without locking active WAL writes.
- Keep `.env`, `.secret_key`, `agent.json`, `*.db`, and `logs/` out of Git (configured in `.gitignore`).
