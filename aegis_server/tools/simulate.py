"""AegisNode multi-scenario telemetry simulator (busy_healthy, disk_degradation, thermal_decay, shutdown_laptop)."""
import argparse
import os
import sys
import time
import uuid
import numpy as np
import requests


def build_scenario(scenario: str, n_healthy: int = 40, n_phase: int = 40) -> list[dict]:
    rng = np.random.default_rng(99)
    now = time.time_ns() // 1000
    total = n_healthy + n_phase
    recs = []

    for i in range(total):
        is_phase2 = i >= n_healthy
        k = (i - n_healthy + 1) / max(n_phase, 1) if is_phase2 else 0.0
        cpu = float(rng.uniform(12.0, 35.0))
        m = {
            "cpu_percent": cpu,
            "cpu_freq_ratio": float(rng.normal(0.98, 0.03)),
            "interrupts_per_s": float(180.0 * max(cpu, 5.0) + rng.normal(0, 120)),
            "cpu_ctx_switches": float(320.0 * max(cpu, 5.0) + rng.normal(0, 200)),
            "dpc_pct": float(rng.exponential(0.4)),
            "mem_percent": float(rng.normal(48.0, 5.0)),
            "mem_available_mb": 8192.0,
            "mem_rise_delta": 0.2,
            "swap_percent": 1.0,
            "swap_io_pps": 1.5,
            "cpu_temp": float(25.0 + 0.55 * max(cpu, 10.0)),
            "fan_rpm": float(42.0 * (25.0 + 0.55 * max(cpu, 10.0))),
            "vcore": 1.12,
            "disk_read_mbps": float(rng.exponential(15.0)),
            "disk_write_mbps": float(rng.exponential(10.0)),
            "disk_latency_ms": float(rng.gamma(1.5, 0.8) + 0.4),
            "disk_queue": 0.3,
            "smart_reallocated": 0.0,
            "smart_pending": 0.0,
            "sys_errors": 0.0,
            "uptime_sec": 72000.0,
            "reboot_flag": 0.0,
            "recent_boot_flag": 0.0,
            "battery_percent": 100.0,
            "on_ac": True,
        }
        if is_phase2:
            if scenario == "busy_healthy":
                busy_cpu = float(rng.uniform(82.0, 96.0))
                m["cpu_percent"] = busy_cpu
                m["cpu_freq_ratio"] = 1.18
                m["cpu_temp"] = 25.0 + 0.55 * busy_cpu
                m["fan_rpm"] = 43.0 * m["cpu_temp"]
                m["interrupts_per_s"] = 180.0 * busy_cpu
                m["cpu_ctx_switches"] = 320.0 * busy_cpu
                m["disk_read_mbps"] = 420.0
                m["disk_write_mbps"] = 280.0
                m["disk_latency_ms"] = 4.2
            elif scenario == "disk_degradation":
                m["disk_read_mbps"] = 2.0
                m["disk_write_mbps"] = 1.5
                m["disk_latency_ms"] = 12.0 + 180.0 * k
                m["disk_queue"] = min(32.0, 2.0 + 28.0 * k)
                m["smart_pending"] = float(int(12 * k))
                m["smart_reallocated"] = float(int(20 * k))
            elif scenario == "thermal_decay":
                m["cpu_percent"] = 14.0
                m["cpu_temp"] = 45.0 + 48.0 * k
                m["fan_rpm"] = 900.0 - 500.0 * k
                m["cpu_freq_ratio"] = 0.95 - 0.50 * k
            elif scenario == "shutdown_laptop":
                m["cpu_percent"] = 9.0
                m["mem_percent"] = 88.0 + 9.0 * k
                m["swap_percent"] = 70.0 + 25.0 * k
                m["swap_io_pps"] = 220.0 + 300.0 * k
                m["uptime_sec"] = 95.0
                m["recent_boot_flag"] = 1.0
                m["reboot_flag"] = 1.0 if i == n_healthy else 0.0
                m["battery_percent"] = 12.0
                m["on_ac"] = False

        recs.append({"rid": uuid.uuid4().hex, "ts_us": now - (total - i) * 4_000_000, "metrics": m})
    return recs


def main():
    p = argparse.ArgumentParser(description="Simulate AegisNode scenarios")
    p.add_argument("url", nargs="?", default="http://127.0.0.1:8000")
    p.add_argument("--node-id", default=os.getenv("AEGIS_NODE_ID", "sim-node-0000-0000-000000000001"))
    p.add_argument("--api-key", default=os.getenv("AEGIS_API_KEY", "ak_sim_node_secret_key_123456789"))
    p.add_argument("--scenario", choices=["busy_healthy", "disk_degradation", "thermal_decay", "shutdown_laptop"],
                   default="disk_degradation")
    args = p.parse_args()

    recs = build_scenario(args.scenario)
    headers = {"X-Node-Id": args.node_id, "X-Api-Key": args.api_key}
    base = args.url.rstrip("/")
    print(f"Streaming scenario={args.scenario} ({len(recs)} samples) to {base} node={args.node_id}...")
    last = {}
    for i in range(0, len(recs), 20):
        chunk = recs[i:i + 20]
        r = requests.post(f"{base}/api/v1/telemetry/batch", json={"records": chunk}, headers=headers, timeout=15)
        r.raise_for_status()
        last = r.json()
        print(f"  Batch {i:3d}-{i+len(chunk):3d}: status={last.get('status')} score={last.get('score'):.3f} ema={last.get('ema'):.3f} pw={last.get('pw'):.1%}")
    print("Final result:", last)


if __name__ == "__main__":
    main()
