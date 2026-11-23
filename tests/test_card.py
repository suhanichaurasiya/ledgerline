from datetime import date
from decimal import Decimal

import pytest

from ledgerline import AuthStatus, CardTerms, CreditCard, Declined, InvalidOperation, Ledger
from ledgerline.card import FEE_INCOME, INTEREST_INCOME

OPEN = date(2026, 1, 1)


@pytest.fixture
def card() -> CreditCard:
    return CreditCard(Ledger(), CardTerms(credit_limit=100_000), opened=OPEN)


def reconcile(card: CreditCard) -> None:
    for s in card.statements:
        assert s.closing_balance == (
            s.opening_balance + s.purchases - s.payments_and_credits + s.interest + s.fees
        )
    assert card.ledger.trial_balance() == 0


# ----- authorizations -----
def test_hold_reduces_available_credit_without_posting(card: CreditCard) -> None:
    card.authorize("Coffee", 500)
    assert card.available_credit == 99_500
    assert card.balance == 0
    assert card.ledger.entries == ()


def test_decline_over_limit(card: CreditCard) -> None:
    card.authorize("TV", 90_000)
    with pytest.raises(Declined) as exc:
        card.authorize("Sofa", 10_001)
    assert exc.value.reason == "insufficient_credit"


def test_authorize_idempotency(card: CreditCard) -> None:
    a = card.authorize("Coffee", 500, idempotency_key="abc")
    b = card.authorize("Coffee", 500, idempotency_key="abc")
    assert a.id == b.id
    assert card.pending_holds == 500
    with pytest.raises(InvalidOperation):
        card.authorize("Coffee", 900, idempotency_key="abc")


def test_capture_posts_and_releases_hold(card: CreditCard) -> None:
    a = card.authorize("Coffee", 500)
    card.capture(a.id)
    assert card.balance == 500
    assert card.pending_holds == 0
    assert card.available_credit == 99_500


def test_partial_capture_releases_remainder(card: CreditCard) -> None:
    a = card.authorize("Hotel", 30_000)
    card.capture(a.id, 22_500)
    assert card.balance == 22_500
    assert card.available_credit == 77_500


def test_double_capture_is_idempotent(card: CreditCard) -> None:
    a = card.authorize("Coffee", 500)
    card.capture(a.id)
    card.capture(a.id)
    assert card.balance == 500


def test_over_capture_rejected(card: CreditCard) -> None:
    a = card.authorize("Coffee", 500)
    with pytest.raises(InvalidOperation):
        card.capture(a.id, 501)


def test_void(card: CreditCard) -> None:
    a = card.authorize("Coffee", 500)
    card.void(a.id)
    assert a.status is AuthStatus.VOIDED
    assert card.available_credit == 100_000
    with pytest.raises(InvalidOperation):
        card.capture(a.id)


def test_refund_bounds(card: CreditCard) -> None:
    a = card.authorize("Shoes", 10_000)
    card.capture(a.id)
    card.refund(a.id, 4_000)
    card.refund(a.id, 6_000)
    assert card.balance == 0
    with pytest.raises(InvalidOperation):
        card.refund(a.id, 1)


def test_payment_idempotency(card: CreditCard) -> None:
    card.capture(card.authorize("Shoes", 10_000).id)
    card.pay(3_000, idempotency_key="p1")
    card.pay(3_000, idempotency_key="p1")
    assert card.balance == 7_000


# ----- statements & interest -----
def test_paid_in_full_never_accrues_interest(card: CreditCard) -> None:
    for _ in range(4):
        card.capture(card.authorize("Groceries", 20_000).id)
        (stmt,) = card.advance(30)
        assert stmt.interest == 0
        card.pay(stmt.closing_balance)
    assert card.ledger.normal_balance(INTEREST_INCOME) == 0
    reconcile(card)


def test_carrying_a_balance_accrues_daily_interest() -> None:
    terms = CardTerms(credit_limit=1_000_000, purchase_apr=Decimal("0.365"))  # 0.1%/day
    card = CreditCard(Ledger(), terms, opened=OPEN)
    card.capture(card.authorize("Rent", 100_000).id)
    (s1,) = card.advance(30)
    card.advance(1)
    card.pay(s1.minimum_payment)  # minimum only -> grace lost after due date
    (s2,) = card.advance(29)
    # Statement 1 closes 1/30, due 2/24. Grace is lost from 2/25, so interest
    # accrues for 5 days (2/25 - 3/1) at 0.1% on $975.00 = 487.5 cents,
    # which banker's rounding takes to 488.
    assert s1.due_date == date(2026, 2, 24)
    assert s2.period_end == date(2026, 3, 1)
    assert s2.interest == 488
    reconcile(card)


def test_minimum_payment_floor_and_cap(card: CreditCard) -> None:
    card.capture(card.authorize("Snack", 1_000).id)
    (stmt,) = card.advance(30)
    assert stmt.minimum_payment == 1_000  # can't exceed the balance
    card.pay(1_000)
    card.capture(card.authorize("Laptop", 90_000).id)
    (stmt,) = card.advance(30)
    assert stmt.minimum_payment == 2_500  # $25 floor beats 1%


def test_late_fee_capped_at_minimum_due(card: CreditCard) -> None:
    card.capture(card.authorize("Snack", 1_000).id)
    card.advance(30)
    (stmt,) = card.advance(30)  # never pays
    assert stmt.fees == 1_000  # $30 fee capped at the $10 minimum
    assert card.ledger.normal_balance(FEE_INCOME) == 1_000
    reconcile(card)


def test_on_time_minimum_payment_avoids_late_fee(card: CreditCard) -> None:
    card.capture(card.authorize("Laptop", 80_000).id)
    (s1,) = card.advance(30)
    card.advance(10)
    card.pay(s1.minimum_payment)
    (s2,) = card.advance(20)
    assert s2.fees == 0
    assert card.grace_active is False
    reconcile(card)


def test_grace_period_is_restored_after_paying_in_full(card: CreditCard) -> None:
    card.capture(card.authorize("Laptop", 80_000).id)
    (s1,) = card.advance(30)
    card.pay(s1.minimum_payment)
    (s2,) = card.advance(30)
    assert not card.grace_active
    card.pay(s2.closing_balance)
    card.advance(30)
    assert card.grace_active
    reconcile(card)


def test_cannot_go_back_in_time(card: CreditCard) -> None:
    with pytest.raises(InvalidOperation):
        card.advance(-1)
