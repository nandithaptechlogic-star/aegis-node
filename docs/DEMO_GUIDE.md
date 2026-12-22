# Demo & Simulation Guide

## 1. Starting the Server Locally

```powershell
# Create a virtual environment and install dependencies
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Copy the environment template
Copy-Item .env.example .env

# Run the FastAPI server (must stay on --workers 1)
uvicorn aegis_server.app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Open `http://127.0.0.1:8000` in your browser and sign in with the `AEGIS_ADMIN_USER` / `AEGIS_ADMIN_PASSWORD` configured in `.env`.

---

## 2. Walkthrough of the Dashboard

1. **Dashboard:** Shows fleet counts (Total, Healthy, Warning, Critical), the Chart.js EMA trend line (`65%` anomaly line, `85%` critical line), active critical alerts, `Masked TreeSHAP` causes, and suggested checks.
2. **Components:** Displays server LAN IP, OS service status, and the **Download Agent ZIP** button (`GET /api/v1/agent/bundle.zip`). On any Windows or Linux laptop on the same Wi-Fi network, extract the ZIP and run `installers\install_windows.bat` (Administrator) or `sudo bash installers/install_linux.sh`.
3. **Alerts:** Lists Warning and Critical incidents with primary cause, risk score, persistence (`PW %`), start/resolve timestamps, and CSV export.
4. **History:** Filters fleet telemetry samples and plots score/persistence trends alongside normalized `TEMP/LOAD` and `LAT/IO` values.

---

## 3. Simulating Hardware Faults

To test alert behaviour safely without stressing real hardware, set `AEGIS_DEV_SEED=true` (development mode only) and run any scenario in `aegis_server/tools/simulate.py`:

```powershell
cd aegis_server
python tools/simulate.py http://127.0.0.1:8000 --scenario busy_healthy
python tools/simulate.py http://127.0.0.1:8000 --scenario thermal_decay
python tools/simulate.py http://127.0.0.1:8000 --scenario disk_degradation
python tools/simulate.py http://127.0.0.1:8000 --scenario shutdown_laptop
```

---

## 4. Tests and Offline Evaluation

```powershell
# Run all 17 pytest cases
pytest -v

# Train and evaluate against the recorded workstation dataset
python tools/train_eval.py --jsonl runs/workstation.jsonl
```
