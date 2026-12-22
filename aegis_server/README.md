# AegisNode Central Server

FastAPI + SQLAlchemy + Quantile-Calibrated Isolation Forest + Masked TreeSHAP + Chart.js WebSocket Console.

## Run
Always run with `--workers 1` so in-memory rolling drift windows, login throttles, WebSocket tickets, and the live broadcast hub share state:

```bash
pip install -r requirements.txt
export AEGIS_ADMIN_PASSWORD="StrongPassword123!"
export AEGIS_ENROLL_KEY="SharedEnrollSecret"
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

## Scenario Simulation (Dev Mode)
Start the server with `AEGIS_DEV_SEED=true`, then run:
```bash
python tools/simulate.py http://127.0.0.1:8000 --scenario busy_healthy
python tools/simulate.py http://127.0.0.1:8000 --scenario thermal_decay
python tools/simulate.py http://127.0.0.1:8000 --scenario disk_degradation
python tools/simulate.py http://127.0.0.1:8000 --scenario shutdown_laptop
```
