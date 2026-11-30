# api.py — FastAPI app: REST endpoints, WebSocket live feed, dashboard pages.
#
# Run:  python backend/api.py        (host/port from API_HOST / API_PORT)
#   or: uvicorn api:app --app-dir backend
#
# Startup: init DB -> mirror configured readers -> start reader/scanner workers
# -> hourly purge of old raw reads. Shutdown stops and joins every worker.
# Worker threads push live messages through services.events -> _publish(),
# which hands them to the asyncio loop for the WebSocket clients.

import asyncio
import json
import secrets
import sqlite3
import threading
from contextlib import asynccontextmanager
from typing import Annotated, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints, field_validator

import config
from config import FACILITY, PROJECT_ROOT
from database import DB_LOCK, get_conn, init_db, iso_ago, log_event, purge_old_reads
from services import events
from services.assets import handle_scan, lookup, set_custody
from services.printer import print_label
from services.reader_service import register_readers, start_workers, stop_workers
from services.tag_writer import read_user_memory, write_user_memory

FRONTEND_DIR = PROJECT_ROOT / "frontend"
READER_ONLINE_SECONDS = 30  # readers heartbeat every few seconds; silence longer than this = offline
EPC_PATTERN = r"^(?:[0-9A-Fa-f]{2}){1,32}$"

Epc = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=EPC_PATTERN)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
ShortText = Annotated[Optional[str], Field(default=None, max_length=200)]


# ── Live feed ─────────────────────────────────────────────────────────────────
_ws_clients: set = set()
_loop = None


async def _broadcast(message: dict):
    text = json.dumps(message)
    for ws in list(_ws_clients):
        try:
            await ws.send_text(text)
        except Exception:
            _ws_clients.discard(ws)


def _publish(message: dict):
    """Thread-safe: schedule a broadcast on the server's event loop."""
    if _loop and not _loop.is_closed():
        asyncio.run_coroutine_threadsafe(_broadcast(message), _loop)


async def _purge_loop():
    while True:
        try:
            removed = await asyncio.to_thread(purge_old_reads, config.READ_RETENTION_DAYS)
            if removed:
                log_event("INFO", "retention", f"purged {removed} raw reads older than {config.READ_RETENTION_DAYS} days")
        except Exception as e:
            log_event("ERROR", "retention", str(e))
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _loop
    _loop = asyncio.get_running_loop()
    init_db()
    register_readers()
    events.set_publisher(_publish)
    stop = threading.Event()
    threads = start_workers(stop) if config.READERS_ENABLED else []
    purge = asyncio.create_task(_purge_loop())
    log_event("INFO", "api", f"server started ({FACILITY['facility']['name']})")
    try:
        yield
    finally:
        purge.cancel()
        await asyncio.to_thread(stop_workers, stop, threads)
        events.set_publisher(None)
        log_event("INFO", "api", "server stopped")


app = FastAPI(title="Open RFID Tracker", version="2.0.0", lifespan=lifespan)
if config.CORS_ORIGINS:
    app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"])
app.mount("/static", StaticFiles(directory=FRONTEND_DIR / "static"), name="static")


def require_key(x_api_key: Optional[str] = Header(default=None)):
    """Guards endpoints that change data or drive hardware, when API_KEY is set."""
    if config.API_KEY and not secrets.compare_digest(x_api_key or "", config.API_KEY):
        raise HTTPException(401, "missing or invalid X-API-Key header")


WRITE = [Depends(require_key)]


def query(sql: str, params: tuple = ()) -> list:
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


@app.websocket("/ws/live")
async def ws_live(websocket: WebSocket):
    """On connect: current positions + recent activity. Then live tag_reads / activity messages."""
    await websocket.accept()
    _ws_clients.add(websocket)
    try:
        await websocket.send_text(json.dumps({"type": "tag_reads", "data": _current_positions()}))
        recent = query("SELECT * FROM activity ORDER BY id DESC LIMIT 25")
        await websocket.send_text(json.dumps({"type": "activity", "data": recent[::-1]}))
        # Only receive() notices a closed socket, so wait on it until disconnect.
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        _ws_clients.discard(websocket)


def _current_positions() -> list:
    return query(
        """
        SELECT cl.epc, cl.rssi_dbm, cl.zone, cl.zone_since, cl.distance_est AS distance, cl.x, cl.y,
               cl.last_seen AS timestamp, cl.reader_id, r.name AS reader_name, a.asset_name
        FROM current_locations cl
        LEFT JOIN readers r ON r.id = cl.reader_id
        LEFT JOIN assets a ON a.epc = cl.epc
        ORDER BY cl.last_seen DESC
        """
    )


# ── Request models ────────────────────────────────────────────────────────────
class AssetRegister(BaseModel):
    epc: Epc
    asset_name: ShortText
    part_number: ShortText
    owner: ShortText
    lot_number: ShortText
    description: ShortText
    barcode: Annotated[Optional[str], Field(default=None, max_length=128)]

    @field_validator("barcode")
    @classmethod
    def blank_barcode_is_none(cls, v):
        return v.strip() or None if v else None


class TagWriteRequest(BaseModel):
    epc: Epc  # required: without it a reader writes to whichever tag it sees first
    user_memory: Annotated[str, Field(min_length=1, max_length=64)]
    reader_id: Optional[str] = None

    @field_validator("user_memory")
    @classmethod
    def ascii_only(cls, v):
        if not v.isascii():
            raise ValueError("user_memory must be ASCII text")
        return v


class ScanRequest(BaseModel):
    code: Code
    action: Literal["lookup", "check_in", "check_out"] = "lookup"
    scanner_id: Annotated[str, Field(default="api", max_length=64)]
    actor: Annotated[Optional[str], Field(default=None, max_length=80)]


class CustodyRequest(BaseModel):
    code: Code
    actor: Annotated[Optional[str], Field(default=None, max_length=80)]
    note: ShortText


class PrintRequest(BaseModel):
    code: Code
    printer_id: Optional[str] = None
    copies: Annotated[int, Field(default=1, ge=1, le=100)]


# ── Facility ──────────────────────────────────────────────────────────────────
@app.get("/api/facility")
def get_facility():
    """Everything the frontend needs to draw the site. Hardware addresses are left out."""
    pick = lambda items, keys: [{k: i.get(k) for k in keys} for i in items if i.get("enabled", True)]
    return {
        "facility": FACILITY["facility"],
        "map": FACILITY["map"],
        "zones": FACILITY["zones"],
        "readers": pick(FACILITY["readers"], ("id", "name", "type", "zone", "x", "y", "radius")),
        "gates": pick(FACILITY["gates"], ("id", "name", "reader", "antenna", "direction", "alert_unless_checked_out")),
        "scanners": pick(FACILITY["scanners"], ("id", "name", "type")),
        "printers": pick(FACILITY["printers"], ("id", "name", "type", "encode_rfid")),
        "auth_required": bool(config.API_KEY),
    }


# ── Assets ────────────────────────────────────────────────────────────────────
@app.get("/assets")
def get_assets():
    return query(
        """
        SELECT a.*, cl.zone, cl.zone_since, cl.last_seen, cl.rssi_dbm, cl.distance_est, cl.x, cl.y, cl.read_count
        FROM assets a LEFT JOIN current_locations cl ON cl.epc = a.epc
        ORDER BY cl.last_seen DESC
        """
    )


@app.get("/assets/{epc}")
def get_asset(epc: str):
    epc = epc.strip().upper()
    asset = query("SELECT * FROM assets WHERE epc=?", (epc,))
    loc = query("SELECT * FROM current_locations WHERE epc=?", (epc,))
    if not asset and not loc:
        raise HTTPException(404, f"EPC {epc} not found")
    return {
        "asset": asset[0] if asset else {},
        "location": loc[0] if loc else {},
        "history": query("SELECT * FROM location_history WHERE epc=? ORDER BY timestamp DESC LIMIT 50", (epc,)),
        "reads": query("SELECT * FROM tag_reads WHERE epc=? ORDER BY timestamp DESC LIMIT 100", (epc,)),
        "activity": query("SELECT * FROM activity WHERE epc=? ORDER BY id DESC LIMIT 50", (epc,)),
    }


@app.post("/register-asset", dependencies=WRITE)
def register_asset(req: AssetRegister):
    with DB_LOCK:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO assets (epc, asset_name, part_number, owner, lot_number, description, barcode)
                VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(epc) DO UPDATE SET asset_name=excluded.asset_name, part_number=excluded.part_number,
                    owner=excluded.owner, lot_number=excluded.lot_number, description=excluded.description,
                    barcode=excluded.barcode
                """,
                (req.epc, req.asset_name, req.part_number, req.owner, req.lot_number, req.description, req.barcode),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            raise HTTPException(409, f"barcode '{req.barcode}' is already linked to another asset")
        finally:
            conn.close()
    return {"success": True, "epc": req.epc}


@app.get("/lookup/{code}")
def lookup_code(code: str):
    asset = lookup(code)
    if not asset:
        raise HTTPException(404, f"no asset with barcode or EPC '{code}'")
    return asset


# ── Locations ─────────────────────────────────────────────────────────────────
@app.get("/locations")
def get_locations():
    return query(
        """
        SELECT cl.*, a.asset_name, a.part_number, a.barcode, a.status
        FROM current_locations cl LEFT JOIN assets a ON a.epc = cl.epc
        ORDER BY cl.last_seen DESC
        """
    )


@app.get("/locations/zone/{zone}")
def get_zone(zone: str):
    return query(
        """
        SELECT cl.*, a.asset_name FROM current_locations cl LEFT JOIN assets a ON a.epc = cl.epc
        WHERE cl.zone=? ORDER BY cl.last_seen DESC
        """,
        (zone,),
    )


# ── Readers, gates, activity ──────────────────────────────────────────────────
@app.get("/readers")
def get_readers():
    online_since = iso_ago(seconds=READER_ONLINE_SECONDS)
    types = {r["id"]: r["type"] for r in FACILITY["readers"]}
    rows = query("SELECT * FROM readers ORDER BY id")
    return [{**r, "type": types.get(r["id"]), "online": bool(r["active"] and r["last_seen"] and r["last_seen"] >= online_since)}
            for r in rows]


@app.get("/gates")
def get_gates():
    out = []
    for gate in FACILITY["gates"]:
        last = query("SELECT * FROM activity WHERE gate_id=? ORDER BY id DESC LIMIT 1", (gate["id"],))
        out.append({**gate, "last_event": last[0] if last else None})
    return out


@app.get("/activity")
def get_activity(limit: int = Query(100, ge=1, le=1000), kind: Optional[str] = None):
    if kind:
        return query("SELECT * FROM activity WHERE kind=? ORDER BY id DESC LIMIT ?", (kind, limit))
    return query("SELECT * FROM activity ORDER BY id DESC LIMIT ?", (limit,))


# ── Scans, check-in / check-out, printing ─────────────────────────────────────
@app.post("/scans", dependencies=WRITE)
def post_scan(req: ScanRequest):
    """Barcode/QR scan from any source: dashboard box, webhook, scanner bridge."""
    try:
        return handle_scan(req.code, req.action, source=req.scanner_id, actor=req.actor)
    except LookupError as e:
        raise HTTPException(404, str(e))


@app.post("/check-out", dependencies=WRITE)
def check_out(req: CustodyRequest):
    try:
        return set_custody(req.code, "check_out", req.actor, req.note)
    except LookupError as e:
        raise HTTPException(404, str(e))


@app.post("/check-in", dependencies=WRITE)
def check_in(req: CustodyRequest):
    try:
        return set_custody(req.code, "check_in", req.actor, req.note)
    except LookupError as e:
        raise HTTPException(404, str(e))


@app.post("/print", dependencies=WRITE)
def post_print(req: PrintRequest):
    try:
        return print_label(req.code, req.printer_id, req.copies)
    except LookupError as e:
        raise HTTPException(404, str(e))


# ── Tag memory ────────────────────────────────────────────────────────────────
@app.post("/write-tag", dependencies=WRITE)
def write_tag(req: TagWriteRequest):
    try:
        return write_user_memory(req.user_memory, req.epc, req.reader_id)
    except LookupError as e:
        raise HTTPException(404, str(e))


@app.get("/read-tag-memory", dependencies=WRITE)
def read_tag_memory(
    epc: Annotated[str, Query(pattern=EPC_PATTERN)],
    length: int = Query(16, ge=1, le=64),
    reader_id: Optional[str] = None,
):
    try:
        return read_user_memory(length, epc.upper(), reader_id)
    except LookupError as e:
        raise HTTPException(404, str(e))


# ── History, stats, reports ───────────────────────────────────────────────────
@app.get("/history")
def get_history(epc: Optional[str] = None, hours: int = Query(24, ge=1, le=24 * 365)):
    since = iso_ago(hours=hours)
    if epc:
        return query("SELECT * FROM location_history WHERE epc=? AND timestamp >= ? ORDER BY timestamp DESC LIMIT 200",
                     (epc.upper(), since))
    return query("SELECT * FROM location_history WHERE timestamp >= ? ORDER BY timestamp DESC LIMIT 500", (since,))


@app.get("/stats")
def get_stats():
    stale_since = iso_ago(seconds=config.STALE_TAG_SECONDS)
    reads_since = iso_ago(hours=config.READS_HISTORY_HOURS)
    online_since = iso_ago(seconds=READER_ONLINE_SECONDS)
    one = lambda sql, p=(): query(sql, p)[0]["n"]
    return {
        "total_assets": one("SELECT COUNT(*) n FROM assets"),
        "checked_out": one("SELECT COUNT(*) n FROM assets WHERE status='checked_out'"),
        "active_tags": one("SELECT COUNT(*) n FROM current_locations WHERE last_seen >= ?", (stale_since,)),
        "stale_tags": one("SELECT COUNT(*) n FROM current_locations WHERE last_seen < ?", (stale_since,)),
        "reads_today": one("SELECT COUNT(*) n FROM tag_reads WHERE timestamp >= ?", (reads_since,)),
        "active_readers": one("SELECT COUNT(*) n FROM readers WHERE active=1 AND last_seen >= ?", (online_since,)),
        "configured_readers": one("SELECT COUNT(*) n FROM readers WHERE active=1"),
        "alerts_today": one("SELECT COUNT(*) n FROM activity WHERE kind='gate_alert' AND timestamp >= ?", (reads_since,)),
        "zones": query("SELECT zone, COUNT(*) AS tag_count FROM current_locations WHERE last_seen >= ? GROUP BY zone",
                       (stale_since,)),
    }


@app.get("/stats/rssi/{epc}")
def rssi_trend(epc: str, hours: int = Query(1, ge=1, le=168)):
    return query("SELECT timestamp, rssi_dbm, antenna FROM tag_reads WHERE epc=? AND timestamp >= ? ORDER BY timestamp LIMIT 500",
                 (epc.upper(), iso_ago(hours=hours)))


@app.get("/reports/movements")
def movement_report(hours: int = Query(24, ge=1, le=24 * 365)):
    return query(
        """
        SELECT lh.epc, a.asset_name, lh.from_zone, lh.to_zone, lh.reader_id, lh.timestamp
        FROM location_history lh LEFT JOIN assets a ON a.epc = lh.epc
        WHERE lh.timestamp >= ? ORDER BY lh.timestamp DESC LIMIT 1000
        """,
        (iso_ago(hours=hours),),
    )


@app.get("/reports/reader-performance")
def reader_performance(hours: int = Query(24, ge=1, le=24 * 365)):
    return query(
        """
        SELECT reader_id, COUNT(*) AS total_reads, COUNT(DISTINCT epc) AS unique_tags,
               AVG(rssi_dbm) AS avg_rssi, MIN(rssi_dbm) AS min_rssi, MAX(rssi_dbm) AS max_rssi
        FROM tag_reads WHERE timestamp >= ? GROUP BY reader_id
        """,
        (iso_ago(hours=hours),),
    )


@app.get("/events")
def get_events(limit: int = Query(100, ge=1, le=1000)):
    return query("SELECT * FROM system_events ORDER BY id DESC LIMIT ?", (limit,))


# ── Pages ─────────────────────────────────────────────────────────────────────
@app.get("/")
def serve_dashboard():
    return FileResponse(FRONTEND_DIR / "dashboard.html")


@app.get("/facility-map")
def serve_facility_map():
    return FileResponse(FRONTEND_DIR / "facility_map.html")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=config.API_HOST, port=config.API_PORT)
