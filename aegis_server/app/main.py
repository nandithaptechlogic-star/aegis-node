import asyncio
import csv
import io
import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import anyio
import numpy as np
import requests
from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from . import config as C
from .bundle import build_agent_bundle_zip, detect_lan_ip, probe_os_service, resolve_reachable_server_url
from .db import SessionLocal, db_size_bytes, ensure_schema, get_db
from .errors import (
    AUTH_INVALID_CREDENTIALS,
    AUTH_REFRESH_REUSE,
    AUTH_TOKEN_INVALID,
    DB_LOCKED_OR_DOWN,
    MODEL_RETRAIN_SKIPPED,
    NODE_NOT_FOUND,
    AegisError,
    register_exception_handlers,
)
from .logging_setup import configure_logging
from .ml import FEATURES, derive_feature_dict, engine as ml
from .models import Incident, Node, RefreshToken, Telemetry, User
from .pipeline import process, reset_state
from .retention import get_cleanup_status, prune_expired
from .security import (
    DUMMY_HASH,
    check_login_rate_limit,
    clear_login_failures,
    consume_ws_ticket,
    create_enrollment_token,
    create_ws_ticket,
    current_user,
    decode,
    hash_api_key,
    hash_password,
    make_token,
    new_api_key,
    node_auth,
    record_login_failure,
    require_admin,
    require_node_access,
    validate_webhook_url,
    verify_enroll_key,
    verify_password,
)

log = logging.getLogger("aegis")
_SERVER_STARTED_AT = time.time()


def _extract_retrain_matrix(rows: list[Telemetry]) -> np.ndarray:
    mat = []
    for r in rows:
        d = r.derived
        if not d:
            d, _ = derive_feature_dict(r.metrics or {})
        mat.append([np.nan if d.get(f) is None else float(d[f]) for f in FEATURES])
    return np.array(mat, dtype=float)


async def _auto_retrain_task():
    """Continuously retrain on verified stable, low-drift normal samples with candidate validation."""
    while True:
        await asyncio.sleep(C.AUTO_RETRAIN_INTERVAL_S)
        if not C.AUTO_RETRAIN_ENABLED:
            continue
        try:
            with SessionLocal() as db:
                rows = db.scalars(
                    select(Telemetry)
                    .where(Telemetry.status == "Normal", Telemetry.is_stable.is_(True))
                    .order_by(Telemetry.id.desc())
                    .limit(50000)
                ).all()
                if len(rows) >= C.AUTO_RETRAIN_MIN_SAMPLES:
                    raw = _extract_retrain_matrix(rows)
                    ok = ml.fit(raw, validate=True)
                    if ok:
                        log.info("Validated auto-retrain completed on %d stable fleet samples", len(rows))
                    else:
                        log.warning(
                            "[%s] aegis_server.ml: Auto-retrain skipped because candidate model failed validation gate.",
                            MODEL_RETRAIN_SKIPPED,
                            extra={"error_code": MODEL_RETRAIN_SKIPPED, "component": "aegis_server.ml"},
                        )
        except Exception as e:
            log.debug("Auto-retrain task error: %s", e)


async def _retention_task():
    """Periodically prune expired telemetry and refresh tokens."""
    while True:
        await asyncio.sleep(C.RETENTION_INTERVAL_S)
        try:
            with SessionLocal() as db:
                prune_expired(db)
        except Exception as e:
            log.debug("Retention task error: %s", e)


@asynccontextmanager
async def lifespan(_):
    configure_logging()
    C.validate_production_config()
    ensure_schema()
    ml.load_or_train()
    with SessionLocal() as db:
        if not db.scalar(select(User).limit(1)):
            if not C.ADMIN_PASSWORD:
                log.warning("No users exist and AEGIS_ADMIN_PASSWORD is unset: set it to bootstrap an admin")
            else:
                db.add(User(username=C.ADMIN_USER, password_hash=hash_password(C.ADMIN_PASSWORD), role="admin"))
                db.commit()
        if C.DEV_SEED:
            sim_id = "sim-node-0000-0000-000000000001"
            sim_key = "ak_sim_node_secret_key_123456789"
            if not db.get(Node, sim_id):
                admin_u = db.scalar(select(User).where(User.role == "admin").order_by(User.id))
                db.add(
                    Node(
                        id=sim_id,
                        name="Simulation Cluster 01",
                        hostname="sim-cluster-01",
                        machine_id="sim-machine-0001",
                        os_platform="Simulation",
                        capabilities=["cpu", "memory", "disk_io", "temp", "fan", "smart"],
                        owner_id=admin_u.id if admin_u else None,
                        api_key_hash=hash_api_key(sim_key),
                    )
                )
                db.commit()
                log.info("AEGIS_DEV_SEED=true: bootstrapped simulation node %s", sim_id)
    retrain_bg = asyncio.create_task(_auto_retrain_task())
    retention_bg = asyncio.create_task(_retention_task())
    yield
    retrain_bg.cancel()
    retention_bg.cancel()


app = FastAPI(title="AegisNode Server", version="2.0", lifespan=lifespan)
register_exception_handlers(app)


class LoginIn(BaseModel):
    username: str
    password: str


class RefreshIn(BaseModel):
    refresh_token: str


class SwitchAccountIn(BaseModel):
    user_id: int


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=10, max_length=128)
    role: str = Field(default="viewer", pattern="^(admin|viewer)$")


class NodeIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    owner_id: int | None = None


class NodeRegisterIn(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    hostname: str = Field(min_length=1, max_length=128)
    machine_id: str | None = Field(default=None, max_length=128)
    os_platform: str | None = Field(default=None, max_length=32)
    ip_address: str | None = Field(default=None, max_length=64)
    agent_service_status: str | None = Field(default=None, max_length=32)
    capabilities: list[str] = Field(default_factory=list)
    owner_username: str | None = Field(default=None, max_length=64)


class NodeUpdateIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)


class Record(BaseModel):
    rid: str = Field(min_length=8, max_length=64)
    ts_us: int
    metrics: dict[str, Any]
    diag: dict[str, Any] | None = None


class BatchIn(BaseModel):
    records: list[Record] = Field(min_length=1, max_length=500)
    diag: dict[str, Any] | None = None


class Hub:
    def __init__(self):
        self.clients: dict[WebSocket, tuple[int, str]] = {}

    async def broadcast(self, msg: dict, owner_id: int | None):
        for ws, (uid, role) in list(self.clients.items()):
            if role != "admin" and owner_id != uid:
                continue
            try:
                await ws.send_json(msg)
            except Exception:
                self.clients.pop(ws, None)


hub = Hub()


def _accessible_node_ids(db: Session, u: User) -> list[str] | None:
    if u.role == "admin":
        return None
    return list(db.scalars(select(Node.id).where(Node.owner_id == u.id)).all())


def _issue(db: Session, u: User) -> dict:
    access, _, _ = make_token(str(u.id), "access", timedelta(minutes=C.ACCESS_TTL_MIN), role=u.role)
    refresh, jti, exp = make_token(str(u.id), "refresh", timedelta(days=C.REFRESH_TTL_DAYS))
    db.add(RefreshToken(jti=jti, user_id=u.id, expires_at=exp))
    db.commit()
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "bearer",
        "role": u.role,
        "username": u.username,
        "user_id": u.id,
    }


@app.post("/api/v1/auth/login")
def login(b: LoginIn, request: Request, db: Session = Depends(get_db)):
    client_ip = request.client.host if request.client else "unknown"
    rate_key = f"{client_ip}:{b.username.lower()}"
    check_login_rate_limit(rate_key)

    u = db.scalar(select(User).where(User.username == b.username))
    ok = verify_password(u.password_hash if u else DUMMY_HASH, b.password)
    if not (u and ok and u.is_active):
        record_login_failure(rate_key)
        log.warning("Login failed", extra={"client_ip": client_ip, "error_code": AUTH_INVALID_CREDENTIALS})
        raise AegisError(
            AUTH_INVALID_CREDENTIALS,
            "aegis_server.auth",
            "Invalid username or password.",
            "Verify your username and password and try again.",
            status_code=401,
        )
    clear_login_failures(rate_key)
    log.info("Login succeeded", extra={"client_ip": client_ip, "user_id": u.id})
    return _issue(db, u)


@app.post("/api/v1/auth/refresh")
def refresh(b: RefreshIn, db: Session = Depends(get_db)):
    p = decode(b.refresh_token, "refresh")
    row = db.get(RefreshToken, p["jti"])
    if not row or row.revoked:
        for t in db.scalars(select(RefreshToken).where(RefreshToken.user_id == int(p["sub"]))):
            t.revoked = True
        db.commit()
        raise AegisError(
            AUTH_REFRESH_REUSE,
            "aegis_server.auth",
            "Refresh token reuse detected.",
            "All sessions were revoked for safety; sign in again.",
            status_code=401,
        )
    row.revoked = True
    u = db.get(User, row.user_id)
    if not u or not u.is_active:
        db.commit()
        raise AegisError(
            AUTH_TOKEN_INVALID,
            "aegis_server.auth",
            "Unknown or inactive user.",
            "Sign in with an active operator account.",
            status_code=401,
        )
    return _issue(db, u)


@app.post("/api/v1/auth/logout")
def logout(b: RefreshIn, db: Session = Depends(get_db)):
    row = db.get(RefreshToken, decode(b.refresh_token, "refresh")["jti"])
    if row:
        row.revoked = True
        db.commit()
    return {"ok": True}


@app.post("/api/v1/auth/ws-ticket")
def ws_ticket(u: User = Depends(current_user)):
    """Issue a short-lived, single-use WebSocket ticket so JWTs never appear in URLs."""
    return {"ticket": create_ws_ticket(u.id), "ttl_sec": C.WS_TICKET_TTL_SEC}


@app.post("/api/v1/auth/switch-account")
def switch_account(b: SwitchAccountIn, current: User = Depends(require_admin), db: Session = Depends(get_db)):
    target = db.get(User, b.user_id)
    if not target or not target.is_active:
        raise HTTPException(404, "Target operator account not found or inactive")
    log.info("Admin %s switched session to user %s", current.username, target.username)
    return _issue(db, target)


@app.post("/api/v1/users", status_code=201)
def create_user(b: UserIn, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    if db.scalar(select(User).where(User.username == b.username)):
        raise HTTPException(409, "Username taken")
    db.add(User(username=b.username, password_hash=hash_password(b.password), role=b.role))
    db.commit()
    return {"ok": True}


@app.get("/api/v1/users")
def list_users(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    return [
        {
            "id": u.id,
            "username": u.username,
            "role": u.role,
            "is_active": u.is_active,
            "created_at": u.created_at.isoformat() if u.created_at else None,
        }
        for u in db.scalars(select(User).order_by(User.id))
    ]


@app.delete("/api/v1/users/{user_id}", status_code=204)
def delete_user(user_id: int, current: User = Depends(require_admin), db: Session = Depends(get_db)):
    if user_id == current.id:
        raise HTTPException(400, "Cannot delete your own active administrator account")
    u = db.get(User, user_id)
    if u:
        db.delete(u)
        db.commit()


def _node_out(n: Node, sparkline: list[float] | None = None) -> dict:
    last = n.last_seen.replace(tzinfo=timezone.utc) if n.last_seen and n.last_seen.tzinfo is None else n.last_seen
    last_conn = n.last_connected_at.replace(tzinfo=timezone.utc) if n.last_connected_at and n.last_connected_at.tzinfo is None else n.last_connected_at
    offline = last is None or (datetime.now(timezone.utc) - last).total_seconds() > C.OFFLINE_AFTER_S
    diag = n.last_diag or {}
    svc_status = diag.get("agent_service_status") or n.agent_service_status or "unknown"
    out = {
        "id": n.id,
        "name": n.name,
        "hostname": n.hostname,
        "machine_id": n.machine_id,
        "os_platform": n.os_platform,
        "ip_address": diag.get("ip_address") or n.ip_address,
        "agent_service_status": svc_status,
        "capabilities": n.capabilities or [],
        "owner_id": n.owner_id,
        "status": n.status,
        "offline": offline,
        "heartbeat_status": "Offline" if offline else "Online",
        "score": n.score,
        "ema": n.ema,
        "pw": n.pw,
        "last_seen": last.isoformat() if last else None,
        "last_connected_at": (last_conn or last).isoformat() if (last_conn or last) else None,
        "last_diag": n.last_diag,
    }
    if sparkline is not None:
        out["sparkline"] = sparkline
    return out


@app.post("/api/v1/nodes/register")
def auto_register_node(
    b: NodeRegisterIn,
    request: Request,
    token_owner_id: int | None = Depends(verify_enroll_key),
    db: Session = Depends(get_db),
):
    """
    Zero-touch agent enrollment keyed by machine_id (or hostname) to prevent duplicates across restarts.
    Reuses existing node ID and rotates its API key cleanly.
    """
    machine_key = (b.machine_id or b.hostname).strip()
    existing = db.scalar(select(Node).where(Node.machine_id == machine_key))
    if not existing and b.hostname:
        existing = db.scalar(select(Node).where(Node.hostname == b.hostname.strip()))

    owner_id = token_owner_id
    if b.owner_username:
        owner = db.scalar(select(User).where(User.username == b.owner_username.strip()))
        if not owner:
            raise AegisError(NODE_NOT_FOUND, "aegis_server.enroll", f"Owner user '{b.owner_username}' not found.", "Use a valid operator username.", status_code=404)
        owner_id = owner.id
    elif owner_id is None:
        admin_u = db.scalar(select(User).where(User.role == "admin").order_by(User.id))
        owner_id = admin_u.id if admin_u else None

    client_ip = b.ip_address or (request.client.host if request.client else None)
    now_dt = datetime.now(timezone.utc)
    key = new_api_key()
    if existing:
        existing.api_key_hash = hash_api_key(key)
        existing.hostname = b.hostname.strip()
        existing.machine_id = machine_key
        if b.name:
            existing.name = b.name.strip()
        if b.os_platform:
            existing.os_platform = b.os_platform
        if client_ip:
            existing.ip_address = client_ip
        if b.agent_service_status:
            existing.agent_service_status = b.agent_service_status
        if b.capabilities:
            existing.capabilities = b.capabilities
        if b.owner_username and owner_id is not None:
            existing.owner_id = owner_id
        existing.last_connected_at = now_dt
        db.commit()
        return {"node_id": existing.id, "api_key": key, "reused": True}

    nid = str(uuid.uuid4())
    db.add(
        Node(
            id=nid,
            name=(b.name or b.hostname).strip(),
            hostname=b.hostname.strip(),
            machine_id=machine_key,
            os_platform=b.os_platform,
            ip_address=client_ip,
            agent_service_status=b.agent_service_status,
            capabilities=b.capabilities,
            owner_id=owner_id,
            last_connected_at=now_dt,
            api_key_hash=hash_api_key(key),
        )
    )
    db.commit()
    return {"node_id": nid, "api_key": key, "reused": False}


@app.post("/api/v1/nodes", status_code=201)
def register_node(b: NodeIn, current: User = Depends(require_admin), db: Session = Depends(get_db)):
    key, nid = new_api_key(), str(uuid.uuid4())
    owner_id = b.owner_id if b.owner_id is not None else current.id
    if owner_id is not None and not db.get(User, owner_id):
        raise HTTPException(404, "Owner user not found")
    db.add(Node(id=nid, name=b.name.strip(), owner_id=owner_id, api_key_hash=hash_api_key(key)))
    db.commit()
    return {"node_id": nid, "api_key": key, "owner_id": owner_id, "note": "Store the key now; it cannot be retrieved later."}


@app.get("/api/v1/nodes")
def list_nodes(u: User = Depends(current_user), db: Session = Depends(get_db)):
    q = select(Node).order_by(Node.name)
    if u.role != "admin":
        q = q.where(Node.owner_id == u.id)
    nodes = db.scalars(q).all()

    out = []
    for n in nodes:
        pts = db.scalars(
            select(Telemetry.ema).where(Telemetry.node_id == n.id).order_by(Telemetry.ts_us.desc()).limit(16)
        ).all()[::-1]
        out.append(_node_out(n, sparkline=[round(float(x), 4) for x in pts if x is not None]))
    return out


@app.get("/api/v1/nodes/{node_id}")
def node_detail(node_id: str, u: User = Depends(current_user), db: Session = Depends(get_db)):
    n = require_node_access(db.get(Node, node_id), u)
    return {
        **_node_out(n),
        "explanation": n.explanation or {"top": [], "advisories": []},
        "params": {
            "tau": C.TAU,
            "k": C.WINDOW_K,
            "alpha": C.ALPHA,
            "warn_pw": C.WARN_PW,
            "crit_pw": C.CRIT_PW,
            "crit_ema": C.CRIT_EMA,
        },
    }


@app.patch("/api/v1/nodes/{node_id}")
def update_node(node_id: str, b: NodeUpdateIn, u: User = Depends(current_user), db: Session = Depends(get_db)):
    n = require_node_access(db.get(Node, node_id), u)
    if u.role != "admin" and n.owner_id != u.id:
        raise HTTPException(403, "Forbidden")
    name = b.name.strip()
    if not name:
        raise HTTPException(400, "Node name cannot be blank")
    n.name = name
    db.commit()
    return _node_out(n)


@app.delete("/api/v1/nodes/{node_id}", status_code=204)
def delete_node(node_id: str, u: User = Depends(require_admin), db: Session = Depends(get_db)):
    n = require_node_access(db.get(Node, node_id), u)
    db.query(Telemetry).filter(Telemetry.node_id == node_id).delete()
    db.query(Incident).filter(Incident.node_id == node_id).delete()
    db.delete(n)
    db.commit()
    reset_state(node_id)


@app.get("/api/v1/nodes/{node_id}/telemetry")
def node_telemetry(
    node_id: str,
    limit: int = Query(300, ge=1, le=5000),
    u: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    require_node_access(db.get(Node, node_id), u)
    rows = db.scalars(
        select(Telemetry).where(Telemetry.node_id == node_id).order_by(Telemetry.ts_us.desc()).limit(limit)
    ).all()[::-1]
    return [
        {
            "ts_us": r.ts_us,
            "score": r.score,
            "ema": r.ema,
            "pw": r.pw,
            "status": r.status,
            "drift_score": r.drift_score,
            "is_stable": r.is_stable,
            "metrics": r.metrics or {},
            "derived": r.derived or {},
        }
        for r in rows
    ]


@app.get("/api/v1/nodes/{node_id}/export.csv")
def export_node_telemetry_csv(
    node_id: str,
    limit: int = Query(1000, ge=1, le=10000),
    u: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    n = require_node_access(db.get(Node, node_id), u)
    rows = db.scalars(
        select(Telemetry).where(Telemetry.node_id == node_id).order_by(Telemetry.ts_us.desc()).limit(limit)
    ).all()[::-1]
    raw_keys = [
        "cpu_percent", "cpu_freq_mhz", "cpu_freq_ratio", "cpu_ctx_switches", "interrupts_per_s",
        "dpc_pct", "mem_percent", "mem_available_mb", "mem_rise_delta", "swap_percent", "swap_io_pps",
        "pgmajfault_ps", "cpu_temp", "fan_rpm", "vcore", "disk_read_mbps", "disk_write_mbps",
        "disk_latency_ms", "disk_queue", "smart_reallocated", "smart_pending", "sys_errors",
        "uptime_sec", "reboot_flag", "recent_boot_flag", "battery_percent", "on_ac",
    ]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["timestamp_utc", "node_id", "node_name", "score", "ema", "pw", "status", "is_stable"] + raw_keys + FEATURES)
    for r in rows:
        ts_str = datetime.fromtimestamp(r.ts_us / 1_000_000, tz=timezone.utc).isoformat()
        m = r.metrics or {}
        d = r.derived or {}
        row = [ts_str, node_id, n.name, round(r.score, 4), round(r.ema, 4), round(r.pw, 4), r.status, r.is_stable]
        row.extend(m.get(k, "") for k in raw_keys)
        row.extend(d.get(f, "") for f in FEATURES)
        writer.writerow(row)
    return Response(
        content=out.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=aegisnode_{node_id[:8]}_telemetry.csv"},
    )


@app.get("/api/v1/telemetry/stats")
def telemetry_stats(u: User = Depends(current_user), db: Session = Depends(get_db)):
    allowed = _accessible_node_ids(db, u)
    tel_filter = [] if allowed is None else [Telemetry.node_id.in_(allowed)]
    node_filter = [] if allowed is None else [Node.id.in_(allowed)]
    inc_filter = [] if allowed is None else [Incident.node_id.in_(allowed)]

    total_samples = db.scalar(select(func.count(Telemetry.id)).where(*tel_filter)) or 0
    total_nodes = db.scalar(select(func.count(Node.id)).where(*node_filter)) or 0
    total_incidents = db.scalar(select(func.count(Incident.id)).where(*inc_filter)) or 0
    normal_count = db.scalar(select(func.count(Telemetry.id)).where(*tel_filter, Telemetry.status == "Normal")) or 0
    warn_count = db.scalar(select(func.count(Telemetry.id)).where(*tel_filter, Telemetry.status == "Warning")) or 0
    crit_count = db.scalar(select(func.count(Telemetry.id)).where(*tel_filter, Telemetry.status == "Critical")) or 0
    earliest_us = db.scalar(select(func.min(Telemetry.ts_us)).where(*tel_filter))
    latest_us = db.scalar(select(func.max(Telemetry.ts_us)).where(*tel_filter))

    return {
        "total_samples": total_samples,
        "total_nodes": total_nodes,
        "total_incidents": total_incidents,
        "normal_samples": normal_count,
        "warning_samples": warn_count,
        "critical_samples": crit_count,
        "earliest_ts": datetime.fromtimestamp(earliest_us / 1_000_000, tz=timezone.utc).isoformat() if earliest_us else None,
        "latest_ts": datetime.fromtimestamp(latest_us / 1_000_000, tz=timezone.utc).isoformat() if latest_us else None,
        "threshold_tau": C.TAU,
        "window_k": C.WINDOW_K,
        "smoothing_alpha": C.ALPHA,
        "features_tracked": len(FEATURES),
    }


@app.get("/api/v1/telemetry/history")
def fleet_telemetry_history(
    node_id: str | None = None,
    status: str | None = None,
    limit: int = Query(50, ge=1, le=500),
    u: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    allowed = _accessible_node_ids(db, u)
    q = select(Telemetry).order_by(Telemetry.ts_us.desc())
    if allowed is not None:
        q = q.where(Telemetry.node_id.in_(allowed))
    if node_id and node_id != "all":
        require_node_access(db.get(Node, node_id), u)
        q = q.where(Telemetry.node_id == node_id)
    if status and status.lower() != "all":
        if status.lower() == "anomalous":
            q = q.where(Telemetry.status.in_(["Warning", "Critical"]))
        else:
            q = q.where(Telemetry.status == status)
    rows = db.scalars(q.limit(limit)).all()
    nodes = {n.id: n.name for n in db.scalars(select(Node)).all()}

    return [
        {
            "id": r.id,
            "node_id": r.node_id,
            "node_name": nodes.get(r.node_id, "Unknown"),
            "ts_us": r.ts_us,
            "score": round(r.score, 4),
            "ema": round(r.ema, 4),
            "pw": round(r.pw, 4),
            "status": r.status,
            "drift_score": r.drift_score,
            "derived": r.derived or {},
            "metrics": {
                "cpu_temp": (r.metrics or {}).get("cpu_temp"),
                "cpu_util": (r.metrics or {}).get("cpu_percent"),
                "disk_latency_ms": (r.metrics or {}).get("disk_latency_ms"),
                "disk_write_mbps": (r.metrics or {}).get("disk_write_mbps"),
                "disk_read_mbps": (r.metrics or {}).get("disk_read_mbps"),
                "disk_queue": (r.metrics or {}).get("disk_queue"),
                "ram_used_pct": (r.metrics or {}).get("mem_percent"),
                "fan_rpm": (r.metrics or {}).get("fan_rpm"),
                "smart_pending": (r.metrics or {}).get("smart_pending"),
            },
        }
        for r in rows
    ]


@app.get("/api/v1/incidents")
def list_incidents(limit: int = Query(50, ge=1, le=500), u: User = Depends(current_user), db: Session = Depends(get_db)):
    allowed = _accessible_node_ids(db, u)
    q = select(Incident).order_by(Incident.id.desc())
    if allowed is not None:
        q = q.where(Incident.node_id.in_(allowed))
    rows = db.scalars(q.limit(limit)).all()
    nodes = {n.id: n.name for n in db.scalars(select(Node)).all()}
    return [
        {
            "id": inc.id,
            "node_id": inc.node_id,
            "node_name": nodes.get(inc.node_id, "Unknown"),
            "severity": inc.severity,
            "status": inc.status,
            "score": round(inc.score or 0.0, 4),
            "ema": round(inc.ema or 0.0, 4),
            "pw": round(inc.pw or 0.0, 4),
            "primary_cause": inc.primary_cause,
            "explanation": inc.explanation,
            "started_at": inc.started_at.isoformat() if inc.started_at else None,
            "resolved_at": inc.resolved_at.isoformat() if inc.resolved_at else None,
        }
        for inc in rows
    ]


@app.get("/api/v1/incidents/export.csv")
def export_incidents_csv(u: User = Depends(current_user), db: Session = Depends(get_db)):
    allowed = _accessible_node_ids(db, u)
    q = select(Incident).order_by(Incident.id.desc())
    if allowed is not None:
        q = q.where(Incident.node_id.in_(allowed))
    rows = db.scalars(q).all()
    nodes = {n.id: n.name for n in db.scalars(select(Node)).all()}
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([
        "incident_id", "node_id", "node_name", "severity", "status",
        "score", "ema", "pw", "primary_cause", "started_at", "resolved_at", "maintenance_advisories"
    ])
    for inc in rows:
        advs = " | ".join(inc.explanation.get("advisories", [])) if inc.explanation else ""
        writer.writerow([
            inc.id, inc.node_id, nodes.get(inc.node_id, "Unknown"), inc.severity, inc.status,
            round(inc.score or 0.0, 4), round(inc.ema or 0.0, 4), round(inc.pw or 0.0, 4),
            inc.primary_cause or "multivariate",
            inc.started_at.isoformat() if inc.started_at else "",
            inc.resolved_at.isoformat() if inc.resolved_at else "",
            advs,
        ])
    return Response(
        content=out.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=aegisnode_incidents_audit.csv"},
    )


@app.get("/api/v1/system/config")
def system_config(_: User = Depends(current_user)):
    """Expose single-source-of-truth thresholds and feature schema to the UI."""
    return {
        "tau": C.TAU,
        "window_k": C.WINDOW_K,
        "alpha": C.ALPHA,
        "warn_pw": C.WARN_PW,
        "crit_pw": C.CRIT_PW,
        "crit_ema": C.CRIT_EMA,
        "min_window": C.MIN_WINDOW,
        "retention_days": C.RETENTION_DAYS,
        "features": FEATURES,
        "dev_seed": C.DEV_SEED,
    }


@app.get("/healthz")
def healthz(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ok"}
    except Exception as e:
        raise AegisError(
            DB_LOCKED_OR_DOWN,
            "aegis_server.db",
            f"Database health probe failed: {e}",
            "Verify AEGIS_DATABASE_URL and ensure SQLite/PostgreSQL is reachable.",
            status_code=503,
        )


@app.get("/api/v1/system/health")
def system_health(u: User = Depends(current_user), db: Session = Depends(get_db)):
    """Live database health, storage metrics, and retention cleanup status."""
    db_ok = True
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        db_ok = False

    allowed = _accessible_node_ids(db, u)
    tel_filter = [] if allowed is None else [Telemetry.node_id.in_(allowed)]
    node_filter = [] if allowed is None else [Node.id.in_(allowed)]
    inc_filter = [] if allowed is None else [Incident.node_id.in_(allowed)]

    return {
        "db_ok": db_ok,
        "db_backend": "sqlite" if C.DATABASE_URL.startswith("sqlite") else "postgresql",
        "db_size_bytes": db_size_bytes() if u.role == "admin" else None,
        "nodes_count": db.scalar(select(func.count(Node.id)).where(*node_filter)) or 0,
        "telemetry_rows": db.scalar(select(func.count(Telemetry.id)).where(*tel_filter)) or 0,
        "stable_rows": db.scalar(select(func.count(Telemetry.id)).where(*tel_filter, Telemetry.is_stable.is_(True))) or 0,
        "incidents_count": db.scalar(select(func.count(Incident.id)).where(*inc_filter)) or 0,
        "retention_days": C.RETENTION_DAYS,
        "cleanup": get_cleanup_status(),
    }


@app.get("/api/v1/system/server-status")
def server_status(request: Request, _: User = Depends(current_user)):
    """Expose central server runtime status, reachable Wi-Fi/LAN address, uptime, and OS service status."""
    reachable_url, lan_ip, port = resolve_reachable_server_url(request)
    svc = probe_os_service()
    return {
        "server_status": "Running",
        "server_lan_ip": lan_ip,
        "server_port": port,
        "reachable_url": reachable_url,
        "os_service": svc,
        "process_mode": "service" if svc.get("state") == "running" else "foreground",
        "uptime_sec": round(max(0.0, time.time() - _SERVER_STARTED_AT), 1),
    }


@app.get("/api/v1/agent/bundle.zip")
def download_agent_bundle(
    request: Request,
    ttl_minutes: int = Query(30, ge=5, le=1440),
    max_uses: int = Query(25, ge=1, le=100),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Build and download a ready-to-install Agent ZIP pre-configured with LAN URL and short-lived enrollment token."""
    reachable_url, _, _ = resolve_reachable_server_url(request)
    enroll_token = create_enrollment_token(db, admin.id, ttl_minutes=ttl_minutes, max_uses=max_uses)
    zip_bytes = build_agent_bundle_zip(reachable_url, enroll_token)
    log.info(
        "Admin %s generated agent deployment bundle for %s (ttl=%dm, max_uses=%d)",
        admin.username,
        reachable_url,
        ttl_minutes,
        max_uses,
        extra={"user_id": admin.id},
    )
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=aegisnode_agent_bundle.zip"},
    )


@app.post("/api/v1/system/prune")
def trigger_prune(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    return prune_expired(db)


class AlertTestIn(BaseModel):
    webhook_url: str | None = None


@app.post("/api/v1/system/alert-test")
def test_alert_webhook(b: AlertTestIn, _: User = Depends(require_admin)):
    target = b.webhook_url or C.ALERT_WEBHOOK_URL
    if not target:
        raise HTTPException(400, "No webhook URL provided or configured in AEGIS_ALERT_WEBHOOK_URL")
    safe_url = validate_webhook_url(target)
    try:
        res = requests.post(
            safe_url,
            json={
                "source": "AegisNode Alerting Engine",
                "event": "WEBHOOK_VERIFICATION_TEST",
                "message": "AegisNode incident notification system test successful.",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
            timeout=6,
        )
        return {"status": "delivered", "http_code": res.status_code}
    except Exception as e:
        return {"status": "failed", "error": str(e)}


def _ingest(
    node: Node,
    records: list[Record],
    db: Session,
    diag: dict[str, Any] | None = None,
    client_ip: str | None = None,
) -> dict:
    if diag is None and records and records[-1].diag:
        diag = records[-1].diag
    if diag is not None:
        node.last_diag = diag
        if diag.get("ip_address"):
            node.ip_address = str(diag["ip_address"])[:64]
        if diag.get("agent_service_status"):
            node.agent_service_status = str(diag["agent_service_status"])[:32]
    if client_ip and not node.ip_address:
        node.ip_address = client_ip
    node.last_connected_at = datetime.now(timezone.utc)
    res = process(db, node, records)
    if res["accepted"]:
        log.info(
            "Telemetry batch ingested",
            extra={"node_id": node.id, "rid": records[-1].rid, "status": res["status"]},
        )
        anyio.from_thread.run(
            hub.broadcast,
            {
                "type": "update",
                "node_id": node.id,
                "name": node.name,
                "status": res["status"],
                "pw": res["pw"],
                "ema": res["ema"],
                "score": res["score"],
                "ip_address": node.ip_address,
                "agent_service_status": node.agent_service_status,
                "last_connected_at": node.last_connected_at.isoformat() if node.last_connected_at else None,
                "last_diag": node.last_diag,
                "ts": time.time(),
            },
            node.owner_id,
        )
    return res


@app.post("/api/v1/telemetry/ingest")
def ingest(r: Record, request: Request, node: Node = Depends(node_auth), db: Session = Depends(get_db)):
    return _ingest(node, [r], db, diag=r.diag, client_ip=request.client.host if request.client else None)


@app.post("/api/v1/telemetry/batch")
def batch(b: BatchIn, request: Request, node: Node = Depends(node_auth), db: Session = Depends(get_db)):
    return _ingest(node, b.records, db, diag=b.diag, client_ip=request.client.host if request.client else None)


@app.post("/api/v1/model/retrain")
def retrain(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Re-fit the Isolation Forest only on verified stable, low-drift Normal telemetry."""
    rows = db.scalars(
        select(Telemetry)
        .where(Telemetry.status == "Normal", Telemetry.is_stable.is_(True))
        .order_by(Telemetry.id.desc())
        .limit(50000)
    ).all()
    if len(rows) < 500:
        raise AegisError(
            MODEL_RETRAIN_SKIPPED,
            "aegis_server.ml",
            f"Retraining skipped: need >= 500 stable Normal samples, have {len(rows)}.",
            "Collect more stable Normal telemetry before triggering manual retraining.",
            status_code=409,
        )
    raw = _extract_retrain_matrix(rows)
    ok = ml.fit(raw, validate=True)
    if not ok:
        raise AegisError(
            MODEL_RETRAIN_SKIPPED,
            "aegis_server.ml",
            "Candidate model failed fault-detection / false-positive validation gate; keeping active weights.",
            "Inspect recent stable samples for subtle drift or poisoned telemetry before retraining.",
            status_code=422,
        )
    return {"trained_on": len(rows), "validated": True}


@app.websocket("/ws/dashboard")
async def ws_dashboard(ws: WebSocket, ticket: str = Query(...)):
    try:
        uid = consume_ws_ticket(ticket)
    except (HTTPException, AegisError):
        await ws.close(code=4401)
        return
    with SessionLocal() as db:
        u = db.get(User, uid)
        if not u or not u.is_active:
            await ws.close(code=4401)
            return
        role = u.role
    await ws.accept()
    hub.clients[ws] = (uid, role)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        hub.clients.pop(ws, None)


STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(str(STATIC_DIR / "index.html"))
