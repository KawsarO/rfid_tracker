# database.py — SQLite schema, connections and small shared write helpers
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from config import DATABASE_PATH

# Serialises writes across reader threads and API calls. RLock so a helper that
# takes the lock (log_event) can never deadlock a caller that already holds it.
DB_LOCK = threading.RLock()
DB_FILE = DATABASE_PATH  # tests point this at a temp file

SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    epc           TEXT PRIMARY KEY,
    asset_name    TEXT,
    part_number   TEXT,
    owner         TEXT,
    lot_number    TEXT,
    description   TEXT,
    barcode       TEXT,
    status        TEXT DEFAULT 'checked_in',
    custodian     TEXT,
    registered_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS readers (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    ip_address   TEXT NOT NULL,
    zone         TEXT NOT NULL,
    active       INTEGER DEFAULT 1,
    last_seen    TEXT,
    added_at     TEXT DEFAULT (datetime('now'))
);

-- Every raw tag read. Pruned after READ_RETENTION_DAYS.
CREATE TABLE IF NOT EXISTS tag_reads (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    epc        TEXT NOT NULL,
    reader_id  TEXT NOT NULL,
    rssi_dbm   REAL,
    antenna    TEXT,
    read_count INTEGER,
    timestamp  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tr_epc       ON tag_reads(epc);
CREATE INDEX IF NOT EXISTS idx_tr_reader    ON tag_reads(reader_id);
CREATE INDEX IF NOT EXISTS idx_tr_timestamp ON tag_reads(timestamp);

-- Latest known location per tag; x, y are map coordinates, zone_since gives dwell time.
CREATE TABLE IF NOT EXISTS current_locations (
    epc          TEXT PRIMARY KEY,
    reader_id    TEXT,
    zone         TEXT,
    rssi_dbm     REAL,
    distance_est TEXT,
    x            INTEGER DEFAULT 0,
    y            INTEGER DEFAULT 0,
    first_seen   TEXT,
    last_seen    TEXT,
    zone_since   TEXT,
    read_count   INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS location_history (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    epc       TEXT NOT NULL,
    from_zone TEXT,
    to_zone   TEXT,
    reader_id TEXT,
    rssi_dbm  REAL,
    timestamp TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lh_epc ON location_history(epc);
CREATE INDEX IF NOT EXISTS idx_lh_ts  ON location_history(timestamp);

CREATE TABLE IF NOT EXISTS tag_metadata (
    epc          TEXT PRIMARY KEY,
    user_memory  TEXT,
    last_written TEXT
);

-- Gate passes, alerts, scans, check-in/out and prints: one feed.
CREATE TABLE IF NOT EXISTS activity (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    kind      TEXT NOT NULL,
    epc       TEXT,
    barcode   TEXT,
    gate_id   TEXT,
    zone      TEXT,
    source    TEXT,
    actor     TEXT,
    detail    TEXT,
    timestamp TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_act_ts ON activity(timestamp);

CREATE TABLE IF NOT EXISTS system_events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    level     TEXT NOT NULL,
    source    TEXT,
    message   TEXT NOT NULL,
    timestamp TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_se_ts ON system_events(timestamp);
"""

# Columns added after the first release, for databases created by older versions.
_MIGRATIONS = [
    ("current_locations", "x", "INTEGER DEFAULT 0"),
    ("current_locations", "y", "INTEGER DEFAULT 0"),
    ("current_locations", "zone_since", "TEXT"),
    ("assets", "barcode", "TEXT"),
    ("assets", "status", "TEXT DEFAULT 'checked_in'"),
    ("assets", "custodian", "TEXT"),
]


def now_iso() -> str:
    """UTC timestamp; every stored time uses this so string comparison stays correct."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def iso_ago(**delta) -> str:
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat(timespec="seconds")


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def init_db():
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    with DB_LOCK:
        conn = get_conn()
        try:
            conn.executescript(SCHEMA)
            existing = {}
            for table, column, col_def in _MIGRATIONS:
                if table not in existing:
                    existing[table] = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
                if column not in existing[table]:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_assets_barcode ON assets(barcode)")
            conn.commit()
        finally:
            conn.close()


def log_event(level: str, source: str, message: str):
    """Write to system_events. Never raises: a failed log must not crash a worker."""
    try:
        with DB_LOCK:
            conn = get_conn()
            try:
                conn.execute(
                    "INSERT INTO system_events (level, source, message, timestamp) VALUES (?,?,?,?)",
                    (level, source, message, now_iso()),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception as e:
        print(f"[log_event failed] {level} {source}: {message} ({e})")


def record_activity(conn, kind: str, **fields) -> dict:
    """Insert one activity row on the caller's connection (caller commits) and return it."""
    row = {
        "kind": kind,
        "epc": fields.get("epc"),
        "barcode": fields.get("barcode"),
        "gate_id": fields.get("gate_id"),
        "zone": fields.get("zone"),
        "source": fields.get("source"),
        "actor": fields.get("actor"),
        "detail": fields.get("detail"),
        "timestamp": fields.get("timestamp") or now_iso(),
    }
    cur = conn.execute(
        f"INSERT INTO activity ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
        tuple(row.values()),
    )
    return {"id": cur.lastrowid, **row}


def purge_old_reads(days: int) -> int:
    """Delete raw tag reads older than `days`. Zone history and activity are kept."""
    with DB_LOCK:
        conn = get_conn()
        try:
            n = conn.execute("DELETE FROM tag_reads WHERE timestamp < ?", (iso_ago(days=days),)).rowcount
            conn.commit()
            return n
        finally:
            conn.close()


if __name__ == "__main__":
    init_db()
    print(f"Database ready: {DB_FILE}")
