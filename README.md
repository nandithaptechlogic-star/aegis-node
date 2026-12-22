# AegisNode: Explainable Telemetry-Based Fault Detection & Health Monitoring

**BMS Institute of Technology and Management (BMSIT&M), Bengaluru — Dept. of CSE (Mini Project BCS506, Batch 43)**

AegisNode monitors campus lab desktops and student laptops without requiring enterprise BMC/IPMI hardware. Each monitored machine runs a lightweight background service (`aegis_agent`) that polls OS and S.M.A.R.T. metrics every 4 seconds, spools readings into a local SQLite Write-Ahead Log (WAL), and sends deduplicated HTTP batches to a central FastAPI server (`aegis_server`).

Instead of firing false alarms whenever a student compiles code at 95% CPU, AegisNode normalizes thermal and disk-latency counters against active workload intensity, maps `IsolationForest` anomaly outputs onto empirical healthy quantiles, suppresses one-off spikes with EMA + 20-sample persistence triage, and uses `NaN`-masked `TreeExplainer` (TreeSHAP) so absent laptop sensors are never blamed in repair recommendations.

> **Practical Scope:** OS-level telemetry catches progressive hardware decay (blocked cooling fans, climbing NVMe latency, growing S.M.A.R.T. sector errors, or RAM/swap thrashing). It cannot predict instantaneous electrical failures such as a shorted power rail or sudden AC power loss.

---

## Team & Guide (Batch 43)

| Member | USN | Key Modules Owned |
|---|---|---|
| **Nanditha P** | `1TD24CS172` | Overall system architecture, workload-normalized ratio & CDF ML pipeline (`ml.py`, `pipeline.py`), DFD Level 2 design |
| **Suma Lamani** | `1TD24CS296` | Edge probe collector (`collector.py`), SQLite WAL ring buffer (`buffer.py`), Windows SCM / Linux systemd auto-start setup |
| **Aishwarya** | `1BY25CS403` | Argon2id / JWT / RBAC security, SSRF webhook validation, LAN Wi-Fi ZIP bundler (`security.py`, `bundle.py`) |
| **Radhika** | `1BY24CS223` | Chart.js WebSocket operations UI (`static/index.html`), 17-test `pytest` suite verification, offline simulation benchmarks |

* **Project Guide:** Mrs. B. Vidhya Banu, Assistant Professor, Department of Computer Science & Engineering, BMSIT&M

---

## Architecture Overview

```text
+-------------------------------------------------------------------+
| CENTRAL SERVER (aegis_server - Uvicorn --workers 1)               |
|  - Ingestion & Auth (main.py, security.py): Argon2id, JWT, RBAC   |
|  - LAN ZIP Provisioning (bundle.py): GET /api/v1/agent/bundle.zip |
|  - ML & XAI (ml.py, pipeline.py): 21 ratios, drift, TreeSHAP      |
|  - Persistence (models.py, db.py): SQLite WAL / PostgreSQL pool   |
|  - Dashboard (static/index.html): WebSocket hub + CSV export      |
+-------------------------------------------------------------------+
             ^                                      |
   Telemetry | HTTP/HTTPS (idempotent rid)          | Wi-Fi Agent ZIP
   Batches   | + 1s..60s exponential backoff        v (LAN IP + 30m JWT)
+-------------------------------------------------------------------+
| CLIENT WORKSTATION (aegis_agent - Windows SCM / Linux systemd)    |
|  - Collector (collector.py): 27 psutil, WMI, smartctl metrics     |
|  - Ring Buffer (buffer.py): SQLite WAL up to 500k rows locally    |
|  - Uplink (uplink.py): Auto-register + clear enroll_key after run |
+-------------------------------------------------------------------+
```

**Important Deployment Note:** Always run the server with `--workers 1` (configured in `deploy/Dockerfile`, `deploy/aegis-server.service`, and `aegis_server/app/service_win.py`). Rolling OLS drift caches (`_NODE_STATES`), login rate-limiters, single-use WebSocket tickets, and connected WebSocket clients (`Hub`) stay in process memory.

---

## Repository Structure

```text
aegis-node/
├── aegis_agent/          # Edge probe collector, SQLite WAL buffer, Wi-Fi installers
│   ├── agent/            # collector.py, buffer.py, uplink.py, main.py, service_win.py
│   ├── installers/       # Windows SCM & Linux systemd install/uninstall scripts
│   ├── launchers/        # Foreground start/stop helpers
│   └── agent.example.json
├── aegis_server/         # Central FastAPI app, SQLAlchemy models, ML & WebSocket UI
│   ├── app/              # main.py, ml.py, pipeline.py, security.py, bundle.py, models.py
│   ├── model/            # Pre-fit calibrated IsolationForest artifact (.joblib)
│   ├── static/           # Chart.js operations dashboard (index.html)
│   └── tools/            # simulate.py scenario trajectory generator
├── deploy/               # Dockerfile, docker-compose.yml, nginx.conf, service scripts
├── runs/                 # Recorded real workstation dataset (workstation.jsonl, 1,050 rows)
├── scripts/              # SQLite online backup and rotation utility
├── tests/                # 17 unit, security, ML, and integration tests
├── tools/                # train_eval.py offline model trainer & benchmark runner
├── .env.example          # Environment configuration template
└── requirements.txt      # Combined Python dependencies
```

---

## Quick Start (Local Development)

### 1. Install Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Configure Environment & Run Server
Copy `.env.example` to `.env` (or export variables directly) and set strong secrets when using `AEGIS_ENV=production`:
```powershell
uvicorn aegis_server.app.main:app --host 0.0.0.0 --port 8000 --workers 1
```
Open `http://127.0.0.1:8000` in a browser and log in with your configured admin credentials.

### 3. Onboard Client Laptops Over Wi-Fi
1. Open the **Components** tab in the dashboard and click **Download Agent ZIP** (`GET /api/v1/agent/bundle.zip`).
2. Extract the ZIP on the target Windows or Linux machine (it already contains the detected LAN IP and a short-lived, 25-use JWT enrollment token, with no server secrets).
3. Run `installers\install_windows.bat` (as Administrator) on Windows or `sudo bash installers/install_linux.sh` on Linux.
4. Once registered, the agent automatically saves its `node_id` and `api_key` into `agent.json` and deletes the temporary `enroll_key`.

---

## Verification & Offline Benchmark

### Automated Test Suite
```powershell
pytest -v
```
Runs all **17 tests** across 5 test files covering:
- Ownership RBAC, SSRF webhook blocking, 1-use WebSocket tickets, retention pruning
- Sanitized Wi-Fi ZIP generation, 25-use enrollment token caps, multi-agent streaming, service lifecycle
- Structured `401/409/422` error responses and offline `SERVER_UNREACHABLE` backoff
- Missing-sensor `TreeSHAP` exclusion (`fan_rpm=None, vcore=None`), busy 92% CPU vs. quiet faulty laptop separation, `rid` deduplication, poisoned-retrain rejection gates, and SQLite WAL backups

### Offline ML Evaluation
```powershell
python tools/train_eval.py --jsonl runs/workstation.jsonl
```
Trains on the **1,050** real `dev_build` workstation rows blended with **4,000** synthetic healthy priors (`validated: True`), achieving **0.0 false-positive rate** on `dev_build` and `busy_healthy` workloads while catching simulated disk decay (5 samples), shutdown-prone laptops (8 samples), and thermal fan decay (20 samples).

---

## References & Documentation
- Detailed API usage and database schema: `aegis_server/schema.sql`, `aegis_server/README.md`, `aegis_agent/README.md`
- Deployment configs: `deploy/nginx.conf` (recommended TLS termination on shared networks), `deploy/docker-compose.yml`
