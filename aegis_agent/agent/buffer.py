"""Disk-backed store-and-forward queue (SQLite, WAL). Every record is persisted before any send attempt."""
import json, sqlite3, threading


class Buffer:
    def __init__(self, path: str, max_rows: int = 500_000):
        self.max_rows = max_rows
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS buffer(
            rid TEXT PRIMARY KEY, device_uuid TEXT NOT NULL, ts_us INTEGER NOT NULL, payload TEXT NOT NULL)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS ix_buffer_ts ON buffer(ts_us)")

    def add(self, device_uuid: str, rec: dict):
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO buffer VALUES (?,?,?,?)",
                            (rec["rid"], device_uuid, rec["ts_us"], json.dumps(rec)))
            n = self.db.execute("SELECT COUNT(*) FROM buffer").fetchone()[0]
            if n > self.max_rows:  # drop oldest
                self.db.execute("DELETE FROM buffer WHERE rid IN (SELECT rid FROM buffer ORDER BY ts_us LIMIT ?)",
                                (n - self.max_rows,))

    def peek(self, n: int, device_uuid: str) -> list[dict]:
        with self._lock:
            rows = self.db.execute(
                "SELECT payload FROM buffer WHERE device_uuid=? ORDER BY ts_us LIMIT ?",
                (device_uuid, n)
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def delete(self, rids: list[str], device_uuid: str):
        with self._lock:
            self.db.executemany(
                "DELETE FROM buffer WHERE rid=? AND device_uuid=?",
                [(rid, device_uuid) for rid in rids]
            )

    def count(self) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM buffer").fetchone()[0]
