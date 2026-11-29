from __future__ import annotations

from fastapi.testclient import TestClient

from ledgerline import JournalEntry
from ledgerline.api import create_app
from ledgerline.ledger import AccountType, InMemoryStore, PersistenceError


def test_metrics_use_route_templates_and_track_ledger_health() -> None:
    c = TestClient(create_app())
    cid = c.post("/cards", json={"credit_limit": 10_000}).json()["id"]
    c.get(f"/cards/{cid}")
    c.get("/cards/does-not-exist")

    body = c.get("/metrics").text
    assert 'route="/cards/{card_id}",status="200"' in body
    assert 'route="/cards/{card_id}",status="404"' in body
    assert cid not in body  # raw IDs never become labels
    assert "ledgerline_trial_balance_cents 0.0" in body
    assert "ledgerline_store_up 1.0" in body
    assert "ledgerline_http_request_duration_seconds_bucket" in body


def test_request_id_is_echoed_or_generated() -> None:
    c = TestClient(create_app())
    assert c.get("/health", headers={"X-Request-ID": "abc123"}).headers["X-Request-ID"] == "abc123"
    assert len(c.get("/health").headers["X-Request-ID"]) == 32


def test_ready_reports_healthy_in_memory() -> None:
    c = TestClient(create_app())
    r = c.get("/ready")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "store": True, "balanced": True}


class _DownStore(InMemoryStore):
    """A store whose database has gone away."""

    def append(self, entry: JournalEntry) -> None:
        raise PersistenceError("database unavailable")

    def save_account(self, name: str, type_: AccountType) -> None:
        raise PersistenceError("database unavailable")

    def ping(self) -> bool:
        return False


def test_store_outage_returns_503_and_fails_readiness() -> None:
    c = TestClient(create_app(_DownStore()))
    assert c.get("/ready").status_code == 503
    assert c.get("/health").status_code == 200  # still alive, just not ready
    r = c.post("/cards", json={"credit_limit": 10_000})
    assert r.status_code == 503
    assert r.json()["error"] == "unavailable"
    assert "ledgerline_store_up 0.0" in c.get("/metrics").text
