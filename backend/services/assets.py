# assets.py — Asset lookup (by EPC or barcode), check-in / check-out and barcode scans.

from database import DB_LOCK, get_conn, record_activity
from services import events

CUSTODY_ACTIONS = {"check_in": "checked_in", "check_out": "checked_out"}
SCAN_ACTIONS = {"lookup", *CUSTODY_ACTIONS}


def find_asset(conn, code: str):
    """Match a scanned/typed code against barcodes first, then EPCs."""
    code = code.strip()
    row = conn.execute("SELECT * FROM assets WHERE barcode=?", (code,)).fetchone()
    if row is None:
        row = conn.execute("SELECT * FROM assets WHERE epc=?", (code.upper(),)).fetchone()
    return dict(row) if row else None


def lookup(code: str):
    """Asset plus its current location, or None."""
    conn = get_conn()
    try:
        asset = find_asset(conn, code)
        if not asset:
            return None
        loc = conn.execute("SELECT * FROM current_locations WHERE epc=?", (asset["epc"],)).fetchone()
        return {**asset, "location": dict(loc) if loc else None}
    finally:
        conn.close()


def set_custody(code: str, action: str, actor: str = None, note: str = None, source: str = "api") -> dict:
    """check_in / check_out an asset. Raises LookupError for unknown codes."""
    status = CUSTODY_ACTIONS[action]
    with DB_LOCK:
        conn = get_conn()
        try:
            asset = find_asset(conn, code)
            if not asset:
                raise LookupError(f"no asset with barcode or EPC '{code}'")
            custodian = actor if action == "check_out" else None
            conn.execute("UPDATE assets SET status=?, custodian=? WHERE epc=?", (status, custodian, asset["epc"]))
            act = record_activity(conn, action, epc=asset["epc"], barcode=asset["barcode"],
                                  source=source, actor=actor, detail=note)
            conn.commit()
        finally:
            conn.close()
    events.publish({"type": "activity", "data": [act]})
    return {"asset": {**asset, "status": status, "custodian": custodian}, "activity": act}


def handle_scan(code: str, action: str = "lookup", source: str = "scanner", actor: str = None) -> dict:
    """One barcode/QR scan from any source (dashboard box, HTTP webhook, serial scanner)."""
    if action not in SCAN_ACTIONS:
        raise ValueError(f"action must be one of {sorted(SCAN_ACTIONS)}")
    if action in CUSTODY_ACTIONS:
        result = set_custody(code, action, actor=actor, source=source)
        return {"found": True, "code": code, "action": action, **result}

    with DB_LOCK:
        conn = get_conn()
        try:
            asset = find_asset(conn, code)
            act = record_activity(conn, "scan", epc=asset["epc"] if asset else None, barcode=code,
                                  source=source, actor=actor, detail="found" if asset else "unknown code")
            conn.commit()
        finally:
            conn.close()
    events.publish({"type": "activity", "data": [act]})
    return {"found": bool(asset), "code": code, "action": action,
            "asset": lookup(code) if asset else None, "activity": act}
