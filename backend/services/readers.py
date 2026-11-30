# readers.py — Reader adapters. One small class per hardware family.
#
# To support new hardware, subclass ReaderClient, implement read_tags() (and the
# memory methods if the reader can encode tags), then add it to READER_CLASSES
# and to READER_TYPES in config.py.
#
# Every adapter returns tags as:
#   {"epc": "E280...", "rssi_dbm": -61.5, "antenna": "External 1", "read_count": 1}

import random
import threading

import requests

from config import FACILITY
from services.parser import parse_inventory_response

MEMORY_BANK_USER = 3


def epc_bytes(epc: str) -> list:
    return [int(epc[i:i + 2], 16) for i in range(0, len(epc), 2)]


class ReaderClient:
    def __init__(self, cfg: dict):
        self.cfg = cfg

    def read_tags(self) -> list:
        raise NotImplementedError

    def write_user_memory(self, epc: str, data: bytes) -> dict:
        raise NotImplementedError(f"{type(self).__name__} cannot write tag memory")

    def read_user_memory(self, epc: str, length: int) -> bytes:
        raise NotImplementedError(f"{type(self).__name__} cannot read tag memory")


class TurckHttpReader(ReaderClient):
    """Turck TN-UHF readers over their REST API (see services/parser.py for the byte layout)."""

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.base = f"http://{cfg['host']}:{cfg['port']}/api/v1/rfid"

    def read_tags(self) -> list:
        r = requests.get(f"{self.base}/inventory", params={"timeout": self.cfg["timeout_ms"]}, timeout=10)
        r.raise_for_status()
        return parse_inventory_response(r.json())

    def write_user_memory(self, epc: str, data: bytes) -> dict:
        body = {
            "data": epc_bytes(epc) + list(data),
            "memoryArea": MEMORY_BANK_USER,
            "address": 0,
            "sizeOfUid": len(epc) // 2,
            "timeout": 1000,
        }
        r = requests.post(f"{self.base}/writeandverify", json=body, timeout=10)
        r.raise_for_status()
        result = r.json()
        return {"success": result.get("errorCode", 1) == 0, "raw": result}

    def read_user_memory(self, epc: str, length: int) -> bytes:
        body = {
            "length": length,
            "memoryArea": MEMORY_BANK_USER,
            "address": 0,
            "sizeOfUid": len(epc) // 2,
            "timeout": 1000,
            "data": epc_bytes(epc),
        }
        r = requests.post(f"{self.base}/read", json=body, timeout=10)
        r.raise_for_status()
        return bytes(r.json().get("data", []))


class _SimWorld:
    """Shared fake facility: each simulated tag sits at one simulated reader and wanders."""

    def __init__(self, reader_ids: list, sim: dict):
        self.rng = random.Random(sim.get("seed", 42))
        self.move_probability = sim.get("move_probability", 0.08)
        self.reader_ids = reader_ids
        self.tags = {f"E28011700000{i:012X}": self.rng.choice(reader_ids) for i in range(1, sim.get("tag_count", 12) + 1)}
        self.memory = {}
        self.lock = threading.Lock()

    def read(self, reader_id: str, antennas: list) -> list:
        with self.lock:
            for epc in self.tags:
                if self.rng.random() < self.move_probability:
                    self.tags[epc] = self.rng.choice(self.reader_ids)
            return [
                {
                    "epc": epc,
                    "rssi_dbm": round(self.rng.uniform(-75.0, -50.0), 1),
                    "antenna": self.rng.choice(antennas),
                    "read_count": self.rng.randint(1, 5),
                }
                for epc, at in self.tags.items() if at == reader_id
            ]


_world = None
_world_lock = threading.Lock()


def _get_world() -> _SimWorld:
    global _world
    with _world_lock:
        if _world is None:
            ids = [r["id"] for r in FACILITY["readers"] if r["type"] == "simulated" and r.get("enabled", True)]
            _world = _SimWorld(ids, FACILITY["simulation"])
        return _world


class SimulatedReader(ReaderClient):
    """No hardware needed. Tags move between simulated readers so zones and gates change."""

    def read_tags(self) -> list:
        antennas = list(self.cfg.get("antenna_zones") or {}) or ["External 1"]
        return _get_world().read(self.cfg["id"], antennas)

    def write_user_memory(self, epc: str, data: bytes) -> dict:
        _get_world().memory[epc] = bytes(data)
        return {"success": True, "raw": {"simulated": True}}

    def read_user_memory(self, epc: str, length: int) -> bytes:
        return _get_world().memory.get(epc, b"")[:length]


READER_CLASSES = {"simulated": SimulatedReader, "turck_http": TurckHttpReader}
_clients = {}


def get_client(reader: dict) -> ReaderClient:
    if reader["id"] not in _clients:
        _clients[reader["id"]] = READER_CLASSES[reader["type"]](reader)
    return _clients[reader["id"]]
