import time
import uuid
import numpy as np


def _healthy_metrics(cpu_percent=20.0, temp=36.0, fan=1600.0, disk_lat=1.2, disk_io=20.0):
    return {
        "cpu_percent": cpu_percent,
        "cpu_freq_ratio": 0.98,
        "interrupts_per_s": 180.0 * max(cpu_percent, 5.0),
        "cpu_ctx_switches": 320.0 * max(cpu_percent, 5.0),
        "dpc_pct": 0.4,
        "mem_percent": 45.0,
        "mem_available_mb": 8192.0,
        "mem_rise_delta": 0.1,
        "swap_percent": 1.0,
        "swap_io_pps": 1.0,
        "cpu_temp": temp,
        "fan_rpm": fan,
        "vcore": 1.12,
        "disk_read_mbps": disk_io * 0.6,
        "disk_write_mbps": disk_io * 0.4,
        "disk_latency_ms": disk_lat,
        "disk_queue": 0.3,
        "smart_reallocated": 0.0,
        "smart_pending": 0.0,
        "sys_errors": 0.0,
        "uptime_sec": 36000.0,
        "reboot_flag": 0.0,
        "recent_boot_flag": 0.0,
        "battery_percent": 95.0,
        "on_ac": True,
    }


def test_load_normalized_ratios_and_missing_sensor_exclusion(test_env):
    from app.ml import FEATURES, Engine, derive_feature_dict, synthetic_baseline

    eng = Engine(str(test_env / "ratio_test.joblib"))
    eng.fit(synthetic_baseline(2000), validate=False)

    # Missing fan_rpm and vcore (common on cloud VMs / restricted laptops)
    m = _healthy_metrics(cpu_percent=50.0, temp=52.0, fan=None)
    m["vcore"] = None
    fd, mask = derive_feature_dict(m, ambient_temp_c=25.0)
    idx_rpm = FEATURES.index("rpm_to_temp_ratio")
    idx_vcore = FEATURES.index("vcore")
    assert np.isnan(fd["rpm_to_temp_ratio"])
    assert not mask[idx_rpm]
    assert not mask[idx_vcore]

    # Trigger an actual thermal fault while fan_rpm & vcore are missing
    m["cpu_percent"] = 10.0
    m["cpu_temp"] = 88.0
    vec, fmask = eng.vectorize(m, ambient_temp_c=25.0)
    x_norm = eng.normalize(vec.reshape(1, -1))[0]
    exp = eng.explain(x_norm, vec, present_mask=fmask)
    blamed = {item["feature"] for item in exp["top"]}
    assert "rpm_to_temp_ratio" not in blamed
    assert "vcore" not in blamed
    assert "temp_per_load" in blamed


def test_busy_i7_vs_quiet_shutdown_prone_laptop(client):
    from app.db import SessionLocal
    from app.models import Node
    from app.pipeline import process
    from app.security import hash_api_key
    from pydantic import BaseModel
    from typing import Any

    class Rec(BaseModel):
        rid: str
        ts_us: int
        metrics: dict[str, Any]

    with SessionLocal() as db:
        busy_node = Node(id="busy-i7", name="Busy i7 Workstation", api_key_hash=hash_api_key("k1"))
        laptop_node = Node(id="bad-laptop", name="Quiet Shutdown Laptop", api_key_hash=hash_api_key("k2"))
        db.add_all([busy_node, laptop_node])
        db.commit()

        now = time.time_ns() // 1000
        # 1) Busy healthy i7 at 92% CPU, Turbo Boost 1.25x, heavy NVMe I/O, proportional temp & fan
        busy_recs = []
        for i in range(15):
            m = _healthy_metrics(cpu_percent=92.0, temp=74.0, fan=3200.0, disk_lat=3.5, disk_io=650.0)
            m["cpu_freq_ratio"] = 1.25
            busy_recs.append(Rec(rid=uuid.uuid4().hex, ts_us=now + i * 4_000_000, metrics=m))
        busy_res = process(db, busy_node, busy_recs)
        assert busy_res["status"] == "Normal"

        # 2) Quiet shutdown-prone laptop at 8% CPU with crash reboot, short uptime, high mem+swap, unplugged low batt
        bad_recs = []
        for i in range(15):
            m = _healthy_metrics(cpu_percent=8.0, temp=58.0, fan=None, disk_lat=45.0, disk_io=1.0)
            m["mem_percent"] = 94.0
            m["swap_percent"] = 85.0
            m["swap_io_pps"] = 350.0
            m["uptime_sec"] = 60.0 + i * 4.0
            m["recent_boot_flag"] = 1.0
            m["reboot_flag"] = 1.0 if i == 0 else 0.0
            m["battery_percent"] = 9.0
            m["on_ac"] = False
            bad_recs.append(Rec(rid=uuid.uuid4().hex, ts_us=now + i * 4_000_000, metrics=m))
        bad_res = process(db, laptop_node, bad_recs)
        assert bad_res["status"] in ("Warning", "Critical")
        assert laptop_node.explanation and len(laptop_node.explanation.get("top", [])) > 0


def test_rid_deduplication_and_persistence_filtering(client):
    from app.db import SessionLocal
    from app.models import Node, Telemetry
    from app.pipeline import process
    from app.security import hash_api_key
    from pydantic import BaseModel
    from sqlalchemy import func, select
    from typing import Any

    class Rec(BaseModel):
        rid: str
        ts_us: int
        metrics: dict[str, Any]

    with SessionLocal() as db:
        node = Node(id="dedup-node", name="Dedup Node", api_key_hash=hash_api_key("k3"))
        db.add(node)
        db.commit()

        now = time.time_ns() // 1000
        recs = [
            Rec(rid="fixed-rid-00000001", ts_us=now, metrics=_healthy_metrics()),
            Rec(rid="fixed-rid-00000002", ts_us=now + 4_000_000, metrics=_healthy_metrics()),
        ]
        r1 = process(db, node, recs)
        r2 = process(db, node, recs)
        assert r1["accepted"] == 2
        assert r2["accepted"] == 0
        assert r2["duplicates"] == 2
        cnt = db.scalar(select(func.count(Telemetry.id)).where(Telemetry.node_id == "dedup-node"))
        assert cnt == 2


def test_candidate_model_validation_rejects_poisoned_data(test_env):
    from app.ml import FEATURES, Engine

    eng = Engine(str(test_env / "gate_test.joblib"))
    # Poisoned training dataset where smart_pending=10 and temp_per_load=5.0 are treated as "normal"
    poisoned = np.zeros((300, len(FEATURES)), dtype=float)
    poisoned[:, FEATURES.index("smart_pending")] = 10.0
    poisoned[:, FEATURES.index("temp_per_load")] = 5.0
    poisoned[:, FEATURES.index("instability_score")] = 1.0
    ok = eng.fit(poisoned, validate=True)
    assert ok is False
