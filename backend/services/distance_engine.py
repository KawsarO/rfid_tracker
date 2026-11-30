# distance_engine.py — Convert RSSI (dBm) to a distance estimate.
#
# Log-Distance Path Loss model:
#   d = 10 ^ ((RSSI_AT_1FT - RSSI) / (10 * PATH_LOSS_EXPONENT))
#
# Calibrate per site in facility_config.json -> "distance":
#   rssi_at_one_foot   — average RSSI with a tag held 1 ft from the antenna.
#   path_loss_exponent — 2.0 free space, 2.5 light obstruction, 3.0+ dense metal/shelving.
#
# RSSI ranging indoors has ±30-50% error from multipath; treat results as zone-level.

import math

from config import FACILITY


def rssi_to_distance_ft(rssi_dbm: float, rssi_at_one_foot: float = None, path_loss_exponent: float = None):
    """Distance in feet, or None for invalid readings (>= 0 dBm or < -100 dBm)."""
    if rssi_dbm is None or rssi_dbm >= 0 or rssi_dbm < -100:
        return None
    ref = FACILITY["distance"]["rssi_at_one_foot"] if rssi_at_one_foot is None else rssi_at_one_foot
    n = FACILITY["distance"]["path_loss_exponent"] if path_loss_exponent is None else path_loss_exponent
    return math.pow(10, (ref - rssi_dbm) / (10.0 * n))


def format_distance(distance_ft) -> str:
    if distance_ft is None:
        return "Unknown"
    if distance_ft < 1.0:
        return f"{distance_ft * 12:.0f} in"
    return f"{distance_ft:.1f} ft"


def rssi_to_distance(rssi_dbm: float) -> str:
    """Human-readable distance such as '4.0 ft', '8 in' or 'Unknown'."""
    return format_distance(rssi_to_distance_ft(rssi_dbm))
