# scanner.py — Serial barcode/QR scanner listener.
#
# Ways a scan reaches the system:
#   - USB HID scanners act as a keyboard: focus the dashboard scan box and scan.
#   - Anything that can make an HTTP request: POST /scans {"code": "...", "action": "lookup"}.
#   - Serial / virtual-COM scanners: configure type "serial" in facility_config.json;
#     this thread reads one code per line (needs pyserial).

import threading

from config import MAX_BACKOFF_SECONDS
from database import log_event
from services.assets import handle_scan


def serial_listener(scanner: dict, stop: threading.Event) -> None:
    try:
        import serial
    except ImportError:
        log_event("ERROR", scanner["id"], "pyserial is not installed; serial scanner disabled")
        return

    backoff = 1
    while not stop.is_set():
        try:
            with serial.Serial(scanner["port"], scanner.get("baudrate", 9600), timeout=1) as port:
                backoff = 1
                while not stop.is_set():
                    code = port.readline().decode("utf-8", "ignore").strip()
                    if code:
                        try:
                            handle_scan(code, scanner.get("action", "lookup"), source=scanner["id"])
                        except LookupError as e:
                            log_event("WARN", scanner["id"], str(e))
        except Exception as e:
            log_event("ERROR", scanner["id"], f"{type(e).__name__}: {e} (retry in {backoff}s)")
            stop.wait(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
