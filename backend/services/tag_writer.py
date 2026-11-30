# tag_writer.py — Encode / read a tag's USER memory through the right reader.
#
# Reader choice: the reader the caller names, else the reader that last saw
# the tag, else the first enabled reader. Input is validated by the API models.

from config import enabled, find
from database import DB_LOCK, get_conn, log_event, now_iso
from services.readers import get_client


def resolve_reader(epc: str, reader_id: str = None) -> dict:
    if reader_id:
        reader = find("readers", reader_id)
        if not reader or not reader.get("enabled", True):
            raise LookupError(f"reader '{reader_id}' is not configured or disabled")
        return reader

    conn = get_conn()
    try:
        row = conn.execute("SELECT reader_id FROM current_locations WHERE epc=?", (epc,)).fetchone()
    finally:
        conn.close()
    if row:
        reader = find("readers", row["reader_id"])
        if reader and reader.get("enabled", True):
            return reader

    readers = enabled("readers")
    if not readers:
        raise LookupError("no enabled readers configured")
    return readers[0]


def write_user_memory(data_str: str, epc: str, reader_id: str = None) -> dict:
    reader = resolve_reader(epc, reader_id)
    try:
        result = get_client(reader).write_user_memory(epc, data_str.encode("ascii"))
    except Exception as e:
        log_event("ERROR", "tag_writer", f"write to {epc} via {reader['id']} failed: {e}")
        return {"success": False, "error": str(e), "reader_id": reader["id"]}

    if result.get("success"):
        with DB_LOCK:
            conn = get_conn()
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO tag_metadata (epc, user_memory, last_written) VALUES (?,?,?)",
                    (epc, data_str, now_iso()),
                )
                conn.commit()
            finally:
                conn.close()
    return {**result, "reader_id": reader["id"]}


def read_user_memory(length: int, epc: str, reader_id: str = None) -> dict:
    reader = resolve_reader(epc, reader_id)
    try:
        raw = get_client(reader).read_user_memory(epc, length)
    except Exception as e:
        log_event("ERROR", "tag_writer", f"read from {epc} via {reader['id']} failed: {e}")
        return {"success": False, "error": str(e), "reader_id": reader["id"]}
    return {
        "success": True,
        "data": list(raw),
        "text": raw.decode("ascii", "ignore").rstrip("\x00"),
        "reader_id": reader["id"],
    }
