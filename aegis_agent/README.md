# AegisNode Edge Agent

Cross-platform hardware telemetry collector with local SQLite WAL buffering, idempotent request IDs (`rid`), and automatic startup on Windows SCM and Linux systemd.

## Manual Run
```bash
pip install -r requirements.txt
AEGIS_SERVER_URL=http://127.0.0.1:8000 AEGIS_ENROLL_KEY=your-enroll-key python -m agent.main
```
Once registered, the agent saves `node_id` and `api_key` to `agent.json` and removes `enroll_key`.

## Passive Dataset Recording
```bash
python -m agent.main --offline-record-only --record runs/build.jsonl --tag dev_build
```
Supported tags: `idle`, `dev_build`, `stress_test`, `degrading`.
