"""
Automated database backup script for AegisNode 2.0.
Supports:
  - SQLite: Safe online snapshot via sqlite3.Connection.backup()
  - PostgreSQL: Compressed custom-format dump via pg_dump (-Fc)
Automatically rotates older backups keeping the newest N files.
"""
import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import subprocess
from urllib.parse import urlparse


def _sqlite_path(db_url: str) -> Path:
    if db_url.startswith("sqlite:///"):
        return Path(db_url.replace("sqlite:///", "", 1))
    return Path(db_url)


def backup_sqlite(db_path: Path, out_dir: Path) -> Path:
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = out_dir / f"aegis_sqlite_{ts}.db"
    src_conn = sqlite3.connect(str(db_path))
    dst_conn = sqlite3.connect(str(dest))
    try:
        with dst_conn:
            src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    return dest


def backup_postgres(db_url: str, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = out_dir / f"aegis_pg_{ts}.dump"
    # Normalize SQLAlchemy driver prefix (postgresql+psycopg2:// -> postgresql://)
    pg_url = db_url.replace("postgresql+psycopg2://", "postgresql://", 1)
    parsed = urlparse(pg_url)
    if parsed.scheme not in ("postgresql", "postgres"):
        raise ValueError(f"Unsupported PostgreSQL URL: {db_url}")
    subprocess.run(["pg_dump", "-Fc", "-f", str(dest), pg_url], check=True)
    return dest


def rotate_backups(out_dir: Path, prefix: str, keep: int) -> list[Path]:
    files = sorted(out_dir.glob(f"{prefix}*"), key=lambda p: p.stat().st_mtime, reverse=True)
    removed = []
    for old in files[keep:]:
        old.unlink(missing_ok=True)
        removed.append(old)
    return removed


def run_backup(db_url: str, out_dir: str | Path, keep: int = 14) -> dict:
    out = Path(out_dir)
    if db_url.startswith("postgresql"):
        created = backup_postgres(db_url, out)
        prefix = "aegis_pg_"
    else:
        created = backup_sqlite(_sqlite_path(db_url), out)
        prefix = "aegis_sqlite_"
    removed = rotate_backups(out, prefix, keep)
    return {"backup_file": str(created), "pruned_old_backups": [str(r) for r in removed]}


def main():
    p = argparse.ArgumentParser(description="AegisNode 2.0 Automated DB Backup")
    p.add_argument(
        "--database-url",
        default=os.getenv("AEGIS_DATABASE_URL", "sqlite:///aegis_server/aegis.db"),
        help="SQLAlchemy database URL (sqlite:///... or postgresql+psycopg2://...)",
    )
    p.add_argument("--out-dir", default="backups", help="Directory to store rotated backups")
    p.add_argument("--keep", type=int, default=14, help="Number of recent backups to retain")
    args = p.parse_args()

    res = run_backup(args.database_url, args.out_dir, keep=args.keep)
    print(f"Backup created: {res['backup_file']} (pruned {len(res['pruned_old_backups'])} old backups)")


if __name__ == "__main__":
    main()
