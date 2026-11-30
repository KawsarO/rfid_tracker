# reader_service.py — Background workers: poll readers (and serial scanners), store, broadcast.
#
# One thread per enabled reader. All threads share one threading.Event; setting
# it stops every loop within one poll interval (stop.wait() replaces sleep()).
# Failures back off exponentially (1, 2, 4 ... MAX_BACKOFF_SECONDS).

import threading

from config import MAX_BACKOFF_SECONDS, enabled
from database import DB_LOCK, get_conn, log_event, now_iso
from services import events
from services.gates import process_gate_read
from services.location_engine import update_location
from services.readers import get_client


def store_reads(tags: list, reader: dict, timestamp: str) -> tuple:
    """Persist one batch in a single transaction, then broadcast. Returns (enriched_reads, activity)."""
    enriched, activity, error = [], [], None

    with DB_LOCK:
        conn = get_conn()
        try:
            for tag in tags:
                conn.execute(
                    "INSERT INTO tag_reads (epc, reader_id, rssi_dbm, antenna, read_count, timestamp) VALUES (?,?,?,?,?,?)",
                    (tag["epc"], reader["id"], tag["rssi_dbm"], tag["antenna"], tag["read_count"], timestamp),
                )
                loc = update_location(conn, tag["epc"], reader, tag["antenna"], tag["rssi_dbm"], timestamp)
                activity += process_gate_read(conn, tag["epc"], reader["id"], tag["antenna"], timestamp)
                enriched.append({
                    **tag,
                    "reader_id": reader["id"],
                    "reader_name": reader["name"],
                    "zone": loc["zone"],
                    "zone_since": loc["zone_since"],
                    "distance": loc["distance"],
                    "x": loc["x"],
                    "y": loc["y"],
                    "timestamp": timestamp,
                })
            conn.commit()
        except Exception as e:
            conn.rollback()
            error = e
        finally:
            conn.close()

    # Log outside the lock section so logging never waits on our own transaction.
    if error:
        log_event("ERROR", reader["name"], f"DB transaction rolled back: {error}")
        raise error

    if enriched:
        events.publish({"type": "tag_reads", "data": enriched})
    if activity:
        events.publish({"type": "activity", "data": activity})
    return enriched, activity


def _heartbeat(reader_id: str, timestamp: str) -> None:
    with DB_LOCK:
        conn = get_conn()
        try:
            conn.execute("UPDATE readers SET last_seen=? WHERE id=?", (timestamp, reader_id))
            conn.commit()
        finally:
            conn.close()


def poll_reader(reader: dict, client, stop: threading.Event) -> None:
    backoff = 1
    while not stop.is_set():
        try:
            tags = client.read_tags()
            ts = now_iso()
            if tags:
                store_reads(tags, reader, ts)
            _heartbeat(reader["id"], ts)
            backoff = 1
            delay = reader["poll_interval"]
        except Exception as e:
            log_event("ERROR", reader["name"], f"{type(e).__name__}: {e} (retry in {backoff}s)")
            delay = backoff
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
        stop.wait(delay)


def register_readers() -> None:
    """Mirror the configured readers into the readers table (disabled ones become inactive)."""
    from config import FACILITY
    with DB_LOCK:
        conn = get_conn()
        try:
            conn.execute("UPDATE readers SET active=0")
            for r in FACILITY["readers"]:
                conn.execute(
                    """
                    INSERT INTO readers (id, name, ip_address, zone, active) VALUES (?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET name=excluded.name, ip_address=excluded.ip_address,
                                                  zone=excluded.zone, active=excluded.active
                    """,
                    (r["id"], r["name"], r.get("host") or r["type"], r["zone"], int(r.get("enabled", True))),
                )
            conn.commit()
        finally:
            conn.close()


def start_workers(stop: threading.Event) -> list:
    """Start one thread per enabled reader and serial scanner. Returns the threads."""
    from services.scanner import serial_listener

    threads = []
    for reader in enabled("readers"):
        t = threading.Thread(target=poll_reader, args=(reader, get_client(reader), stop),
                             name=f"reader-{reader['id']}", daemon=True)
        t.start()
        threads.append(t)
    for scanner in enabled("scanners"):
        if scanner["type"] == "serial":
            t = threading.Thread(target=serial_listener, args=(scanner, stop),
                                 name=f"scanner-{scanner['id']}", daemon=True)
            t.start()
            threads.append(t)
    log_event("INFO", "workers", f"started {len(threads)} worker thread(s)")
    return threads


def stop_workers(stop: threading.Event, threads: list, timeout: float = 5.0) -> None:
    stop.set()
    for t in threads:
        t.join(timeout)
