# AegisNode

AegisNode is a hardware health monitoring and fault detection system built by **Nanditha P**, **Suma Lamani**, **Aishwarya**, and **Radhika** (Batch 43, Department of CSE, BMS Institute of Technology & Management) under the guidance of **Mrs. B. Vidhya Banu**. We designed it to monitor campus lab desktops and student laptops without needing server BMC or IPMI hardware, combining a lightweight edge collector, a local FastAPI backend, workload-normalized Isolation Forest scoring, and NaN-masked TreeSHAP explanations.

[![CI](https://img.shields.io/github/actions/workflow/status/nandithaptechlogic-star/aegis-node/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/nandithaptechlogic-star/aegis-node/actions)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3b82f6?style=flat-square)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-0ea5e9?style=flat-square)](https://fastapi.tiangolo.com/)
[![Tests](https://img.shields.io/badge/Tests-17%20passed-22c55e?style=flat-square)](#running-tests--benchmarks)
[![License: MIT](https://img.shields.io/badge/License-MIT-22c55e?style=flat-square)](LICENSE)

---

## How It Works

- The edge service (`aegis_agent`) polls 27 OS, CPU temperature, fan speed, RAM/swap, disk latency, and S.M.A.R.T. (`ATA 5 / 197 / 199`) probes every 4 seconds via `psutil`, WMI, and `smartctl`. When a laptop lacks a sensor, it records `None` instead of `0`.
- Samples are written to a local SQLite Write-Ahead Log (`telemetry_buffer.db`, bounded to 500,000 rows) with a unique `rid` per batch and `1s` to `60s` exponential backoff so Wi-Fi disconnects neither drop metrics nor duplicate rows.
- The server converts raw probes into 21 clipped load-normalized ratios and OLS drift slopes (`temp_per_load`, `latency_per_io`, `rpm_to_temp_ratio`, `mem_swap_stress`, and related ratios) so compiling code at 95% CPU stays `Normal` (`0.0%` false alerts across 1,050 recorded `dev_build` rows).
- Raw `IsolationForest` scores map onto empirical healthy quantiles (`CALIBRATION_VERSION = 2`) paired with physical safety floors, then pass through an EMA (`alpha = 0.3`) and a 20-sample persistence filter (`WARN_PW = 0.30`, `CRIT_PW = 0.70`, `CRIT_EMA = 0.85`) to ignore brief spikes.
- `NaN`-masked `TreeExplainer` (TreeSHAP) evaluates only sensors present on that machine so absent `fan_rpm` or `vcore` probes never show up as root causes, returning the top 3 active physical drivers and repair hints.
- Administrators generate Wi-Fi agent ZIP bundles (`LAN IP` + 30-minute, 25-use JWT token) directly from the UI and inspect live health trends, incident alerts, and CSV exports over WebSockets.

> **Scope note:** OS-level telemetry detects gradual wear such as dust-blocked fans, rising disk latency, growing S.M.A.R.T. sector counts, and RAM/swap pressure. It cannot predict sudden electrical failures like a shorted power rail or AC power loss.

---

## Architecture

```mermaid
flowchart LR
    AG["Edge Agent (aegis_agent)<br/>27 probes / 4s + SQLite WAL"] -->|HTTP/HTTPS + idempotent rid| API["FastAPI Server (aegis_server)<br/>--workers 1"]
    API -->|Wi-Fi Bundle ZIP<br/>30m / 25-use JWT| AG
    API --> ML["ML & XAI Scoring<br/>21 Ratios + CDF + Masked TreeSHAP"]
    API --> DB[(SQLite WAL / PostgreSQL)]
    API -->|1-Use Ticket WS| UI["Chart.js Dashboard<br/>Trends, Alerts, CSV"]
    API -.->|SSRF-Checked| WH["Alert Webhook"]
```

---

## Dashboard Screenshots

| Live Fleet Health & TreeSHAP | Wi-Fi Agent ZIP Onboarding |
|---|---|
| ![Dashboard](docs/screenshots/dashboard.jpg) | ![Wi-Fi Agent Deployment](docs/screenshots/wifi_onboarding.jpg) |
| **Incident Alerts & Audit Log** | **Historical Telemetry & Drift Stream** |
| ![Alerts Log](docs/screenshots/alerts_log.jpg) | ![History Stream](docs/screenshots/history_stream.jpg) |

---

## Security & Reliability Choices

- Passwords hash with `argon2-cffi`; login locks out after 10 failures in 300 seconds; reused refresh tokens revoke the token family (`AUTH_REFRESH_REUSE`); WebSockets authenticate with 60-second single-use tickets instead of putting JWTs in query URLs.
- Non-admin accounts can only view and edit machines they own (`OWNERSHIP_DENIED`). Generated agent ZIP files leave out server keys and delete temporary `enroll_key` entries once registration succeeds.
- Outbound alert webhooks resolve DNS first and block loopback, link-local, and RFC-1918 private addresses (`WEBHOOK_SSRF_BLOCKED`) unless `AEGIS_ALLOW_PRIVATE_WEBHOOKS=true` is explicitly enabled.
- Periodic retraining checks fleet EMA, persistence, drift, and slope limits plus synthetic healthy and degrading validation runs before swapping the active `.joblib` model. Old records prune after 30 days by default, and `scripts/backup_db.py` handles online SQLite backups.

---

## Tech Stack

| Layer | Tools Used |
|---|---|
| **Backend & API** | Python `3.10+`, FastAPI, Uvicorn (`--workers 1`), Pydantic, SQLAlchemy |
| **ML & Explanations** | `scikit-learn` (`IsolationForest`), `shap` (`TreeExplainer`), `numpy`, `joblib` |
| **Edge Collector** | `psutil`, WMI, `smartctl`, SQLite WAL buffer, Windows SCM & Linux `systemd` |
| **Security & Auth** | `argon2-cffi`, `PyJWT`, DNS/IP webhook check, NGINX TLS config |
| **Frontend** | Vanilla JS, Chart.js, WebSockets, CSV export |
| **Testing & Deploy** | `pytest`, Docker, Docker Compose, GitHub Actions CI |

---

## Team & Guide (Batch 43)

| Member | USN | Work Done |
|---|---|---|
| **Nanditha P** | `1TD24CS172` | System architecture, workload-normalized ratios & quantile calibration (`ml.py`, `pipeline.py`), DFD Level 2 design |
| **Suma Lamani** | `1TD24CS296` | Edge probe collector (`collector.py`), SQLite WAL ring buffer (`buffer.py`), Windows SCM & Linux `systemd` setup |
| **Aishwarya** | `1BY25CS403` | Argon2id / JWT / RBAC checks, webhook SSRF validation, Wi-Fi agent ZIP builder (`security.py`, `bundle.py`) |
| **Radhika** | `1BY24CS223` | Chart.js WebSocket UI (`static/index.html`), 17-test `pytest` suite, offline benchmark evaluation |

- **Project Guide:** Mrs. B. Vidhya Banu, Assistant Professor, Department of CSE, BMSIT&M

---

## Quick Start

```powershell
# 1. Create a virtual environment and install packages
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 2. Copy the sample environment file (change secrets before any production use)
Copy-Item .env.example .env

# 3. Start the server (keep --workers 1 so drift windows and WebSocket state stay in one process)
uvicorn aegis_server.app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Open `http://127.0.0.1:8000`, log in, go to **Components -> Download Agent ZIP**, extract the ZIP on a Windows or Linux laptop on the same network, and run `installers\install_windows.bat` (as Administrator) or `sudo bash installers/install_linux.sh`.

### Running Tests & Benchmarks

```powershell
# Run all 17 tests across API security, ML, error handling, and service setup
pytest -v

# Train and evaluate on the recorded workstation dataset + simulated fault runs
python tools/train_eval.py --jsonl runs/workstation.jsonl
```

---

## Project Layout

```text
aegis-node/
├── .github/workflows/ci.yml    # GitHub Actions CI running pytest + train_eval.py
├── aegis_agent/                # Edge telemetry service, SQLite WAL buffer, OS installers
├── aegis_server/               # FastAPI app, ML/TreeSHAP pipeline, Chart.js UI & saved model
├── deploy/                     # Dockerfile, docker-compose.yml, nginx.conf & service scripts
├── docs/                       # Design notes, project explanation, demo guide & UI screenshots
├── runs/                       # Recorded real workstation dataset (workstation.jsonl, 1,050 rows)
├── scripts/                    # Online SQLite backup and rotation script (backup_db.py)
├── tests/                      # 17 unit, security, ML, and deployment tests
├── tools/                      # Offline model training and benchmark script (train_eval.py)
├── .env.example                # Environment variables template
├── LICENSE                     # MIT License
└── requirements.txt            # Combined Python dependencies
```

---

## Documentation

- [Project Explanation](docs/PROJECT_EXPLANATION.md)
- [Design Choices](docs/ARCHITECTURE_DECISIONS.md)
- [Demo & Simulation Guide](docs/DEMO_GUIDE.md)
- [Security Notes](docs/SECURITY_NOTES.md)
- [Database Schema](aegis_server/schema.sql)
