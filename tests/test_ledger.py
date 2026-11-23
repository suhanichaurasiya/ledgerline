from datetime import date

import pytest

from ledgerline import (
    AccountType,
    IdempotencyConflictError,
    Ledger,
    UnbalancedEntryError,
    UnknownAccountError,
)

D = date(2026, 1, 1)


@pytest.fixture
def ledger() -> Ledger:
    lg = Ledger()
    lg.open_account("cash", AccountType.ASSET)
    lg.open_account("revenue", AccountType.INCOME)
    return lg


def test_balanced_entry_updates_balances(ledger: Ledger) -> None:
    ledger.post(D, "sale", [("cash", 1_000), ("revenue", -1_000)])
    assert ledger.balance("cash") == 1_000
    assert ledger.normal_balance("revenue") == 1_000
    assert ledger.trial_balance() == 0


def test_unbalanced_entry_is_rejected_and_not_applied(ledger: Ledger) -> None:
    with pytest.raises(UnbalancedEntryError):
        ledger.post(D, "bad", [("cash", 1_000), ("revenue", -999)])
    assert ledger.balance("cash") == 0
    assert ledger.entries == ()


@pytest.mark.parametrize(
    "postings",
    [
        [("cash", 100)],
        [("cash", 0), ("revenue", 0)],
    ],
)
def test_degenerate_entries_rejected(ledger: Ledger, postings: list[tuple[str, int]]) -> None:
    with pytest.raises(UnbalancedEntryError):
        ledger.post(D, "bad", postings)


def test_float_amounts_rejected(ledger: Ledger) -> None:
    with pytest.raises(TypeError):
        ledger.post(D, "bad", [("cash", 10.5), ("revenue", -10.5)])  # type: ignore[list-item]


def test_unknown_account(ledger: Ledger) -> None:
    with pytest.raises(UnknownAccountError):
        ledger.post(D, "bad", [("cash", 1), ("nope", -1)])


def test_idempotent_replay_returns_original(ledger: Ledger) -> None:
    a = ledger.post(D, "sale", [("cash", 500), ("revenue", -500)], idempotency_key="k1")
    b = ledger.post(D, "sale", [("cash", 500), ("revenue", -500)], idempotency_key="k1")
    assert a.id == b.id
    assert ledger.balance("cash") == 500
    assert len(ledger.entries) == 1


def test_idempotency_key_conflict(ledger: Ledger) -> None:
    ledger.post(D, "sale", [("cash", 500), ("revenue", -500)], idempotency_key="k1")
    with pytest.raises(IdempotencyConflictError):
        ledger.post(D, "sale", [("cash", 600), ("revenue", -600)], idempotency_key="k1")
