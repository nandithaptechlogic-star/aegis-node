"""
Offline training and evaluation benchmark for AegisNode.
Evaluates false-positive rate on healthy/heavy workloads (idle, dev_build, stress_test)
versus detection rate & lead time on degrading trajectories, and exports a validated .joblib model.
"""
import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path
import numpy as np

SERVER_DIR = Path(__file__).resolve().parent.parent / "aegis_server"
sys.path.insert(0, str(SERVER_DIR))

from app import config as C  # noqa: E402
from app.ml import FEATURES, Engine, derive_feature_dict, synthetic_baseline  # noqa: E402
from app.pipeline import triage  # noqa: E402

_sim_spec = importlib.util.spec_from_file_location("aegis_sim", SERVER_DIR / "tools" / "simulate.py")
_sim_mod = importlib.util.module_from_spec(_sim_spec)
_sim_spec.loader.exec_module(_sim_mod)
build_scenario = _sim_mod.build_scenario


def load_jsonl_trajectories(path: str) -> list[dict]:
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def score_trajectory(eng: Engine, recs: list[dict]) -> dict:
    """Run rolling EMA + PW triage on an ordered sequence of telemetry records."""
    window = []
    ema = None
    statuses = []
    scores = []
    prev_smart = {}
    for r in recs:
        m = r.get("metrics", r)
        deltas = {}
        for k in ("smart_reallocated", "smart_pending"):
            if m.get(k) is not None:
                cur = float(m[k])
                deltas[f"{k}_delta"] = max(0.0, cur - prev_smart[k]) if k in prev_smart else 0.0
                prev_smart[k] = cur
        drift = {"temp_load_drift": 0.0, "latency_io_slope": 0.0, "mem_stress_slope": 0.0, **deltas}
        vec, mask = eng.vectorize(m, temporal=drift)
        X = eng.normalize(vec.reshape(1, -1))
        s = float(eng.score(X, raw_imputed=vec.reshape(1, -1), present_mask=mask.reshape(1, -1))[0])
        window = (window + [s])[-C.WINDOW_K:]
        pw = sum(x >= C.TAU for x in window) / len(window)
        ema = s if ema is None else C.ALPHA * s + (1 - C.ALPHA) * ema
        st = triage(pw, ema, len(window))
        scores.append(s)
        statuses.append(st)
    return {"scores": scores, "statuses": statuses}


def evaluate(eng: Engine, jsonl_path: str | None = None) -> dict:
    report = {}
    if jsonl_path and os.path.exists(jsonl_path):
        rows = load_jsonl_trajectories(jsonl_path)
        by_tag: dict[str, list[dict]] = {}
        for r in rows:
            by_tag.setdefault(r.get("workload_tag", "untagged"), []).append(r)

        for tag in ("idle", "dev_build", "stress_test", "untagged"):
            if tag in by_tag:
                res = score_trajectory(eng, by_tag[tag])
                fp = sum(1 for st in res["statuses"] if st != "Normal") / max(len(res["statuses"]), 1)
                report[f"fpr_{tag}"] = round(fp, 4)
                report[f"samples_{tag}"] = len(res["statuses"])

        if "degrading" in by_tag:
            res = score_trajectory(eng, by_tag["degrading"])
            hits = [i for i, st in enumerate(res["statuses"]) if st != "Normal"]
            report["degrading_detection_rate"] = round(len(hits) / max(len(res["statuses"]), 1), 4)
            report["degrading_first_alert_sample"] = hits[0] if hits else None

    # Always include built-in healthy busy vs. degradation sensitivity benchmark
    busy = build_scenario("busy_healthy", n_healthy=30, n_phase=40)
    busy_res = score_trajectory(eng, busy)
    report["fpr_busy_healthy"] = round(
        sum(1 for st in busy_res["statuses"][30:] if st != "Normal") / 40.0, 4
    )
    for scen in ("disk_degradation", "thermal_decay", "shutdown_laptop"):
        traj = build_scenario(scen, n_healthy=30, n_phase=40)
        res = score_trajectory(eng, traj)
        phase_hits = [i for i, st in enumerate(res["statuses"][30:]) if st != "Normal"]
        report[f"{scen}_detected"] = len(phase_hits) > 0
        report[f"{scen}_lead_samples_after_onset"] = phase_hits[0] if phase_hits else None
    return report


def main():
    p = argparse.ArgumentParser(description="Train and evaluate AegisNode Isolation Forest")
    p.add_argument("--jsonl", help="Optional JSONL dataset recorded by aegis_agent --record")
    p.add_argument("--out", default=str(SERVER_DIR / "model" / "aegis_iforest.joblib"))
    args = p.parse_args()

    eng = Engine(args.out)
    if args.jsonl and os.path.exists(args.jsonl):
        rows = load_jsonl_trajectories(args.jsonl)
        healthy = [r for r in rows if r.get("workload_tag") in ("idle", "dev_build", "stress_test")]
        if len(healthy) >= 20:
            mat = []
            for r in healthy:
                fd, _ = derive_feature_dict(r.get("metrics", {}))
                mat.append([fd[f] for f in FEATURES])
            real_arr = np.array(mat, dtype=float)
            # Blend real machine samples with healthy prior so absent sensors & full load spectrum stay calibrated
            blended = np.vstack([real_arr, synthetic_baseline(4000, seed=7)])
            ok = eng.fit(blended, validate=True)
            print(f"Trained blended model ({len(real_arr)} real + 4000 prior rows) -> validated: {ok}")
        if eng.model is None:
            print("Using calibrated baseline model for evaluation.")
            if not eng.fit(synthetic_baseline(), validate=True):
                eng.fit(synthetic_baseline(), validate=False)
    else:
        if not eng.fit(synthetic_baseline(), validate=True):
            eng.fit(synthetic_baseline(), validate=False)

    rep = evaluate(eng, args.jsonl)
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
