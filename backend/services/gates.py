# gates.py — Gate / checkpoint events.
#
# A gate is a reader (optionally one antenna of it) placed at a doorway. Any read
# at that reader is a pass through the gate, logged to the activity feed as
# gate_in, gate_out or gate_pass. A tag sitting in the read field is only logged
# once per GATE_DEBOUNCE_SECONDS.
#
# "alert_unless_checked_out": true raises a gate_alert when an asset passes
# without being checked out first (or the tag is not registered at all).

import time

import config
from config import FACILITY
from database import record_activity

# shortcut: debounce memory is per process and resets on restart; fine for one server instance
_last_pass = {}


def gates_for(reader_id: str, antenna: str) -> list:
    return [
        g for g in FACILITY["gates"]
        if g.get("enabled", True) and g["reader"] == reader_id and g.get("antenna") in (None, antenna)
    ]


def process_gate_read(conn, epc: str, reader_id: str, antenna: str, timestamp: str, now: float = None) -> list:
    """Log gate passes/alerts for one read on the caller's connection. Returns the new activity rows."""
    now = time.monotonic() if now is None else now
    rows = []
    for gate in gates_for(reader_id, antenna):
        key = (gate["id"], epc)
        if now - _last_pass.get(key, float("-inf")) < config.GATE_DEBOUNCE_SECONDS:
            continue
        _last_pass[key] = now

        asset = conn.execute("SELECT asset_name, status FROM assets WHERE epc=?", (epc,)).fetchone()
        label = (asset["asset_name"] if asset and asset["asset_name"] else None) or epc
        common = {"epc": epc, "gate_id": gate["id"], "source": reader_id, "timestamp": timestamp}
        rows.append(record_activity(conn, f"gate_{gate['direction']}", detail=f"{label} passed {gate['name']}", **common))

        if gate.get("alert_unless_checked_out") and (not asset or asset["status"] != "checked_out"):
            reason = "unregistered tag" if not asset else f"status: {asset['status']}"
            rows.append(record_activity(
                conn, "gate_alert", detail=f"{label} passed {gate['name']} without check-out ({reason})", **common
            ))
    return rows
