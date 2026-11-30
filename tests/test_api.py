# API tests: assets & barcodes, scans, check-in/out, printing, tag memory, auth, WebSocket.
import config
import database
from conftest import reader
from services import reader_service

EPC = "E28011700000000000000002"
TAG = {"epc": EPC, "rssi_dbm": -55.0, "antenna": "External 1", "read_count": 1}


def register(client, **extra):
    return client.post("/register-asset", json={"epc": EPC.lower(), "asset_name": "Cart 2", "barcode": "ASSET-0002", **extra})


def test_facility_endpoint_hides_hardware_addresses(client):
    fac = client.get("/api/facility").json()
    assert fac["facility"]["name"] == "Demo Facility"
    assert all("host" not in r for r in fac["readers"])
    assert {g["id"] for g in fac["gates"]} == {"north-gate", "south-gate"}


def test_register_and_lookup_by_barcode_and_epc(client):
    assert register(client).json() == {"success": True, "epc": EPC}
    assert client.get("/lookup/ASSET-0002").json()["epc"] == EPC
    assert client.get(f"/lookup/{EPC.lower()}").json()["asset_name"] == "Cart 2"
    assert client.get("/lookup/NOPE").status_code == 404


def test_duplicate_barcode_is_rejected(client):
    register(client)
    r = client.post("/register-asset", json={"epc": "E28011700000000000000003", "barcode": "ASSET-0002"})
    assert r.status_code == 409


def test_reregister_keeps_custody_status(client):
    register(client)
    client.post("/check-out", json={"code": "ASSET-0002", "actor": "sam"})
    register(client, asset_name="Cart 2b")
    assert client.get("/lookup/ASSET-0002").json()["status"] == "checked_out"


def test_scan_lookup_and_custody_workflow(client):
    register(client)
    assert client.post("/scans", json={"code": "ZZZ"}).json()["found"] is False

    out = client.post("/scans", json={"code": "ASSET-0002", "action": "check_out", "actor": "sam"}).json()
    assert out["asset"]["status"] == "checked_out" and out["asset"]["custodian"] == "sam"
    back = client.post("/check-in", json={"code": "ASSET-0002"}).json()
    assert back["asset"]["status"] == "checked_in"

    kinds = [a["kind"] for a in client.get("/activity").json()]
    assert kinds[:3] == ["check_in", "check_out", "scan"]
    assert client.post("/check-out", json={"code": "missing"}).status_code == 404
    assert client.post("/scans", json={"code": "ASSET-0002", "action": "delete"}).status_code == 422


def test_print_label_mock_printer(client):
    register(client)
    r = client.post("/print", json={"code": "ASSET-0002", "printer_id": "printer-mock", "copies": 2}).json()
    assert r["success"] and r["dry_run"] and "^BCN" in r["zpl"] and "^PQ2" in r["zpl"]
    assert client.post("/print", json={"code": "not-hex-and-unknown"}).status_code == 404
    assert client.post("/print", json={"code": EPC, "copies": 0}).status_code == 422
    assert client.post("/print", json={"code": EPC, "printer_id": "printer-zebra"}).status_code == 404  # disabled


def test_tag_memory_roundtrip_and_validation(client):
    assert client.post("/write-tag", json={"epc": EPC, "user_memory": "WO-1", "reader_id": "reader-01"}).json()["success"]
    assert client.get("/read-tag-memory", params={"epc": EPC, "reader_id": "reader-01"}).json()["text"] == "WO-1"
    assert client.post("/write-tag", json={"epc": "ABC", "user_memory": "x"}).status_code == 422       # odd-length hex
    assert client.post("/write-tag", json={"epc": EPC, "user_memory": "Größe"}).status_code == 422     # non-ASCII
    assert client.post("/write-tag", json={"user_memory": "x"}).status_code == 422                     # EPC required
    assert client.post("/write-tag", json={"epc": EPC, "user_memory": "x", "reader_id": "nope"}).status_code == 404


def test_api_key_guards_writes(client, monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "s3cret")
    assert register(client).status_code == 401
    assert client.post("/register-asset", headers={"X-API-Key": "wrong"}, json={"epc": EPC}).status_code == 401
    assert client.post("/register-asset", headers={"X-API-Key": "s3cret"}, json={"epc": EPC}).status_code == 200
    assert client.get("/assets").status_code == 200  # reads stay open
    assert client.get("/api/facility").json()["auth_required"] is True


def test_stats_and_readers_reflect_reads(client):
    reader_service.store_reads([TAG], reader("reader-02"), database.now_iso())
    reader_service._heartbeat("reader-02", database.now_iso())
    stats = client.get("/stats").json()
    assert stats["active_tags"] == 1 and stats["active_readers"] == 1
    assert {"zone": "Zone A", "tag_count": 1} in stats["zones"]
    online = {r["id"]: r["online"] for r in client.get("/readers").json()}
    assert online["reader-02"] and not online["reader-03"] and not online["reader-turck-example"]


def test_websocket_snapshot_and_live_activity(client):
    reader_service.store_reads([TAG], reader("reader-02"), database.now_iso())
    with client.websocket_connect("/ws/live") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "tag_reads" and snap["data"][0]["epc"] == EPC
        assert ws.receive_json()["type"] == "activity"
        client.post("/scans", json={"code": "ZZZ"})
        msg = ws.receive_json()
        assert msg["type"] == "activity" and msg["data"][0]["kind"] == "scan"


def test_pages_served(client):
    assert client.get("/").status_code == 200
    assert client.get("/facility-map").status_code == 200
    assert client.get("/static/dashboard.jsx").status_code == 200
