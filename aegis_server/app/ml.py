import logging
import os
import threading
import joblib
import numpy as np
from sklearn.ensemble import IsolationForest
from . import config as C

log = logging.getLogger("aegis.ml")

# Health-to-load ratios, instability indicators, and temporal drift features.
# Raw CPU/IO volume is NOT scored directly as an anomaly so busy healthy machines stay Normal.
BOUNDS = {
    "temp_per_load": (0.0, 6.0),
    "latency_per_io": (0.0, 50.0),
    "rpm_to_temp_ratio": (0.0, 120.0),
    "interrupts_per_load": (0.0, 6000.0),
    "ctx_per_load": (0.0, 10000.0),
    "mem_swap_stress": (0.0, 1.5),
    "mem_rise_delta": (0.0, 40.0),
    "pgmajfault_ps": (0.0, 500.0),
    "cpu_freq_ratio": (0.0, 1.15),
    "dpc_pct": (0.0, 30.0),
    "vcore": (0.5, 1.8),
    "disk_queue": (0.0, 32.0),
    "smart_reallocated": (0.0, 100.0),
    "smart_pending": (0.0, 50.0),
    "smart_reallocated_delta": (0.0, 20.0),
    "smart_pending_delta": (0.0, 20.0),
    "sys_errors": (0.0, 20.0),
    "instability_score": (0.0, 1.0),
    "temp_load_drift": (-2.0, 3.0),
    "latency_io_slope": (-5.0, 10.0),
    "mem_stress_slope": (-0.2, 0.5),
}
FEATURES = list(BOUNDS)
LO = np.array([BOUNDS[f][0] for f in FEATURES], float)
HI = np.array([BOUNDS[f][1] for f in FEATURES], float)

ADVICE = {
    "temp_per_load": {
        "high": "Temperature per unit CPU load is elevated: cooling is underperforming; clean vents/heatsink or replace thermal paste.",
        "low": "Thermal delta per load unusually low: verify temperature sensor calibration."
    },
    "latency_per_io": {
        "high": "Disk latency per MB/s throughput is high: indicates controller retries, queue contention, or failing storage sectors.",
    },
    "rpm_to_temp_ratio": {
        "low": "Fan RPM is too low relative to CPU temperature: check for stalled fan, dust blockage, or broken PWM curve.",
        "high": "Fan running aggressively for current temperature: inspect airflow restrictions."
    },
    "interrupts_per_load": {
        "high": "High hardware interrupts per unit of CPU work: suspect a faulty peripheral or misbehaving device driver."
    },
    "ctx_per_load": {
        "high": "Excessive context switches per unit CPU work: check for thread thrashing, lock contention, or runaway daemons."
    },
    "mem_swap_stress": {
        "high": "Combined RAM saturation and swap pressure is high: identify memory-leaking processes or expand physical RAM."
    },
    "mem_rise_delta": {
        "high": "Rapid memory allocation spike detected: inspect processes for sudden memory leaks."
    },
    "pgmajfault_ps": {
        "high": "High major page faults per second: system is thrashing disk-backed pages due to RAM exhaustion."
    },
    "cpu_freq_ratio": {
        "low": "Clock frequency depressed below base speed: CPU is thermally or power throttling; inspect cooling and power plan."
    },
    "dpc_pct": {
        "high": "High DPC/softirq latency: a kernel driver is monopolizing CPU time; update or isolate the offending driver."
    },
    "vcore": {
        "low": "Core voltage drooping below nominal: inspect PSU and motherboard VRM health.",
        "high": "Core voltage elevated above nominal: verify BIOS/UEFI voltage settings."
    },
    "disk_queue": {
        "high": "Disk I/O queue saturated: investigate I/O stalls or a degrading storage controller."
    },
    "smart_reallocated": {
        "high": "Non-zero SMART reallocated sectors: physical drive wear detected; back up data and schedule drive replacement."
    },
    "smart_pending": {
        "high": "SMART pending sectors detected: imminent drive failure risk; back up immediately and replace drive."
    },
    "smart_reallocated_delta": {
        "high": "Active growth in SMART reallocated sectors: drive surface is actively degrading; replace immediately."
    },
    "smart_pending_delta": {
        "high": "New SMART pending sectors appearing: active storage corruption risk; back up and replace drive."
    },
    "sys_errors": {
        "high": "Kernel/hardware error events logged: inspect WHEA/MCE/dmesg logs for failing hardware."
    },
    "instability_score": {
        "high": "Unexpected reboot, very short uptime, or critical unplugged battery state detected: inspect power delivery, battery health, and crash dumps."
    },
    "temp_load_drift": {
        "high": "Upward drift in temperature-per-load vs. baseline: progressive cooling degradation detected."
    },
    "latency_io_slope": {
        "high": "Upward trend slope in storage latency per I/O: progressive storage degradation detected."
    },
    "mem_stress_slope": {
        "high": "Upward trend slope in memory/swap pressure: progressive memory exhaustion or leak detected."
    },
}
GENERIC = "{f} deviates from healthy baseline: inspect the related subsystem."


def _float_or_nan(val) -> float:
    if val is None:
        return np.nan
    try:
        v = float(val)
        return v if np.isfinite(v) else np.nan
    except (TypeError, ValueError):
        return np.nan


def derive_feature_dict(
    metrics: dict,
    ambient_temp_c: float | None = None,
    temporal: dict | None = None,
) -> tuple[dict[str, float], np.ndarray]:
    """
    Compute load-normalized health ratios and instability metrics BEFORE imputation.
    Missing underlying sensors remain NaN so missingness never distorts ratios or SHAP blame.
    """
    t = temporal or {}
    base_temp = ambient_temp_c if ambient_temp_c is not None else C.AMBIENT_TEMP_C

    cpu = _float_or_nan(metrics.get("cpu_percent"))
    temp = _float_or_nan(metrics.get("cpu_temp"))
    fan = _float_or_nan(metrics.get("fan_rpm"))
    ints = _float_or_nan(metrics.get("interrupts_per_s"))
    ctx = _float_or_nan(metrics.get("cpu_ctx_switches"))

    lat = _float_or_nan(metrics.get("disk_latency_ms"))
    dr = _float_or_nan(metrics.get("disk_read_mbps"))
    dw = _float_or_nan(metrics.get("disk_write_mbps"))
    dqueue = _float_or_nan(metrics.get("disk_queue"))

    mem_pct = _float_or_nan(metrics.get("mem_percent"))
    swap_pct = _float_or_nan(metrics.get("swap_percent"))
    swap_io = _float_or_nan(metrics.get("swap_io_pps"))
    mem_rise = _float_or_nan(metrics.get("mem_rise_delta"))
    pgmaj = _float_or_nan(metrics.get("pgmajfault_ps"))

    freq_ratio = _float_or_nan(metrics.get("cpu_freq_ratio"))
    if not np.isnan(freq_ratio):
        # Turbo Boost (>1.0) is normal heavy performance, not a fault
        freq_ratio = min(freq_ratio, 1.05)

    dpc = _float_or_nan(metrics.get("dpc_pct"))
    vcore = _float_or_nan(metrics.get("vcore"))

    s_real = _float_or_nan(metrics.get("smart_reallocated"))
    s_pend = _float_or_nan(metrics.get("smart_pending"))
    s_real_d = _float_or_nan(metrics.get("smart_reallocated_delta"))
    s_pend_d = _float_or_nan(metrics.get("smart_pending_delta"))
    if np.isnan(s_real_d) and "smart_reallocated_delta" in t:
        s_real_d = _float_or_nan(t["smart_reallocated_delta"])
    if np.isnan(s_pend_d) and "smart_pending_delta" in t:
        s_pend_d = _float_or_nan(t["smart_pending_delta"])

    sys_err = _float_or_nan(metrics.get("sys_errors"))

    # Ratios computed strictly when required inputs exist
    temp_per_load = np.nan
    if not np.isnan(temp) and not np.isnan(cpu):
        temp_per_load = max(0.0, (temp - base_temp)) / max(cpu, 5.0)

    latency_per_io = np.nan
    if not np.isnan(lat) and (not np.isnan(dr) or not np.isnan(dw)):
        io_mbps = (0.0 if np.isnan(dr) else max(0.0, dr)) + (0.0 if np.isnan(dw) else max(0.0, dw))
        latency_per_io = max(0.0, lat) / max(io_mbps, 1.0)

    rpm_to_temp_ratio = np.nan
    if not np.isnan(fan) and not np.isnan(temp):
        rpm_to_temp_ratio = max(0.0, fan) / max(temp, 25.0)

    interrupts_per_load = np.nan
    if not np.isnan(ints) and not np.isnan(cpu):
        interrupts_per_load = max(0.0, ints) / max(cpu, 5.0)

    ctx_per_load = np.nan
    if not np.isnan(ctx) and not np.isnan(cpu):
        ctx_per_load = max(0.0, ctx) / max(cpu, 5.0)

    mem_swap_stress = np.nan
    if not np.isnan(mem_pct):
        sp = 0.0 if np.isnan(swap_pct) else swap_pct
        sio = 0.0 if np.isnan(swap_io) else swap_io
        mem_swap_stress = 0.50 * (mem_pct / 100.0) + 0.35 * (sp / 100.0) + 0.15 * min(1.0, sio / 200.0)

    # Instability indicator from unexpected reboots, short uptime, or critical low battery
    reboot_f = _float_or_nan(metrics.get("reboot_flag"))
    recent_f = _float_or_nan(metrics.get("recent_boot_flag"))
    low_batt_f = _float_or_nan(metrics.get("low_batt_unplugged"))
    if np.isnan(recent_f):
        uptime = _float_or_nan(metrics.get("uptime_sec"))
        if not np.isnan(uptime):
            recent_f = 1.0 if uptime < 300.0 else 0.0
    if np.isnan(low_batt_f):
        batt = _float_or_nan(metrics.get("battery_percent"))
        on_ac = metrics.get("on_ac")
        if not np.isnan(batt) and on_ac is not None:
            low_batt_f = 1.0 if (not bool(on_ac) and batt <= 10.0) else 0.0

    # Only flag unplugged low battery when critical (<=5%) or paired with a fresh reboot (power-loss recovery)
    batt_pct = _float_or_nan(metrics.get("battery_percent"))
    on_ac_val = metrics.get("on_ac")
    imminent_batt = (not np.isnan(batt_pct) and on_ac_val is False and batt_pct <= 5.0)

    instab_parts = [0.0]
    if not np.isnan(reboot_f) and reboot_f >= 0.5:
        instab_parts.append(min(1.0, reboot_f))
    if not np.isnan(recent_f) and recent_f >= 0.5 and (not np.isnan(low_batt_f) and low_batt_f >= 0.5):
        # Fresh boot right after low-battery depletion indicates likely power-loss shutdown
        instab_parts.append(0.90)
    elif imminent_batt:
        instab_parts.append(0.85)
    instability_score = max(instab_parts) if (not np.isnan(reboot_f) or not np.isnan(recent_f) or not np.isnan(low_batt_f)) else np.nan

    feat_dict = {
        "temp_per_load": temp_per_load,
        "latency_per_io": latency_per_io,
        "rpm_to_temp_ratio": rpm_to_temp_ratio,
        "interrupts_per_load": interrupts_per_load,
        "ctx_per_load": ctx_per_load,
        "mem_swap_stress": mem_swap_stress,
        "mem_rise_delta": mem_rise,
        "pgmajfault_ps": pgmaj,
        "cpu_freq_ratio": freq_ratio,
        "dpc_pct": dpc,
        "vcore": vcore,
        "disk_queue": dqueue,
        "smart_reallocated": s_real,
        "smart_pending": s_pend,
        "smart_reallocated_delta": s_real_d,
        "smart_pending_delta": s_pend_d,
        "sys_errors": sys_err,
        "instability_score": instability_score,
        "temp_load_drift": _float_or_nan(t.get("temp_load_drift", 0.0)),
        "latency_io_slope": _float_or_nan(t.get("latency_io_slope", 0.0)),
        "mem_stress_slope": _float_or_nan(t.get("mem_stress_slope", 0.0)),
    }
    raw_nan = np.array([feat_dict[f] for f in FEATURES], dtype=float)
    present_mask = ~np.isnan(raw_nan)
    return feat_dict, present_mask


def synthetic_baseline(n: int = 8000, seed: int = 7) -> np.ndarray:
    """
    Generate realistic healthy baseline across idle (5%) through heavy sustained builds (95%).
    Health-to-load ratios stay steady even when CPU and disk throughput are high.
    """
    r = np.random.default_rng(seed)
    cpu = r.uniform(5.0, 96.0, n)
    # Healthy thermal response scales with CPU load
    temp_per_load = r.normal(0.55, 0.14, n).clip(0.15, 1.35)
    temp_c = (C.AMBIENT_TEMP_C + temp_per_load * np.maximum(cpu, 10.0) + r.normal(0, 1.5, n)).clip(28.0, 86.0)
    rpm_to_temp = r.normal(42.0, 5.5, n).clip(24.0, 70.0)

    io_mbps = r.exponential(35.0, n).clip(0.5, 1200.0)
    lat_ms = (0.35 + 0.015 * io_mbps + r.gamma(1.5, 0.8, n)).clip(0.2, 18.0)
    latency_per_io = lat_ms / np.maximum(io_mbps, 1.0)

    mem_pct = r.normal(55.0, 15.0, n).clip(15.0, 82.0)
    swap_pct = r.exponential(1.5, n).clip(0.0, 12.0)
    swap_io = r.exponential(2.0, n).clip(0.0, 20.0)
    mem_swap_stress = 0.50 * (mem_pct / 100.0) + 0.35 * (swap_pct / 100.0) + 0.15 * np.minimum(1.0, swap_io / 200.0)

    freq_ratio = np.where(cpu < 40.0, r.uniform(0.45, 1.05, n), r.normal(0.97, 0.04, n).clip(0.80, 1.05))

    d = {
        "temp_per_load": (temp_c - C.AMBIENT_TEMP_C) / np.maximum(cpu, 5.0),
        "latency_per_io": latency_per_io,
        "rpm_to_temp_ratio": rpm_to_temp,
        "interrupts_per_load": r.normal(520.0, 240.0, n).clip(60.0, 1600.0),
        "ctx_per_load": r.normal(1050.0, 420.0, n).clip(120.0, 3200.0),
        "mem_swap_stress": mem_swap_stress,
        "mem_rise_delta": r.exponential(0.3, n).clip(0.0, 4.0),
        "pgmajfault_ps": r.exponential(0.4, n).clip(0.0, 6.0),
        "cpu_freq_ratio": freq_ratio,
        "dpc_pct": r.exponential(0.5, n).clip(0.0, 3.5),
        "vcore": r.normal(1.12, 0.04, n).clip(0.95, 1.32),
        "disk_queue": r.exponential(0.35, n).clip(0.0, 3.5),
        "smart_reallocated": np.zeros(n),
        "smart_pending": np.zeros(n),
        "smart_reallocated_delta": np.zeros(n),
        "smart_pending_delta": np.zeros(n),
        "sys_errors": r.poisson(0.01, n).clip(0, 1),
        "instability_score": np.zeros(n),
        "temp_load_drift": r.normal(0.0, 0.06, n).clip(-0.25, 0.25),
        "latency_io_slope": r.normal(0.0, 0.08, n).clip(-0.30, 0.30),
        "mem_stress_slope": r.normal(0.0, 0.008, n).clip(-0.04, 0.04),
    }
    return np.column_stack([d[f] for f in FEATURES]).astype(float)


def _fault_probes(medians: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Generate clean workload probes + fault probes to validate candidate models before swap."""
    clean_base = synthetic_baseline(400, seed=101)
    idx = {f: i for i, f in enumerate(FEATURES)}

    faults = []
    # 1. Thermal paste / cooling failure at low CPU load
    f1 = medians.copy()
    f1[idx["temp_per_load"]] = 4.5
    f1[idx["rpm_to_temp_ratio"]] = 12.0
    f1[idx["cpu_freq_ratio"]] = 0.45
    f1[idx["temp_load_drift"]] = 1.4
    faults.append(f1)

    # 2. Storage degradation + pending sectors
    f2 = medians.copy()
    f2[idx["latency_per_io"]] = 32.0
    f2[idx["disk_queue"]] = 18.0
    f2[idx["smart_pending"]] = 8.0
    f2[idx["smart_pending_delta"]] = 3.0
    f2[idx["latency_io_slope"]] = 4.0
    faults.append(f2)

    # 3. Quiet shutdown-prone laptop (crash reboot + memory/swap thrashing + stalled disk)
    f3 = medians.copy()
    f3[idx["mem_swap_stress"]] = 0.92
    f3[idx["mem_rise_delta"]] = 25.0
    f3[idx["pgmajfault_ps"]] = 250.0
    f3[idx["latency_per_io"]] = 18.0
    f3[idx["instability_score"]] = 1.0
    f3[idx["mem_stress_slope"]] = 0.25
    faults.append(f3)

    return clean_base, np.vstack(faults)


CALIBRATION_VERSION = 2

HEALTHY_DEFAULTS = {
    "temp_per_load": 0.55,
    "latency_per_io": 0.06,
    "rpm_to_temp_ratio": 42.0,
    "interrupts_per_load": 520.0,
    "ctx_per_load": 1050.0,
    "mem_swap_stress": 0.28,
    "mem_rise_delta": 0.2,
    "pgmajfault_ps": 0.3,
    "cpu_freq_ratio": 0.96,
    "dpc_pct": 0.4,
    "vcore": 1.12,
    "disk_queue": 0.25,
    "smart_reallocated": 0.0,
    "smart_pending": 0.0,
    "smart_reallocated_delta": 0.0,
    "smart_pending_delta": 0.0,
    "sys_errors": 0.0,
    "instability_score": 0.0,
    "temp_load_drift": 0.0,
    "latency_io_slope": 0.0,
    "mem_stress_slope": 0.0,
}


class Engine:
    def __init__(self, path: str):
        self.path = path
        self.model = None
        self.medians = None
        self.quantiles = None
        self.explainer = None
        self._lock = threading.RLock()

    def _fit_bundle(self, raw: np.ndarray):
        medians = np.array([HEALTHY_DEFAULTS[f] for f in FEATURES], dtype=float)
        for j in range(raw.shape[1]):
            col = raw[:, j]
            valid = col[np.isfinite(col)]
            if len(valid) > 0:
                medians[j] = float(np.median(valid))
        imputed = np.where(np.isnan(raw), medians, raw)
        X = self.normalize(imputed)
        model = IsolationForest(n_estimators=200, max_samples=256, contamination="auto", random_state=42).fit(X)
        raw_scores = -model.score_samples(X)
        # Calibrate baseline percentiles so normal median maps ~0.25 and 99th pct ~0.62
        qs = np.quantile(raw_scores, [0.0, 0.25, 0.50, 0.75, 0.90, 0.98, 0.995, 1.0])
        return model, medians, qs, X

    def _calibrate(
        self,
        raw_scores: np.ndarray,
        qs: np.ndarray,
        raw_imputed: np.ndarray,
        present_mask: np.ndarray | None = None,
        use_safety_floor: bool = True,
    ) -> np.ndarray:
        target_y = np.array([0.05, 0.15, 0.25, 0.38, 0.50, 0.60, 0.68, 0.88], dtype=float)
        # Ensure strictly non-decreasing knots
        knots = np.maximum.accumulate(qs)
        if knots[-1] - knots[0] < 1e-6:
            cal = np.full_like(raw_scores, 0.25, dtype=float)
        else:
            cal = np.interp(raw_scores, knots, target_y, left=0.05, right=0.95)
            if raw_scores.max() > knots[-1]:
                extra = np.clip((raw_scores - knots[-1]) / max(knots[-1] - knots[0], 0.05), 0.0, 0.12)
                cal = np.where(raw_scores > knots[-1], np.minimum(0.99, 0.88 + extra), cal)

        if not use_safety_floor:
            return np.clip(cal, 0.0, 0.99)

        # Deterministic safety boost for severe physical/stability faults even when other sensors are missing
        idx = {f: i for i, f in enumerate(FEATURES)}
        for row_i in range(len(raw_imputed)):
            r = raw_imputed[row_i]
            m = present_mask[row_i] if present_mask is not None else np.ones(len(FEATURES), dtype=bool)
            floor = 0.0
            if m[idx["instability_score"]] and r[idx["instability_score"]] >= 0.80:
                floor = max(floor, 0.74)
            if (m[idx["smart_pending"]] and r[idx["smart_pending"]] >= 1.0) or (m[idx["smart_pending_delta"]] and r[idx["smart_pending_delta"]] >= 1.0):
                floor = max(floor, 0.78)
            if (m[idx["smart_reallocated_delta"]] and r[idx["smart_reallocated_delta"]] >= 1.0) or (m[idx["smart_reallocated"]] and r[idx["smart_reallocated"]] >= 5.0):
                floor = max(floor, 0.72)
            if m[idx["mem_swap_stress"]] and r[idx["mem_swap_stress"]] >= 0.85:
                floor = max(floor, 0.75)
            if m[idx["temp_per_load"]] and r[idx["temp_per_load"]] >= 3.0:
                floor = max(floor, 0.76)
            if m[idx["latency_per_io"]] and r[idx["latency_per_io"]] >= 15.0:
                floor = max(floor, 0.74)
            if m[idx["sys_errors"]] and r[idx["sys_errors"]] >= 3.0:
                floor = max(floor, 0.75)
            if floor > cal[row_i]:
                cal[row_i] = floor
        return np.clip(cal, 0.0, 0.99)

    def fit(self, raw: np.ndarray, validate: bool = False) -> bool:
        model, medians, qs, _ = self._fit_bundle(raw)
        if validate:
            if float(qs[-1] - qs[0]) < 1e-6:
                log.warning("Candidate model rejected: degenerate score distribution")
                return False
            idx = {f: i for i, f in enumerate(FEATURES)}
            if (
                medians[idx["smart_pending"]] >= 1.0
                or medians[idx["smart_reallocated_delta"]] >= 1.0
                or medians[idx["temp_per_load"]] >= 2.0
                or medians[idx["latency_per_io"]] >= 10.0
                or medians[idx["mem_swap_stress"]] >= 0.75
                or medians[idx["instability_score"]] >= 0.5
            ):
                log.warning("Candidate model rejected: poisoned baseline medians detected")
                return False
            clean_probe, fault_probe = _fault_probes(medians)
            clean_x = self.normalize(np.where(np.isnan(clean_probe), medians, clean_probe))
            fault_x = self.normalize(np.where(np.isnan(fault_probe), medians, fault_probe))
            clean_scores = self._calibrate(-model.score_samples(clean_x), qs, clean_probe, use_safety_floor=False)
            fault_tree_scores = self._calibrate(-model.score_samples(fault_x), qs, fault_probe, use_safety_floor=False)
            fault_full_scores = self._calibrate(-model.score_samples(fault_x), qs, fault_probe, use_safety_floor=True)
            fp_rate = float(np.mean(clean_scores >= C.TAU))
            # Verify the raw IsolationForest ranks every fault probe well above healthy median (~0.25)
            # and that full calibrated scoring triggers >= TAU (0.65) on all probes.
            tree_separation = float(np.mean(fault_tree_scores >= 0.35))
            fault_hit = float(np.mean(fault_full_scores >= C.TAU))
            if fp_rate > 0.08 or tree_separation < 0.99 or fault_hit < 0.99:
                log.warning(
                    "Candidate model rejected by validation gate (fp_rate=%.3f, tree_sep=%.3f, fault_hit=%.3f)",
                    fp_rate,
                    tree_separation,
                    fault_hit,
                )
                return False

        with self._lock:
            self.model = model
            self.medians = medians
            self.quantiles = qs
            self.explainer = None
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            joblib.dump(
                {
                    "model": model,
                    "medians": medians,
                    "quantiles": qs,
                    "features": FEATURES,
                    "calibration_version": CALIBRATION_VERSION,
                },
                self.path,
            )
        log.info("Isolation Forest trained and activated on %d rows", len(raw))
        return True

    def load_or_train(self):
        if os.path.exists(self.path):
            b = joblib.load(self.path)
            if (
                b.get("features") == FEATURES
                and "quantiles" in b
                and b.get("calibration_version") == CALIBRATION_VERSION
            ):
                with self._lock:
                    self.model = b["model"]
                    self.medians = b["medians"]
                    self.quantiles = b["quantiles"]
                    self.explainer = None
                return
        self.fit(synthetic_baseline(), validate=False)

    def vectorize(self, metrics: dict, ambient_temp_c: float | None = None, temporal: dict | None = None) -> tuple[np.ndarray, np.ndarray]:
        feat_dict, present_mask = derive_feature_dict(metrics, ambient_temp_c=ambient_temp_c, temporal=temporal)
        v = np.array([feat_dict[f] for f in FEATURES], dtype=float)
        with self._lock:
            med = self.medians
        imputed = np.where(np.isnan(v), med, v)
        return imputed, present_mask

    def normalize(self, raw: np.ndarray) -> np.ndarray:
        return np.clip((raw - LO) / (HI - LO), 0.0, 1.0)

    def score(self, X_norm: np.ndarray, raw_imputed: np.ndarray | None = None, present_mask: np.ndarray | None = None) -> np.ndarray:
        with self._lock:
            model = self.model
            qs = self.quantiles
        raw_s = -model.score_samples(X_norm)
        if raw_imputed is None:
            raw_imputed = LO + X_norm * (HI - LO)
        return self._calibrate(raw_s, qs, raw_imputed, present_mask=present_mask)

    def explain(self, x_norm: np.ndarray, raw_imputed: np.ndarray, present_mask: np.ndarray | None = None) -> dict:
        import shap
        with self._lock:
            if self.explainer is None:
                self.explainer = shap.TreeExplainer(self.model)
            explainer = self.explainer
            med = self.medians.copy()

        phi = np.asarray(explainer.shap_values(x_norm.reshape(1, -1))).reshape(-1)
        contrib = np.clip(-phi, 0, None)
        if contrib.sum() < 1e-12:
            contrib = np.abs(phi)

        # Exclude missing/imputed-only sensors from SHAP blame
        if present_mask is not None:
            contrib = np.where(present_mask, contrib, 0.0)

        # Reinforce deterministic safety signals so critical drivers rank clearly
        idx = {f: i for i, f in enumerate(FEATURES)}
        if present_mask is None or present_mask[idx["instability_score"]]:
            if raw_imputed[idx["instability_score"]] >= 0.80:
                contrib[idx["instability_score"]] = max(contrib[idx["instability_score"]], float(contrib.max() or 0.1) * 1.2)
        if present_mask is None or present_mask[idx["smart_pending"]]:
            if raw_imputed[idx["smart_pending"]] >= 1.0:
                contrib[idx["smart_pending"]] = max(contrib[idx["smart_pending"]], float(contrib.max() or 0.1) * 1.2)

        nonzero = np.where(contrib > 1e-12)[0]
        if len(nonzero) == 0:
            return {"top": [], "advisories": []}

        top = nonzero[np.argsort(contrib[nonzero])[::-1][:3]]
        tot = float(contrib[top].sum()) or 1.0
        items = []
        for i in top:
            f = FEATURES[i]
            direction = "high" if raw_imputed[i] > med[i] else "low"
            adv = ADVICE.get(f, {}).get(direction) or GENERIC.format(f=f)
            items.append({
                "feature": f,
                "pct": round(100 * float(contrib[i]) / tot, 1),
                "value": round(float(raw_imputed[i]), 3),
                "baseline": round(float(med[i]), 3),
                "direction": direction,
                "advice": adv,
            })

        dirs = {(x["feature"], x["direction"]) for x in items}
        advisories = [x["advice"] for x in items]
        if ("temp_per_load", "high") in dirs and (("rpm_to_temp_ratio", "low") in dirs or ("cpu_freq_ratio", "low") in dirs):
            advisories.insert(0, "Thermal throttling detected: fan/cooling response is sub-nominal under load. Clean heatsink or verify thermal paste.")
        return {"top": items, "advisories": list(dict.fromkeys(advisories))}


engine = Engine(os.getenv("AEGIS_MODEL_PATH", C.MODEL_PATH))
