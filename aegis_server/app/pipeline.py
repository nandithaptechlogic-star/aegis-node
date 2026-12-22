from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
import threading
import requests
import numpy as np
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import config as C
from .ml import FEATURES, derive_feature_dict, engine
from .models import Incident, Node, Telemetry
from .security import validate_webhook_url

log = logging.getLogger("aegis.pipeline")


@dataclass
class _NodeWindowState:
    short_tpl: deque = field(default_factory=lambda: deque(maxlen=C.SHORT_WINDOW_N))
    long_tpl: deque = field(default_factory=lambda: deque(maxlen=C.LONG_WINDOW_N))
    short_lat: deque = field(default_factory=lambda: deque(maxlen=C.SHORT_WINDOW_N))
    short_mem: deque = field(default_factory=lambda: deque(maxlen=C.SHORT_WINDOW_N))
    idle_temps: deque = field(default_factory=lambda: deque(maxlen=120))
    last_smart: dict = field(default_factory=dict)
    hydrated: bool = False


_STATE_LOCK = threading.Lock()
_NODE_STATES: dict[str, _NodeWindowState] = {}


def reset_state(node_id: str | None = None):
    """Clear in-memory node rolling caches (used in tests or node deletion)."""
    with _STATE_LOCK:
        if node_id is None:
            _NODE_STATES.clear()
        else:
            _NODE_STATES.pop(node_id, None)


def _linear_slope(points: deque[tuple[float, float]]) -> float:
    """Compute slope d(metric)/dt in units per minute; neutral 0.0 during cold start."""
    if len(points) < C.MIN_DRIFT_SAMPLES:
        return 0.0
    ts = np.array([p[0] for p in points], dtype=float)
    ys = np.array([p[1] for p in points], dtype=float)
    t_min = (ts - ts[0]) / 60.0
    if t_min[-1] <= 1e-6:
        return 0.0
    t_centered = t_min - t_min.mean()
    denom = float(np.dot(t_centered, t_centered))
    if denom <= 1e-9:
        return 0.0
    return float(np.dot(t_centered, ys - ys.mean()) / denom)


def _hydrate_state(db: Session, node_id: str, st: _NodeWindowState):
    if st.hydrated:
        return
    prior_rows = db.scalars(
        select(Telemetry).where(Telemetry.node_id == node_id).order_by(Telemetry.ts_us.desc()).limit(C.LONG_WINDOW_N)
    ).all()[::-1]
    for r in prior_rows:
        m = r.metrics or {}
        cpu = m.get("cpu_percent")
        temp = m.get("cpu_temp")
        if cpu is not None and temp is not None and float(cpu) < 20.0:
            st.idle_temps.append(float(temp))
        amb = float(np.median(st.idle_temps)) if len(st.idle_temps) >= 5 else C.AMBIENT_TEMP_C
        fd, _ = derive_feature_dict(m, ambient_temp_c=amb)
        t_sec = r.ts_us / 1_000_000.0
        if not np.isnan(fd["temp_per_load"]):
            st.short_tpl.append(fd["temp_per_load"])
            st.long_tpl.append(fd["temp_per_load"])
        if not np.isnan(fd["latency_per_io"]):
            st.short_lat.append((t_sec, fd["latency_per_io"]))
        if not np.isnan(fd["mem_swap_stress"]):
            st.short_mem.append((t_sec, fd["mem_swap_stress"]))
        for k in ("smart_reallocated", "smart_pending"):
            if m.get(k) is not None:
                st.last_smart[k] = float(m[k])
    st.hydrated = True


def _send_alert_async(url: str, node: Node, status: str, explanation: dict):
    def _post():
        try:
            safe_url = validate_webhook_url(url)
            top_causes = [f"{t.get('feature')} ({t.get('pct')}%)" for t in explanation.get("top", [])]
            payload = {
                "source": "AegisNode 2.0 Server",
                "event": "HARDWARE_ANOMALY_ALERT",
                "node_id": node.id,
                "node_name": node.name,
                "severity": status,
                "score": round(node.score or 0.0, 4),
                "ema": round(node.ema or 0.0, 4),
                "persistence_pw": f"{(node.pw or 0.0)*100:.1f}%",
                "primary_root_causes": top_causes,
                "prescriptive_advisories": explanation.get("advisories", []),
                "timestamp": datetime.now(timezone.utc).isoformat()
            }
            requests.post(safe_url, json=payload, timeout=5)
            log.info("Out-of-band alert delivered to %s for node %s", safe_url, node.name)
        except Exception as e:
            log.warning("Out-of-band alert webhook failed: %s", e)
    threading.Thread(target=_post, daemon=True).start()


def triage(pw: float, ema: float, n_obs: int) -> str:
    if n_obs < C.MIN_WINDOW:
        return "Normal"
    if pw >= C.CRIT_PW or ema >= C.CRIT_EMA:
        return "Critical"
    if pw >= C.WARN_PW:
        return "Warning"
    return "Normal" if ema < C.TAU else "Warning"


def process(db: Session, node: Node, records: list) -> dict:
    seen = set(db.scalars(select(Telemetry.rid).where(Telemetry.node_id == node.id,
                                                      Telemetry.rid.in_([r.rid for r in records]))))
    fresh, dup = {}, 0
    for r in records:
        if r.rid in seen or r.rid in fresh:
            dup += 1
        else:
            fresh[r.rid] = r
    if not fresh:
        return {"accepted": 0, "duplicates": dup}
    recs = sorted(fresh.values(), key=lambda r: r.ts_us)

    raw_rows = []
    mask_rows = []
    derived_list = []

    with _STATE_LOCK:
        st = _NODE_STATES.setdefault(node.id, _NodeWindowState())
        _hydrate_state(db, node.id, st)

        for r in recs:
            m = r.metrics or {}
            cpu = m.get("cpu_percent")
            temp = m.get("cpu_temp")
            if cpu is not None and temp is not None and float(cpu) < 20.0:
                st.idle_temps.append(float(temp))
            amb = float(np.median(st.idle_temps)) if len(st.idle_temps) >= 5 else C.AMBIENT_TEMP_C

            # Non-negative SMART deltas when agent omitted them or counter reset
            smart_deltas = {}
            for k in ("smart_reallocated", "smart_pending"):
                dk = f"{k}_delta"
                if m.get(dk) is not None:
                    smart_deltas[dk] = max(0.0, float(m[dk]))
                    if m.get(k) is not None:
                        st.last_smart[k] = float(m[k])
                elif m.get(k) is not None:
                    cur = float(m[k])
                    prev = st.last_smart.get(k)
                    smart_deltas[dk] = max(0.0, cur - prev) if prev is not None else 0.0
                    st.last_smart[k] = cur

            base_fd, _ = derive_feature_dict(m, ambient_temp_c=amb, temporal=smart_deltas)
            t_sec = r.ts_us / 1_000_000.0
            if not np.isnan(base_fd["temp_per_load"]):
                st.short_tpl.append(base_fd["temp_per_load"])
                st.long_tpl.append(base_fd["temp_per_load"])
            if not np.isnan(base_fd["latency_per_io"]):
                st.short_lat.append((t_sec, base_fd["latency_per_io"]))
            if not np.isnan(base_fd["mem_swap_stress"]):
                st.short_mem.append((t_sec, base_fd["mem_swap_stress"]))

            temp_drift = 0.0
            if len(st.short_tpl) >= C.MIN_DRIFT_SAMPLES and len(st.long_tpl) >= C.MIN_DRIFT_SAMPLES:
                temp_drift = float(np.mean(st.short_tpl) - np.mean(st.long_tpl))

            temporal = {
                **smart_deltas,
                "temp_load_drift": temp_drift,
                "latency_io_slope": _linear_slope(st.short_lat),
                "mem_stress_slope": _linear_slope(st.short_mem),
            }
            vec, mask = engine.vectorize(m, ambient_temp_c=amb, temporal=temporal)
            raw_rows.append(vec)
            mask_rows.append(mask)
            derived_list.append({f: (None if not mask[i] else round(float(vec[i]), 4)) for i, f in enumerate(FEATURES)})

    raw = np.vstack(raw_rows)
    masks = np.vstack(mask_rows)
    X = engine.normalize(raw)
    scores = engine.score(X, raw_imputed=raw, present_mask=masks)

    prior = list(reversed(db.scalars(select(Telemetry.score).where(Telemetry.node_id == node.id)
                                     .order_by(Telemetry.ts_us.desc()).limit(C.WINDOW_K - 1)).all()))
    window, ema = prior, node.ema
    status, pw = node.status, node.pw or 0.0
    for r, s, der in zip(recs, scores, derived_list):
        s = float(s)
        window = (window + [s])[-C.WINDOW_K:]
        pw = sum(x >= C.TAU for x in window) / len(window)
        ema = s if ema is None else C.ALPHA * s + (1 - C.ALPHA) * ema
        status = triage(pw, ema, len(window))

        drift_mag = max(abs(der.get("temp_load_drift") or 0.0), abs(der.get("latency_io_slope") or 0.0))
        is_stable = (
            status == "Normal"
            and ema < C.RETRAIN_MAX_EMA
            and pw <= C.RETRAIN_MAX_PW
            and abs(der.get("temp_load_drift") or 0.0) <= C.RETRAIN_MAX_DRIFT
            and (der.get("latency_io_slope") or 0.0) <= C.RETRAIN_MAX_SLOPE
            and (der.get("smart_pending_delta") or 0.0) == 0.0
            and (der.get("instability_score") or 0.0) < 0.5
        )
        db.add(Telemetry(
            node_id=node.id,
            rid=r.rid,
            ts_us=r.ts_us,
            metrics=r.metrics,
            derived=der,
            drift_score=round(float(drift_mag), 4),
            is_stable=bool(is_stable),
            score=s,
            ema=ema,
            pw=pw,
            status=status,
        ))

    node.score, node.ema, node.pw, node.status = float(scores[-1]), ema, pw, status
    node.last_seen = datetime.now(timezone.utc)

    if status != "Normal":
        node.explanation = engine.explain(X[-1], raw[-1], present_mask=masks[-1])
        active_inc = db.scalar(select(Incident).where(Incident.node_id == node.id, Incident.status == "Active"))
        top_cause = node.explanation.get("top", [{}])[0].get("feature", "multivariate") if node.explanation else None
        if not active_inc:
            new_inc = Incident(node_id=node.id, severity=status, status="Active",
                               score=node.score, ema=node.ema, pw=node.pw,
                               primary_cause=top_cause, explanation=node.explanation)
            db.add(new_inc)
            if C.ALERT_WEBHOOK_URL:
                _send_alert_async(C.ALERT_WEBHOOK_URL, node, status, node.explanation)
        else:
            if status == "Critical" and active_inc.severity != "Critical":
                active_inc.severity = "Critical"
                if C.ALERT_WEBHOOK_URL:
                    _send_alert_async(C.ALERT_WEBHOOK_URL, node, status, node.explanation)
            active_inc.score, active_inc.ema, active_inc.pw = node.score, node.ema, node.pw
            active_inc.explanation = node.explanation
    else:
        active_inc = db.scalar(select(Incident).where(Incident.node_id == node.id, Incident.status == "Active"))
        if active_inc:
            active_inc.status = "Resolved"
            active_inc.resolved_at = datetime.now(timezone.utc)
        if node.explanation and node.explanation.get("top"):
            node.explanation = {**node.explanation, "nominal": True}
        else:
            node.explanation = {"top": [], "advisories": [], "nominal": True}

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"accepted": 0, "duplicates": dup + len(recs)}
    return {"accepted": len(recs), "duplicates": dup, "status": status, "pw": pw, "ema": ema, "score": node.score}
