# location_engine.py — RSSI -> distance -> map point -> zone, then persist.
#
# For each read:
#   1. RSSI to distance (distance_engine).
#   2. Place the tag at that distance from its reader's map point, at a stable
#      angle derived from the EPC so a stationary tag does not jump around.
#   3. Find the zone polygon containing that point; otherwise use the antenna's
#      zone from antenna_zones, then the reader's own zone.
#   4. Upsert current_locations; add a location_history row when the zone changes.
#
# Zones and reader positions come from facility_config.json (one source of truth).

import hashlib
import math

from config import FACILITY
from services.distance_engine import format_distance, rssi_to_distance_ft


def is_point_in_polygon(x: float, y: float, polygon: list) -> bool:
    """Ray casting: odd number of edge crossings = inside. Edge points may go either way."""
    inside = False
    n = len(polygon)
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            x_cross = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < x_cross:
                inside = not inside
    return inside


def zone_for_point(x: float, y: float, zones: list = None):
    for zone in FACILITY["zones"] if zones is None else zones:
        if is_point_in_polygon(x, y, zone["polygon"]):
            return zone["name"]
    return None


def _epc_to_angle(epc: str) -> float:
    """Stable angle (0..2π) per EPC, so a tag keeps its bearing from the reader."""
    value = int(hashlib.md5(epc.encode()).hexdigest()[:8], 16)
    return value / 0xFFFFFFFF * 2 * math.pi


def calculate_tag_xy(epc: str, reader: dict, distance_ft) -> tuple:
    """Map point for a tag. Unknown distance places it on the reader itself."""
    px = (distance_ft or 0.0) * FACILITY["map"]["pixels_per_foot"]
    angle = _epc_to_angle(epc)
    return int(reader["x"] + px * math.cos(angle)), int(reader["y"] + px * math.sin(angle))


def update_location(conn, epc: str, reader: dict, antenna: str, rssi_dbm: float, timestamp: str) -> dict:
    """
    Compute and persist the tag's location on the caller's connection (caller commits).
    Returns {distance, x, y, zone, prev_zone, zone_since}.
    """
    distance_ft = rssi_to_distance_ft(rssi_dbm)
    x, y = calculate_tag_xy(epc, reader, distance_ft)
    fallback = reader.get("antenna_zones", {}).get(antenna) or reader["zone"]
    zone = zone_for_point(x, y) or fallback
    distance = format_distance(distance_ft)

    prev = conn.execute("SELECT zone, zone_since FROM current_locations WHERE epc=?", (epc,)).fetchone()
    prev_zone = prev["zone"] if prev else None
    zone_since = prev["zone_since"] if prev and prev_zone == zone and prev["zone_since"] else timestamp

    conn.execute(
        """
        INSERT INTO current_locations
            (epc, reader_id, zone, rssi_dbm, distance_est, x, y, first_seen, last_seen, zone_since, read_count)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        ON CONFLICT(epc) DO UPDATE SET
            reader_id    = excluded.reader_id,
            zone         = excluded.zone,
            rssi_dbm     = excluded.rssi_dbm,
            distance_est = excluded.distance_est,
            x            = excluded.x,
            y            = excluded.y,
            last_seen    = excluded.last_seen,
            zone_since   = excluded.zone_since,
            read_count   = read_count + 1
        """,
        (epc, reader["id"], zone, rssi_dbm, distance, x, y, timestamp, timestamp, zone_since),
    )

    if prev_zone != zone:
        conn.execute(
            "INSERT INTO location_history (epc, from_zone, to_zone, reader_id, rssi_dbm, timestamp) VALUES (?,?,?,?,?,?)",
            (epc, prev_zone, zone, reader["id"], rssi_dbm, timestamp),
        )

    return {"distance": distance, "x": x, "y": y, "zone": zone, "prev_zone": prev_zone, "zone_since": zone_since}
