# Unit tests for the Turck inventory parser (services/parser.py)
from services.parser import parse_inventory_response, parse_rssi

# Synthetic 96-bit EPCs
EPC_1 = "300000000000000000000001"
EPC_2 = "E28011700000000000000ABC"
EPC_3 = "ABCDEF0123456789ABCDEF01"


def make_block(epc_hex: str, rssi_lsb=180, rssi_msb=253, antenna=4, reads=1):
    """Build a 20-byte tag block in the layout parser.py reads."""
    epc_bytes = [int(epc_hex[i:i + 2], 16) for i in range(0, 24, 2)]
    # bytes 14-15 RSSI, 16-17 read count, 18 antenna (the layout parser.py reads)
    return [16, 1] + epc_bytes + [rssi_lsb, rssi_msb, reads, 0, antenna, 0]


def test_parse_rssi_negative():
    # MSB=252, LSB=253 -> raw 0xFCFD -> -771 tenths -> -77.1 dBm
    assert parse_rssi(253, 252) == -77.1


def test_parse_rssi_strong():
    assert -70 < parse_rssi(118, 253) < -60


def test_single_tag():
    result = parse_inventory_response({"data": make_block(EPC_1, antenna=4, reads=7)})
    assert len(result) == 1
    assert result[0]["epc"] == EPC_1
    assert result[0]["antenna"] == "External 1"
    assert result[0]["read_count"] == 7


def test_three_tags():
    data = make_block(EPC_1) + make_block(EPC_2) + make_block(EPC_3)
    result = parse_inventory_response({"data": data})
    assert [r["epc"] for r in result] == [EPC_1, EPC_2, EPC_3]
    assert all(r["rssi_dbm"] < 0 for r in result)


def test_deduplication():
    """Duplicate EPCs in one scan are reported once."""
    assert len(parse_inventory_response({"data": make_block(EPC_1) + make_block(EPC_1)})) == 1


def test_unknown_antenna_number():
    assert parse_inventory_response({"data": make_block(EPC_1, antenna=9)})[0]["antenna"] == "Ant 9"


def test_empty_and_truncated_response():
    assert parse_inventory_response({"data": []}) == []
    assert parse_inventory_response({}) == []
    assert parse_inventory_response({"data": make_block(EPC_1)[:15]}) == []
