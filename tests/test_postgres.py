"""PostgreSQL store tests. Skipped unless LEDGERLINE_TEST_DATABASE_URL is set.

CI runs these against a real Postgres service container.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date

import pytest
from fastapi.testclient import TestClient

from ledgerline import AccountType, Ledger, PersistenceError
from ledgerline.api import create_app

DSN = os.environ.get("LEDGERLINE_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="LEDGERLINE_TEST_DATABASE_URL not set")

if DSN:
    import psycopg

    from ledgerline.postgres import PostgresStore


@pytest.fixture
def dsn() -> Iterator[str]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS postings, journal_entries, accounts CASCADE")
    yield DSN


def _ledger_with_accounts(dsn: str) -> Ledger:
    ledger = Ledger(PostgresStore(dsn))
    ledger.open_account("cash", AccountType.ASSET)
    ledger.open_account("income", AccountType.INCOME)
    return ledger


def test_balances_survive_a_restart(dsn: str) -> None:
    ledger = _ledger_with_accounts(dsn)
    ledger.post(date(2026, 1, 1), "sale", [("cash", 1_250), ("income", -1_250)], "k1")
    ledger.post(date(2026, 1, 2), "sale", [("cash", 300), ("income", -300)])

    restarted = Ledger(PostgresStore(dsn))
    assert restarted.balance("cash") == 1_550
    assert restarted.normal_balance("income") == 1_550
    assert restarted.trial_balance() == 0
    assert restarted.entry_count == 2
    # idempotency survives the restart too: the retry returns the original entry
    original = ledger.find("k1")
    replay = restarted.post(date(2026, 1, 1), "sale", [("cash", 1_250), ("income", -1_250)], "k1")
    assert original is not None and replay.id == original.id
    assert restarted.entry_count == 2


def test_database_rejects_unbalanced_entries(dsn: str) -> None:
    _ledger_with_accounts(dsn)
    with (
        psycopg.connect(dsn) as conn,
        pytest.raises(psycopg.errors.CheckViolation, match="unbalanced"),
    ):
        conn.execute(
            "INSERT INTO journal_entries (id, effective, description) "
            "VALUES ('00000000-0000-0000-0000-000000000001', '2026-01-01', 'bad')"
        )
        conn.execute(
            "INSERT INTO postings VALUES "
            "('00000000-0000-0000-0000-000000000001', 0, 'cash', 500), "
            "('00000000-0000-0000-0000-000000000001', 1, 'income', -499)"
        )
        conn.commit()


def test_journal_is_append_only(dsn: str) -> None:
    ledger = _ledger_with_accounts(dsn)
    ledger.post(date(2026, 1, 1), "sale", [("cash", 100), ("income", -100)])
    with psycopg.connect(dsn, autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"):
            conn.execute("UPDATE postings SET amount = 1")
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"):
            conn.execute("DELETE FROM journal_entries")


def test_idempotency_key_is_unique_in_the_database(dsn: str) -> None:
    ledger = _ledger_with_accounts(dsn)
    ledger.post(date(2026, 1, 1), "sale", [("cash", 100), ("income", -100)], "dup")
    # a second process that doesn't know about the key still can't reuse it
    stale = Ledger(PostgresStore(dsn))
    stale._by_key.clear()
    with pytest.raises(PersistenceError, match="rejected"):
        stale.post(date(2026, 1, 1), "sale", [("cash", 100), ("income", -100)], "dup")
    assert Ledger(PostgresStore(dsn)).entry_count == 1


def test_writes_use_serializable_isolation(dsn: str) -> None:
    store = PostgresStore(dsn)
    level = store._run(lambda conn: conn.execute("SHOW transaction_isolation").fetchone())
    assert level == ("serializable",)


def test_store_reconnects_after_connection_loss(dsn: str) -> None:
    store = PostgresStore(dsn)
    assert store._conn is not None
    store._conn.close()
    assert store.ping()


def test_api_ready_and_books_survive_restart(dsn: str) -> None:
    c = TestClient(create_app(PostgresStore(dsn)))
    assert c.get("/ready").json() == {"status": "ready", "store": True, "balanced": True}
    cid = c.post("/cards", json={"credit_limit": 100_000, "opened": "2026-01-01"}).json()["id"]
    auth = c.post(f"/cards/{cid}/authorizations", json={"merchant": "Coffee", "amount": 650})
    c.post(f"/cards/{cid}/authorizations/{auth.json()['id']}/capture")

    restarted = TestClient(create_app(PostgresStore(dsn)))
    balances = restarted.get("/ledger/accounts").json()
    assert balances[f"card:{cid}:receivable"] == 650
    assert restarted.get("/ledger/trial-balance").json() == {"total": 0, "balanced": True}
