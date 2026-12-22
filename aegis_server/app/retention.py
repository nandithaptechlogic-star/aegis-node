from datetime import datetime, timedelta, timezone
import logging
import threading
import time
from sqlalchemy import delete
from sqlalchemy.orm import Session

from . import config as C
from .models import RefreshToken, Telemetry

log = logging.getLogger("aegis.retention")

_STATUS_LOCK = threading.Lock()
_STATUS = {
    "last_cleanup_at": None,
    "last_cleanup_status": "never_run",
    "last_rows_pruned": 0,
    "total_rows_pruned": 0,
    "last_error": None,
}


def get_cleanup_status() -> dict:
    with _STATUS_LOCK:
        return dict(_STATUS)


def prune_expired(db: Session, retention_days: int | None = None) -> dict:
    """Delete telemetry and expired refresh tokens older than retention_days."""
    days = C.RETENTION_DAYS if retention_days is None else retention_days
    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=days)
    cutoff_us = int((time.time() - days * 86400) * 1_000_000)

    try:
        res_tel = db.execute(delete(Telemetry).where(Telemetry.ts_us < cutoff_us))
        res_tok = db.execute(delete(RefreshToken).where(RefreshToken.expires_at < cutoff_dt))
        db.commit()
        pruned_tel = int(res_tel.rowcount or 0)
        pruned_tok = int(res_tok.rowcount or 0)
        now_iso = datetime.now(timezone.utc).isoformat()
        with _STATUS_LOCK:
            _STATUS["last_cleanup_at"] = now_iso
            _STATUS["last_cleanup_status"] = "ok"
            _STATUS["last_rows_pruned"] = pruned_tel
            _STATUS["total_rows_pruned"] += pruned_tel
            _STATUS["last_error"] = None
        if pruned_tel or pruned_tok:
            log.info("Retention cleanup pruned %d telemetry rows and %d expired refresh tokens", pruned_tel, pruned_tok)
        return {"status": "ok", "telemetry_pruned": pruned_tel, "tokens_pruned": pruned_tok, "last_cleanup_at": now_iso}
    except Exception as e:
        db.rollback()
        with _STATUS_LOCK:
            _STATUS["last_cleanup_at"] = datetime.now(timezone.utc).isoformat()
            _STATUS["last_cleanup_status"] = "error"
            _STATUS["last_error"] = str(e)
        log.warning("Retention cleanup failed: %s", e)
        return {"status": "error", "error": str(e)}
