# Shared fixtures. Environment is set before any backend module is imported.
import os
import tempfile

os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "import.db"))
os.environ["READERS_ENABLED"] = "0"   # API tests drive store_reads() directly; no background threads
os.environ["API_KEY"] = ""
os.environ["SIMULATE"] = "0"
# Pin everything the tests depend on, so a developer's .env cannot change the results.
os.environ["RFID_CONFIG"] = os.path.join(os.path.dirname(__file__), "..", "backend", "facility_config.json")
os.environ.update(GATE_DEBOUNCE_SECONDS="30", MAX_BACKOFF_SECONDS="60",
                  STALE_TAG_SECONDS="300", READS_HISTORY_HOURS="24")

import pytest

import api  # noqa: E402 — import once with the real paths, before tests patch PROJECT_ROOT
import config
import database
from services import gates


@pytest.fixture
def db(tmp_path, monkeypatch):
    """A fresh SQLite file per test."""
    monkeypatch.setattr(database, "DB_FILE", tmp_path / "test.db")
    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
    gates._last_pass.clear()
    database.init_db()
    return database


@pytest.fixture
def client(db):
    from fastapi.testclient import TestClient
    with TestClient(api.app) as c:
        yield c


def reader(reader_id: str) -> dict:
    return config.find("readers", reader_id)
