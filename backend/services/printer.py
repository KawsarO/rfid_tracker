# printer.py — Asset label printing (ZPL) with pluggable output drivers.
#
# Drivers (printer "type" in facility_config.json):
#   mock    — dry run: returns the ZPL, sends nothing.
#   file    — writes <path>/<timestamp>_<epc>.zpl (path relative to the project root).
#   network — raw TCP to the printer, port 9100 by default (Zebra and most label printers).
#   serial  — writes to a serial port (needs pyserial).
# "encode_rfid": true adds ^RFW so RFID-capable printers also encode the EPC into the tag.

import re
import socket
from datetime import datetime, timezone
from pathlib import Path

import config
from config import enabled, find
from database import DB_LOCK, get_conn, record_activity
from services import events
from services.assets import find_asset

HEX_EPC = re.compile(r"^(?:[0-9A-F]{2})+$")


def _field(value) -> str:
    """Strip ZPL control characters (^ and ~) so user text cannot inject printer commands."""
    return re.sub(r"[\^~\r\n]", " ", str(value or ""))[:64]


def build_zpl(asset: dict, copies: int = 1, encode_rfid: bool = False) -> str:
    epc = asset["epc"]
    name = _field(asset.get("asset_name") or epc)
    barcode = _field(asset.get("barcode") or epc)
    lines = [
        "^XA",
        "^CI28",
        f"^FO30,30^A0N,40,40^FD{name}^FS",
        f"^FO30,80^A0N,24,24^FDEPC {epc}^FS",
        f"^FO30,120^BY2^BCN,90,Y,N,N^FD{barcode}^FS",
    ]
    if encode_rfid and HEX_EPC.match(epc):
        lines.append(f"^RFW,H^FD{epc}^FS")
    lines += [f"^PQ{copies}", "^XZ"]
    return "\n".join(lines) + "\n"


def _send(printer: dict, zpl: str, epc: str) -> dict:
    kind = printer["type"]
    if kind == "mock":
        return {"dry_run": True}
    if kind == "file":
        out_dir = config.PROJECT_ROOT / printer.get("path", "labels")
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S%f}_{epc}.zpl"
        path.write_text(zpl, encoding="utf-8")
        return {"file": str(path)}
    if kind == "network":
        with socket.create_connection((printer["host"], printer.get("port", 9100)), timeout=5) as s:
            s.sendall(zpl.encode("utf-8"))
        return {"sent_to": f"{printer['host']}:{printer.get('port', 9100)}"}
    if kind == "serial":
        import serial  # optional dependency
        with serial.Serial(printer["port"], printer.get("baudrate", 9600), timeout=5) as ser:
            ser.write(zpl.encode("utf-8"))
        return {"sent_to": printer["port"]}
    raise ValueError(f"unknown printer type '{kind}'")


def print_label(code: str, printer_id: str = None, copies: int = 1) -> dict:
    """Print a label for a registered asset (or a bare hex EPC). Raises LookupError if neither."""
    printers = enabled("printers")
    printer = find("printers", printer_id) if printer_id else (printers[0] if printers else None)
    if not printer or not printer.get("enabled", True):
        raise LookupError(f"printer '{printer_id}' is not configured or disabled" if printer_id else "no printers configured")

    conn = get_conn()
    try:
        asset = find_asset(conn, code)
    finally:
        conn.close()
    if asset is None:
        if not HEX_EPC.match(code.strip().upper()):
            raise LookupError(f"no asset with barcode or EPC '{code}'")
        asset = {"epc": code.strip().upper()}

    zpl = build_zpl(asset, copies, printer.get("encode_rfid", False))
    try:
        result = {"success": True, **_send(printer, zpl, asset["epc"])}
    except Exception as e:
        result = {"success": False, "error": str(e)}

    with DB_LOCK:
        conn = get_conn()
        try:
            act = record_activity(conn, "print", epc=asset["epc"], barcode=asset.get("barcode"), source=printer["id"],
                                  detail=f"{copies} label(s) " + ("printed" if result["success"] else f"failed: {result['error']}"))
            conn.commit()
        finally:
            conn.close()
    events.publish({"type": "activity", "data": [act]})
    return {**result, "printer_id": printer["id"], "zpl": zpl}
