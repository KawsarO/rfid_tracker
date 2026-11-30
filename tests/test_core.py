# Unit tests: config, distance/zone logic, reader workers, gates, printer, simulated reader.
import json
import threading
import time

import pytest

import config
import database
from conftest import reader
from services import location_engine, printer, reader_service
from services.distance_engine import rssi_to_distance, rssi_to_distance_ft
from services.readers import SimulatedReader

EPC = "E28011700000000000000001"
SQUARE = [[0, 0], [10, 0], [10, 10], [0, 10]]


# ── config ────────────────────────────────────────────────────────────────────
def write_cfg(tmp_path, **overrides):
    cfg = json.loads(config.CONFIG_PATH.read_text(encoding="utf-8"))
    cfg.update(overrides)
    path = tmp_path / "cfg.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return path


def test_sample_config_loads():
    cfg = config.load_facility(config.CONFIG_PATH, simulate=False)
    assert {z["name"] for z in cfg["zones"]} >= {"Receiving Bay", "Zone A"}
    assert all(g["reader"] in {r["id"] for r in cfg["readers"]} for g in cfg["gates"])


def test_config_rejects_unknown_reader_type(tmp_path):
    path = write_cfg(tmp_path, readers=[{"id": "r1", "type": "laser-beam"}], gates=[])
    with pytest.raises(ValueError, match="unknown type"):
        config.load_facility(path, simulate=False)


def test_config_rejects_gate_with_unknown_reader(tmp_path):
    path = write_cfg(tmp_path, gates=[{"id": "g1", "reader": "nope"}])
    with pytest.raises(ValueError, match="unknown reader"):
        config.load_facility(path, simulate=False)


def test_simulate_flag_forces_mock_hardware():
    cfg = config.load_facility(config.CONFIG_PATH, simulate=True)
    assert {r["type"] for r in cfg["readers"]} == {"simulated"}
    assert {p["type"] for p in cfg["printers"]} == {"mock"}


# ── distance & zones ──────────────────────────────────────────────────────────
def test_distance_model():
    assert rssi_to_distance_ft(-60, -60, 2.5) == pytest.approx(1.0)
    assert rssi_to_distance_ft(-85, -60, 2.5) == pytest.approx(10.0)
    assert rssi_to_distance(0) == "Unknown" and rssi_to_distance(-120) == "Unknown"


def test_point_in_polygon():
    assert location_engine.is_point_in_polygon(5, 5, SQUARE)
    assert not location_engine.is_point_in_polygon(15, 5, SQUARE)
    assert not location_engine.is_point_in_polygon(5, -1, SQUARE)


def test_zone_for_point_uses_config_zones():
    assert location_engine.zone_for_point(160, 150) == "Receiving Bay"
    assert location_engine.zone_for_point(999, 599) is None


def test_unknown_rssi_places_tag_on_reader():
    r = reader("reader-02")
    assert location_engine.calculate_tag_xy(EPC, r, None) == (r["x"], r["y"])


def test_zone_history_only_written_on_change(db):
    conn = database.get_conn()
    for rid in ("reader-01", "reader-01", "reader-02"):
        location_engine.update_location(conn, EPC, reader(rid), "External 1", -55.0, database.now_iso())
    conn.commit()
    rows = conn.execute("SELECT from_zone, to_zone FROM location_history WHERE epc=? ORDER BY id", (EPC,)).fetchall()
    assert [tuple(r) for r in rows] == [(None, "Receiving Bay"), ("Receiving Bay", "Zone A")]
    conn.close()


# ── reader workers ────────────────────────────────────────────────────────────
TAG = {"epc": EPC, "rssi_dbm": -55.0, "antenna": "External 1", "read_count": 1}


def test_store_reads_failure_does_not_deadlock(db, monkeypatch):
    """Regression: an error inside the DB transaction used to deadlock on DB_LOCK forever."""
    def boom(*a, **k):
        raise RuntimeError("simulated failure")
    monkeypatch.setattr(reader_service, "update_location", boom)

    raised = []

    def run():
        try:
            reader_service.store_reads([TAG], reader("reader-01"), database.now_iso())
        except RuntimeError:
            raised.append(True)

    t = threading.Thread(target=run)
    t.start()
    t.join(5)
    assert not t.is_alive(), "store_reads hung"
    assert raised == [True]
    database.log_event("INFO", "test", "still works")  # the lock is free again
    conn = database.get_conn()
    assert conn.execute("SELECT COUNT(*) FROM tag_reads").fetchone()[0] == 0  # rolled back
    assert conn.execute("SELECT COUNT(*) FROM system_events WHERE level='ERROR'").fetchone()[0] == 1
    conn.close()


def test_store_reads_persists_and_publishes(db, monkeypatch):
    sent = []
    monkeypatch.setattr(reader_service.events, "_publisher", sent.append)
    enriched, _ = reader_service.store_reads([TAG], reader("reader-02"), database.now_iso())
    assert enriched[0]["zone"] == "Zone A"
    assert sent[0]["type"] == "tag_reads"


def test_worker_stops_promptly_and_backs_off(db):
    calls = []

    class Flaky:
        def read_tags(self):
            calls.append(time.monotonic())
            raise ConnectionError("reader offline")

    stop = threading.Event()
    t = threading.Thread(target=reader_service.poll_reader, args=(reader("reader-01"), Flaky(), stop))
    t.start()
    time.sleep(1.5)
    stop.set()
    t.join(2)
    assert not t.is_alive()
    assert len(calls) == 2  # t=0, retry after 1 s; the next retry would wait 2 s more


# ── gates ─────────────────────────────────────────────────────────────────────
def gate_read(epc=EPC, reader_id="reader-06"):
    return reader_service.store_reads([{**TAG, "epc": epc}], reader(reader_id), database.now_iso())[1]


def test_exit_gate_alerts_when_not_checked_out_and_debounces(db):
    first = gate_read()
    assert [a["kind"] for a in first] == ["gate_out", "gate_alert"]
    assert "unregistered" in first[1]["detail"]
    assert gate_read() == []  # still in the gate field: debounced


def test_exit_gate_no_alert_when_checked_out(db):
    conn = database.get_conn()
    conn.execute("INSERT INTO assets (epc, asset_name, status) VALUES (?, 'Cart 1', 'checked_out')", (EPC,))
    conn.commit()
    conn.close()
    assert [a["kind"] for a in gate_read()] == ["gate_out"]


def test_entry_gate_logs_gate_in(db):
    assert [a["kind"] for a in gate_read(reader_id="reader-05")] == ["gate_in"]


def test_non_gate_reader_logs_nothing(db):
    assert gate_read(reader_id="reader-02") == []


# ── printer ───────────────────────────────────────────────────────────────────
def test_zpl_strips_control_characters_and_encodes_epc():
    zpl = printer.build_zpl({"epc": EPC, "asset_name": "Bad^XZ~name", "barcode": "B-1"}, copies=2, encode_rfid=True)
    assert "^FDBad XZ name^FS" in zpl
    assert f"^RFW,H^FD{EPC}^FS" in zpl and "^PQ2" in zpl
    assert zpl.count("^XZ") == 1


def test_file_printer_writes_label(db, tmp_path):
    out = printer._send({"type": "file", "path": "labels"}, "^XA^XZ", EPC)
    assert (tmp_path / "labels").exists() and out["file"].endswith(".zpl")


def test_mock_printer_is_dry_run():
    assert printer._send({"type": "mock"}, "^XA^XZ", EPC) == {"dry_run": True}


# ── simulated reader ──────────────────────────────────────────────────────────
def test_simulated_reader_memory_roundtrip():
    sim = SimulatedReader(reader("reader-01"))
    assert sim.write_user_memory(EPC, b"HELLO")["success"]
    assert sim.read_user_memory(EPC, 16) == b"HELLO"
    for tag in sim.read_tags():
        assert set(tag) == {"epc", "rssi_dbm", "antenna", "read_count"} and -100 < tag["rssi_dbm"] < 0
