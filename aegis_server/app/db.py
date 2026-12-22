import os
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from . import config

_sqlite = config.DATABASE_URL.startswith("sqlite")
_postgres = config.DATABASE_URL.startswith("postgresql")

if _sqlite:
    engine = create_engine(
        config.DATABASE_URL,
        pool_pre_ping=True,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _pragmas(conn, _):
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()
elif _postgres:
    engine = create_engine(
        config.DATABASE_URL,
        pool_pre_ping=True,
        pool_size=config.DB_POOL_SIZE,
        max_overflow=config.DB_MAX_OVERFLOW,
        pool_timeout=config.DB_POOL_TIMEOUT,
        pool_recycle=config.DB_POOL_RECYCLE,
        connect_args={"connect_timeout": 10},
    )
else:
    engine = create_engine(config.DATABASE_URL, pool_pre_ping=True)

SessionLocal = sessionmaker(engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def ensure_schema():
    """Create tables and safely backfill new columns on upgraded databases."""
    Base.metadata.create_all(engine)
    insp = inspect(engine)
    existing_nodes = {c["name"] for c in insp.get_columns("nodes")} if insp.has_table("nodes") else set()
    existing_tel = {c["name"] for c in insp.get_columns("telemetry")} if insp.has_table("telemetry") else set()

    alters = []
    node_cols = {
        "hostname": "VARCHAR(128)",
        "machine_id": "VARCHAR(128)",
        "os_platform": "VARCHAR(32)",
        "ip_address": "VARCHAR(64)",
        "agent_service_status": "VARCHAR(32)",
        "capabilities": "JSON",
        "owner_id": "INTEGER",
        "last_connected_at": "TIMESTAMP",
        "last_diag": "JSON",
    }
    for col, ddl in node_cols.items():
        if existing_nodes and col not in existing_nodes:
            alters.append(f"ALTER TABLE nodes ADD COLUMN {col} {ddl}")

    tel_cols = {
        "derived": "JSON",
        "drift_score": "FLOAT",
        "is_stable": "BOOLEAN DEFAULT 1" if _sqlite else "BOOLEAN DEFAULT TRUE",
    }
    for col, ddl in tel_cols.items():
        if existing_tel and col not in existing_tel:
            alters.append(f"ALTER TABLE telemetry ADD COLUMN {col} {ddl}")

    if alters:
        with engine.begin() as conn:
            for stmt in alters:
                conn.execute(text(stmt))


def db_size_bytes() -> int | None:
    if config.DATABASE_URL.startswith("sqlite:///"):
        path = config.DATABASE_URL.replace("sqlite:///", "", 1)
        if path != ":memory:" and os.path.exists(path):
            total = os.path.getsize(path)
            for suffix in ("-wal", "-shm"):
                if os.path.exists(path + suffix):
                    total += os.path.getsize(path + suffix)
            return total
        return None
    try:
        with engine.connect() as conn:
            return int(conn.execute(text("SELECT pg_database_size(current_database())")).scalar() or 0)
    except Exception:
        return None


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
