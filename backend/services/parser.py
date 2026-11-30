# parser.py — Parse raw Turck reader byte arrays into structured data
# Based on Turck TN-UHF manual section 7.11.3
#
# 20-byte block layout per tag:
#   Byte  0-1  : Flags / reserved
#   Byte  2-13 : EPC (12 bytes = 96-bit EPC-96)
#   Byte 14-15 : RSSI (signed int16, little-endian, units = tenths of dBm)
#   Byte 16-17 : Read count (unsigned int16, little-endian)
#   Byte 18    : Antenna number (0-7)
#   Byte 19    : Reserved / padding
#
# NOTE: an older revision documented antenna at 16-17 and count at 18-19. The
# offsets below match the code that ran against hardware; verify with
# scripts/antenna_check.py on your reader and adjust here if antennas look wrong.

BLOCK_SIZE     = 20
EPC_START      = 2
EPC_END        = 14
RSSI_OFFSET    = 14
COUNT_OFFSET   = 16
ANTENNA_OFFSET = 18


def parse_rssi(lsb: int, msb: int) -> float:
    """
    Decode a little-endian signed 16-bit integer into a dBm float.

    The hardware stores RSSI as fixed-point in tenths of a dBm.
    Two's-complement conversion handles negative values (RSSI is always < 0).

    Example: lsb=0x38, msb=0xFF → raw=0xFF38=65336 → 65336-65536=-200 → -20.0 dBm
    """
    raw = (msb << 8) | lsb
    if raw >= 0x8000:          # sign bit set → negative number
        raw -= 0x10000
    return raw / 10.0


def parse_read_count(lsb: int, msb: int) -> int:
    """
    Decode a little-endian unsigned 16-bit read counter from bytes 16-17.
    Kept separate from parse_rssi for clarity even though the math is similar.
    """
    return (msb << 8) | lsb


def parse_epc(data: list) -> str:
    """Convert a list of byte integers to an uppercase hex EPC string."""
    return "".join(f"{b:02X}" for b in data)


ANTENNA_MAP = {
    0: "RHCP",
    1: "LHCP",
    2: "Horizontal",
    3: "Vertical",
    4: "External 1",
    5: "External 2",
    6: "External 3",
    7: "External 4",
}


def parse_inventory_response(response_json: dict) -> list:
    """
    Parse the raw byte array from GET /api/v1/rfid/inventory.

    Each tag occupies a fixed 20-byte block in the flat 'data' array.
    Within one scan, duplicate EPCs are deduplicated (keep first occurrence).

    Returns a list of dicts:
        [{"epc": str, "rssi_dbm": float, "antenna": str, "read_count": int}, ...]
    """
    tags = []
    raw = response_json.get("data", [])
    if not raw:
        return tags

    seen_epcs: set = set()

    for i in range(len(raw) // BLOCK_SIZE):
        b = raw[i * BLOCK_SIZE : (i + 1) * BLOCK_SIZE]

        epc = parse_epc(b[EPC_START:EPC_END])
        if epc in seen_epcs:
            continue
        seen_epcs.add(epc)

        ant_num = b[ANTENNA_OFFSET]
        tags.append(
            {
                "epc":        epc,
                "rssi_dbm":   parse_rssi(b[RSSI_OFFSET], b[RSSI_OFFSET + 1]),
                "antenna":    ANTENNA_MAP.get(ant_num, f"Ant {ant_num}"),
                "read_count": parse_read_count(b[COUNT_OFFSET], b[COUNT_OFFSET + 1]),
            }
        )

    return tags