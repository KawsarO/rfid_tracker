# Open RFID Tracker

Self-hosted RFID asset and gate tracking for warehouses, labs, shops and any
facility with UHF RFID readers. You describe your site in one JSON file —
zones, readers, gates, barcode scanners, label printers — and get:

- **Live map** of tags per zone (RSSI → distance → map position → zone), with dwell time
- **Gates / checkpoints**: entry, exit and pass-through events, with alerts when an
  asset leaves without being checked out
- **Check-in / check-out** custody workflow
- **Barcode / QR scanning**: link barcodes to EPCs, look assets up, scan in/out
  (USB keyboard-wedge scanners, serial scanners, or any system that can POST)
- **Label printing**: ZPL to a network printer, serial port, file, or dry run —
  optionally encoding the EPC on RFID-capable printers
- **Tag memory** write/read (USER bank)
- REST API + WebSocket live feed, SQLite storage, no build step

Everything runs without hardware in **simulation mode**, which is the default
sample configuration.

## Quick start

Python 3.10+.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python backend/api.py
```

Open http://127.0.0.1:8000 — six simulated readers, two gates and twelve tags
start moving immediately. API docs: http://127.0.0.1:8000/docs.

The dashboard loads React and Babel from a CDN. For an offline site, download
those three files into `frontend/static/` and point the `<script>` tags in
`frontend/dashboard.html` at them.

## Configuration

### Settings (`.env`)

Copy `.env.example` to `.env`. Real environment variables win over the file.
Relative paths are resolved from the project root.

| Variable | Default | Meaning |
|---|---|---|
| `RFID_CONFIG` | `backend/facility_config.json` | Facility file |
| `DATABASE_PATH` | `data/rfid_tracking.db` | SQLite file |
| `API_HOST` / `API_PORT` | `127.0.0.1` / `8000` | Bind address. Use `0.0.0.0` for the LAN **and set `API_KEY`** |
| `API_KEY` | empty | When set, write endpoints and tag-memory reads need `X-API-Key`. The dashboard asks for it |
| `CORS_ORIGINS` | empty | Extra origins allowed to call the API (comma-separated) |
| `SIMULATE` | `0` | `1` turns every reader into a simulator and every printer into dry-run |
| `READERS_ENABLED` | `1` | `0` runs the API without polling hardware |
| `STALE_TAG_SECONDS` | `300` | A tag not seen for this long counts as stale |
| `READ_RETENTION_DAYS` | `7` | Raw reads older than this are purged hourly (zone history is kept) |
| `GATE_DEBOUNCE_SECONDS` | `30` | One gate event per tag per gate within this window |
| `MAX_BACKOFF_SECONDS` | `60` | Retry ceiling when a reader or scanner is unreachable |

### Facility file (`facility_config.json`)

```jsonc
{
  "facility": { "name": "Demo Facility" },
  "map": { "width": 1000, "height": 600, "pixels_per_foot": 8, "background": null },
  "distance": { "rssi_at_one_foot": -60.0, "path_loss_exponent": 2.5 },
  "zones": [
    { "id": "receiving", "name": "Receiving Bay", "color": "#2f8cff",
      "polygon": [[20,20],[300,20],[300,280],[20,280]] }
  ],
  "readers": [
    { "id": "reader-01", "name": "Reader-01", "type": "turck_http", "host": "192.0.2.10", "port": 32760,
      "zone": "Receiving Bay", "x": 160, "y": 150, "radius": 90,
      "antenna_zones": { "External 1": "Receiving Bay" }, "poll_interval": 2.0 }
  ],
  "gates": [
    { "id": "south-gate", "name": "South Gate", "reader": "reader-06", "direction": "out",
      "alert_unless_checked_out": true }
  ],
  "scanners": [ { "id": "scanner-serial", "type": "serial", "port": "COM3", "baudrate": 9600, "action": "lookup" } ],
  "printers": [ { "id": "printer-zebra", "type": "network", "host": "192.0.2.20", "port": 9100, "encode_rfid": true } ]
}
```

- **Map coordinates** are in the same units as `map.width`/`height`. With no
  `background` the map is a grid. To use your own floorplan, put an image in
  `frontend/static/` and set `"background": "/static/your_plan.png"`, then trace
  zone polygons in the image's pixel coordinates.
- **Zones**: a tag's map point is tested against each polygon; if none matches,
  the antenna's zone (`antenna_zones`) or the reader's `zone` is used.
- **Distance calibration**: hold a tag 1 ft from an antenna, average the RSSI and
  set `rssi_at_one_foot`. Raise `path_loss_exponent` (2.0 open space … 3.0+ dense
  metal) until distances look right. Expect ±30–50% error indoors; treat it as
  zone-level.
- **Gates**: a gate is a reader (optionally one `antenna` of it) at a doorway.
  `direction` is `in`, `out` or `pass`.
- Any entry can be switched off with `"enabled": false`.
- The file is validated at startup; mistakes stop the server with a clear message.

## Hardware

### Readers

| `type` | Hardware |
|---|---|
| `simulated` | None. Tags wander between simulated readers (`simulation` block sets count, seed, movement) |
| `turck_http` | Turck TN-UHF readers via their REST API (`/api/v1/rfid/inventory`, `writeandverify`, `read`) |

To add another reader family, subclass `ReaderClient` in
`backend/services/readers.py`, implement `read_tags()` (and the memory methods if
it can encode), register it in `READER_CLASSES`, and add the type name to
`READER_TYPES` in `backend/config.py`.

Commission new readers with the bench tool. It also confirms the antenna byte
offsets in `backend/services/parser.py`:

```bash
python scripts/antenna_check.py reader-01          # add --plot for a live RSSI chart (matplotlib)
```

### Barcode / QR scanners

- **USB (keyboard wedge)**: open the dashboard **Scan** page; the box is focused, scan and it submits.
- **Serial / virtual COM**: add a scanner with `"type": "serial"`; one code per line.
- **Anything else**: `POST /scans {"code": "ASSET-0001", "action": "lookup" | "check_in" | "check_out"}`.

Link a barcode to a tag when registering the asset (`barcode` field).

### Label printers

| `type` | Output |
|---|---|
| `mock` | Dry run; the ZPL is returned and shown in the dashboard |
| `file` | `<path>/<timestamp>_<epc>.zpl` under the project root |
| `network` | Raw TCP (port 9100 by default) |
| `serial` | Serial port (`port`, `baudrate`) |

Labels show name, EPC and a Code 128 barcode. `"encode_rfid": true` adds `^RFW`
so RFID printers also write the EPC to the tag.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/facility` | Site description for the frontend (no hardware addresses) |
| GET | `/assets`, `/assets/{epc}` | Assets; one asset with location, history, reads, activity |
| POST | `/register-asset` | Create/update an asset (EPC, name, barcode, …) |
| GET | `/lookup/{code}` | Find by barcode or EPC |
| GET | `/locations`, `/locations/zone/{zone}` | Current positions |
| GET | `/readers` | Readers with online status |
| GET | `/gates`, `/activity` | Gates with last event; activity feed (`?kind=gate_alert`) |
| POST | `/scans` | Barcode scan: lookup / check_in / check_out |
| POST | `/check-in`, `/check-out` | Custody changes |
| POST | `/print` | Print a label |
| POST | `/write-tag` · GET `/read-tag-memory` | Tag USER memory |
| GET | `/history`, `/stats`, `/stats/rssi/{epc}` | History and summary stats |
| GET | `/reports/movements`, `/reports/reader-performance` | Reports |
| GET | `/events` | System log |
| WS | `/ws/live` | `{"type": "tag_reads" | "activity", "data": [...]}` |

POST endpoints and `/read-tag-memory` require `X-API-Key` when `API_KEY` is set.

## Project layout

```
backend/
  api.py                 FastAPI app, WebSocket, lifecycle
  config.py              .env settings + facility file loader/validator
  database.py            SQLite schema and helpers
  facility_config.json   Sample site (simulated)
  services/
    readers.py           Reader adapters (simulated, Turck HTTP)
    parser.py            Turck inventory byte parser
    reader_service.py    Polling workers (stop event, backoff)
    distance_engine.py   RSSI → distance
    location_engine.py   Distance → map point → zone, history
    gates.py             Gate events and alerts
    assets.py            Lookup, check-in/out, scans
    printer.py           ZPL labels and printer drivers
    scanner.py           Serial scanner listener
    tag_writer.py        Tag memory read/write
frontend/                dashboard.html + static/ (dashboard.jsx, facility_map.*)
scripts/antenna_check.py Hardware bench tool
tests/                   pytest suite
```

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

## License

MIT — see [LICENSE](LICENSE).
