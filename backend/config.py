# config.py — Environment settings (.env) + the facility configuration file.
#
# Settings come from environment variables; a .env file in the repo root is
# loaded first if present (real environment variables win).
# Everything site-specific (zones, readers, gates, scanners, printers) lives in
# facility_config.json, or the file named by RFID_CONFIG.

import json
import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent


def _load_dotenv(path: Path) -> None:
    # shortcut: plain KEY=VALUE lines only (no multiline/escapes); use python-dotenv if you need more
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


_load_dotenv(PROJECT_ROOT / ".env")


def _flag(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def _path(name: str, default: Path) -> Path:
    """Relative paths resolve from the project root, so the start directory never matters."""
    p = Path(os.getenv(name, default))
    return p if p.is_absolute() else PROJECT_ROOT / p


CONFIG_PATH         = _path("RFID_CONFIG", BACKEND_DIR / "facility_config.json")
DATABASE_PATH       = _path("DATABASE_PATH", PROJECT_ROOT / "data" / "rfid_tracking.db")
API_HOST            = os.getenv("API_HOST", "127.0.0.1")
API_PORT            = int(os.getenv("API_PORT", "8000"))
API_KEY             = os.getenv("API_KEY", "")          # empty = write endpoints are open
CORS_ORIGINS        = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
SIMULATE            = _flag("SIMULATE")                 # force every reader/printer into mock mode
READERS_ENABLED     = _flag("READERS_ENABLED", "1")     # 0 = API only, no background polling
STALE_TAG_SECONDS   = int(os.getenv("STALE_TAG_SECONDS", "300"))
READS_HISTORY_HOURS = int(os.getenv("READS_HISTORY_HOURS", "24"))
READ_RETENTION_DAYS = int(os.getenv("READ_RETENTION_DAYS", "7"))
GATE_DEBOUNCE_SECONDS = int(os.getenv("GATE_DEBOUNCE_SECONDS", "30"))
MAX_BACKOFF_SECONDS = int(os.getenv("MAX_BACKOFF_SECONDS", "60"))

READER_TYPES  = {"simulated", "turck_http"}
PRINTER_TYPES = {"mock", "file", "network", "serial"}
SCANNER_TYPES = {"http", "serial"}
GATE_DIRECTIONS = {"in", "out", "pass"}


def load_facility(path: Path = CONFIG_PATH, simulate: bool = SIMULATE) -> dict:
    """Load and validate the facility file. Raises ValueError with a clear message on bad config."""
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)

    cfg.setdefault("facility", {}).setdefault("name", "RFID Facility")
    cfg.setdefault("map", {})
    cfg["map"].setdefault("width", 1000)
    cfg["map"].setdefault("height", 600)
    cfg["map"].setdefault("pixels_per_foot", 8)
    cfg["map"].setdefault("background", None)
    cfg.setdefault("distance", {})
    cfg["distance"].setdefault("rssi_at_one_foot", -60.0)
    cfg["distance"].setdefault("path_loss_exponent", 2.5)
    cfg.setdefault("simulation", {})
    for key in ("zones", "readers", "gates", "scanners", "printers"):
        cfg.setdefault(key, [])

    def check(items, kind, types=None):
        ids = set()
        for item in items:
            if "id" not in item:
                raise ValueError(f"{kind} entry without 'id': {item}")
            if item["id"] in ids:
                raise ValueError(f"duplicate {kind} id '{item['id']}'")
            ids.add(item["id"])
            item.setdefault("name", item["id"])
            item.setdefault("enabled", True)
            if types and item.get("type") not in types:
                raise ValueError(f"{kind} '{item['id']}' has unknown type '{item.get('type')}' (use one of {sorted(types)})")
        return ids

    check(cfg["zones"], "zone")
    reader_ids = check(cfg["readers"], "reader", READER_TYPES)
    check(cfg["gates"], "gate")
    check(cfg["scanners"], "scanner", SCANNER_TYPES)
    check(cfg["printers"], "printer", PRINTER_TYPES)

    for zone in cfg["zones"]:
        if len(zone.get("polygon", [])) < 3:
            raise ValueError(f"zone '{zone['id']}' needs a polygon with at least 3 points")
    for r in cfg["readers"]:
        r.setdefault("zone", "Unassigned")
        r.setdefault("antenna_zones", {})
        r.setdefault("x", 0)
        r.setdefault("y", 0)
        r.setdefault("radius", 90)
        r.setdefault("poll_interval", cfg["simulation"].get("poll_interval", 2.0) if r["type"] == "simulated" else 2.0)
        r.setdefault("timeout_ms", 250)
        r.setdefault("port", 32760)
        if r["type"] == "turck_http" and not r.get("host") and not simulate:
            raise ValueError(f"reader '{r['id']}' (turck_http) needs a 'host'")
    for g in cfg["gates"]:
        if g.get("reader") not in reader_ids:
            raise ValueError(f"gate '{g['id']}' points at unknown reader '{g.get('reader')}'")
        g.setdefault("direction", "pass")
        if g["direction"] not in GATE_DIRECTIONS:
            raise ValueError(f"gate '{g['id']}' direction must be one of {sorted(GATE_DIRECTIONS)}")

    if simulate:
        for r in cfg["readers"]:
            r["type"] = "simulated"
        for p in cfg["printers"]:
            p["type"] = "mock"
        for s in cfg["scanners"]:
            if s["type"] == "serial":
                s["enabled"] = False
    return cfg


FACILITY = load_facility()


def enabled(kind: str) -> list:
    return [item for item in FACILITY[kind] if item.get("enabled", True)]


def find(kind: str, item_id: str):
    return next((item for item in FACILITY[kind] if item["id"] == item_id), None)
