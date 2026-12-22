import importlib
import json
import logging
import os
import sqlite3
import sys
import time
from pathlib import Path
import pytest
from sqlalchemy import text

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))


def test_production_config_validation_enforces_secrets(monkeypatch):
    from app import config

    def _reload_with(overrides: dict):
        for k, v in overrides.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, v)
        return importlib.reload(config)

    try:
        with pytest.raises(RuntimeError, match="AEGIS_SECRET_KEY"):
            _reload_with({"AEGIS_ENV": "production", "AEGIS_SECRET_KEY": None, "AEGIS_ENROLL_KEY": "valid-enroll-key-1234", "AEGIS_DEV_SEED": "false"})

        with pytest.raises(RuntimeError, match="32"):
            _reload_with({"AEGIS_ENV": "production", "AEGIS_SECRET_KEY": "short-key", "AEGIS_ENROLL_KEY": "valid-enroll-key-1234", "AEGIS_DEV_SEED": "false"})

        with pytest.raises(RuntimeError, match="AEGIS_ENROLL_KEY"):
            _reload_with({"AEGIS_ENV": "production", "AEGIS_SECRET_KEY": "x" * 48, "AEGIS_ENROLL_KEY": "replace-with-key", "AEGIS_DEV_SEED": "false"})

        with pytest.raises(RuntimeError, match="AEGIS_DEV_SEED"):
            _reload_with({"AEGIS_ENV": "production", "AEGIS_SECRET_KEY": "x" * 48, "AEGIS_ENROLL_KEY": "valid-enroll-key-1234", "AEGIS_DEV_SEED": "true"})

        cfg = _reload_with({"AEGIS_ENV": "production", "AEGIS_SECRET_KEY": "aB9" * 16, "AEGIS_ENROLL_KEY": "prod-enroll-key-987654", "AEGIS_DEV_SEED": "false"})
        assert cfg.IS_PROD is True
        assert cfg.LOG_FORMAT == "json"
    finally:
        monkeypatch.setenv("AEGIS_ENV", "development")
        monkeypatch.setenv("AEGIS_SECRET_KEY", "test-secret-key-for-pytest-only-1234567890")
        monkeypatch.setenv("AEGIS_ENROLL_KEY", "test-enroll-key-xyz")
        monkeypatch.setenv("AEGIS_DEV_SEED", "false")
        importlib.reload(config)


def test_json_log_formatter_includes_context_fields():
    from app.logging_setup import JsonLogFormatter

    fmt = JsonLogFormatter()
    rec = logging.LogRecord(
        name="aegis",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="Telemetry batch ingested",
        args=(),
        exc_info=None,
    )
    rec.node_id = "node-123"
    rec.rid = "rid-abc"
    rec.client_ip = "10.0.0.5"
    parsed = json.loads(fmt.format(rec))
    assert parsed["level"] == "INFO"
    assert parsed["logger"] == "aegis"
    assert parsed["message"] == "Telemetry batch ingested"
    assert parsed["node_id"] == "node-123"
    assert parsed["rid"] == "rid-abc"
    assert parsed["client_ip"] == "10.0.0.5"


def test_sqlite_busy_timeout_and_wal_pragmas(client):
    from app.db import engine

    with engine.connect() as conn:
        busy = conn.execute(text("PRAGMA busy_timeout")).scalar()
        mode = conn.execute(text("PRAGMA journal_mode")).scalar()
        assert int(busy) == 5000
        assert str(mode).lower() == "wal"


def test_sqlite_backup_and_rotation(tmp_path):
    from scripts.backup_db import run_backup

    src_db = tmp_path / "sample.db"
    conn = sqlite3.connect(str(src_db))
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO items (name) VALUES ('ok')")
    conn.commit()
    conn.close()

    bdir = tmp_path / "backups"
    # Pre-seed 2 older dummy backups so keep=2 prunes the oldest
    bdir.mkdir()
    old1 = bdir / "aegis_sqlite_20200101T000000Z.db"
    old2 = bdir / "aegis_sqlite_20200102T000000Z.db"
    old1.write_text("old1")
    old2.write_text("old2")
    os.utime(old1, (time.time() - 200, time.time() - 200))
    os.utime(old2, (time.time() - 100, time.time() - 100))

    res = run_backup(f"sqlite:///{src_db}", bdir, keep=2)
    assert Path(res["backup_file"]).exists()
    assert str(old1) in res["pruned_old_backups"]

    # Verify backed-up SQLite snapshot actually contains the table & row
    check = sqlite3.connect(res["backup_file"])
    row = check.execute("SELECT name FROM items").fetchone()
    check.close()
    assert row == ("ok",)
