# How AegisNode Works

## 1. System Structure

We split AegisNode into four parts so data collection, buffering, scoring, and UI updates stay decoupled:

1. **Edge Agent (`aegis_agent/`):** Reads 27 OS and S.M.A.R.T. counters every 4 seconds (`collector.py`), writes unsent records into a local SQLite WAL queue (`buffer.py`, up to 500,000 rows), and sends batches with exponential backoff (`1s` to `60s`) in `uplink.py`.
2. **FastAPI Server (`aegis_server/app/`):** Handles login, token checks, and webhook safety (`security.py`), skips duplicate batch `rid` values, builds client Wi-Fi ZIP bundles (`bundle.py`), stores readings in SQLite/PostgreSQL (`models.py`, `db.py`), and cleans old telemetry (`retention.py`).
3. **ML & Explanation Engine (`ml.py`, `pipeline.py`):** Derives 21 bounded health-to-load ratios and rolling drift slopes (`BOUNDS`, `FEATURES`), calibrates `IsolationForest` scores against healthy quantiles, runs EMA + persistence checks, and explains active causes using `NaN`-masked `TreeExplainer`.
4. **Web UI (`aegis_server/static/index.html`):** Displays node status, Chart.js risk trends, incident tables, top contributing probes (`ADVICE`), and CSV exports over WebSockets.

---

## 2. Why We Use Load-Normalized Ratios Instead of Fixed Limits

Checking raw CPU usage (`cpu_percent > 85%`) or raw temperature fails in a student lab because compiling a large project or running ML code naturally heats the CPU without anything being broken.

In `aegis_server/app/ml.py` (`BOUNDS`), our features measure stress relative to active work:
- `temp_per_load`, `interrupts_per_load`, and `ctx_per_load` scale temperature and kernel interrupt activity against active CPU load.
- `latency_per_io` compares storage latency to disk MB/s throughput so normal file copies look fine while controller retries stand out.
- `rpm_to_temp_ratio` checks whether fan speed responds properly as CPU temperature climbs.
- `mem_swap_stress`, `mem_rise_delta`, and `pgmajfault_ps` watch RAM saturation and swap thrashing.
- `temp_load_drift`, `latency_io_slope`, and `mem_stress_slope` measure rolling OLS slopes (`_linear_slope` in `pipeline.py`, requiring `MIN_DRIFT_SAMPLES = 12` points across `SHORT_WINDOW_N = 15` / `LONG_WINDOW_N = 450`).

---

## 3. Calibration, Spike Filtering & Missing Sensors

- **Quantile Mapping (`CALIBRATION_VERSION = 2`):** Raw `IsolationForest` scores map onto healthy baseline quantiles alongside hard safety floors so `0.0` to `1.0` risk values mean the same thing across different hardware.
- **Persistence Filtering (`pipeline.py`):** To avoid false alerts from 1-second glitches, scores pass through an EMA (`ALPHA = 0.3`) and a 20-sample persistence window (`WINDOW_K = 20`, threshold `TAU = 0.65`, minimum `MIN_WINDOW = 5` readings). Nodes move to **Warning** at `pw >= 0.30` (`WARN_PW`) and **Critical** at `pw >= 0.70` (`CRIT_PW`) or `ema >= 0.85` (`CRIT_EMA`).
- **Absent Laptop Probes:** Many student laptops have no exposed `fan_rpm` or `vcore` sensor. `collector.py` sends `None` rather than `0`, and `ml.py` passes `present_mask` into `TreeExplainer` so missing hardware probes are never blamed in repair suggestions.

---

## 4. Wi-Fi Enrollment Flow

In the **Components** tab, clicking **Download Agent ZIP** (`GET /api/v1/agent/bundle.zip`) packages a pre-configured zip with the server's LAN IP (or `AEGIS_PUBLIC_URL`) and a 30-minute, 25-use JWT enrollment token (`BUNDLE_TOKEN_TTL_MIN = 30`, `BUNDLE_TOKEN_MAX_USES = 25`), without copying server secrets. Once the client laptop registers, `uplink.py` writes the assigned `node_id` and `api_key` into `agent.json` and removes `enroll_key`.
