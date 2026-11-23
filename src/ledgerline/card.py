"""Credit card account engine built on the double-entry ledger.

Models the core lifecycle of a revolving credit card:

* authorizations place holds against available credit (memo only, no ledger entry)
* captures, refunds, and payments post balanced journal entries
* interest accrues daily on the balance (APR / 365) and posts at statement close
* statements compute a minimum payment and due date
* missed minimums incur a late fee (capped at the minimum due, per the CARD Act)
* paying the statement balance in full by the due date keeps the grace period

Chart of accounts (per card ``c``):

    card:{c}:receivable        ASSET     what the cardholder owes us
    system:merchant_settlement LIABILITY what we owe merchants for captures
    system:cash                ASSET     cash received from payments
    system:interest_income     INCOME
    system:fee_income          INCOME
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from enum import StrEnum

from .ledger import AccountType, Ledger

SETTLEMENT = "system:merchant_settlement"
CASH = "system:cash"
INTEREST_INCOME = "system:interest_income"
FEE_INCOME = "system:fee_income"


class CardError(Exception):
    pass


class Declined(CardError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class InvalidOperation(CardError):
    pass


class NotFound(CardError):
    pass


@dataclass(frozen=True)
class CardTerms:
    credit_limit: int  # cents
    purchase_apr: Decimal = Decimal("0.2499")
    min_payment_floor: int = 2_500  # $25.00
    min_payment_pct: Decimal = Decimal("0.01")
    late_fee: int = 3_000  # $30.00
    cycle_days: int = 30
    grace_days: int = 25

    def __post_init__(self) -> None:
        if self.credit_limit <= 0:
            raise ValueError("credit_limit must be positive")
        if not (Decimal(0) <= self.purchase_apr < Decimal(1)):
            raise ValueError("purchase_apr must be in [0, 1)")
        if self.cycle_days <= 0 or self.grace_days < 0:
            raise ValueError("invalid cycle/grace days")

    @property
    def daily_rate(self) -> Decimal:
        return self.purchase_apr / Decimal(365)


class AuthStatus(StrEnum):
    PENDING = "pending"
    CAPTURED = "captured"
    VOIDED = "voided"


@dataclass
class Authorization:
    id: str
    merchant: str
    amount: int
    created: date
    status: AuthStatus = AuthStatus.PENDING
    captured_amount: int = 0
    refunded_amount: int = 0


@dataclass(frozen=True)
class Statement:
    period_start: date
    period_end: date
    opening_balance: int
    purchases: int
    payments_and_credits: int
    interest: int
    fees: int
    closing_balance: int
    minimum_payment: int
    due_date: date


@dataclass
class _Cycle:
    start: date
    opening_balance: int
    purchases: int = 0
    credits: int = 0
    interest: int = 0
    fees: int = 0


@dataclass
class _Due:
    statement_balance: int
    minimum: int
    due_date: date
    paid: int = 0


def _round_cents(x: Decimal) -> int:
    return int(x.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


class CreditCard:
    def __init__(
        self,
        ledger: Ledger,
        terms: CardTerms,
        opened: date,
        card_id: str | None = None,
    ) -> None:
        self.id = card_id or uuid.uuid4().hex[:12]
        self.ledger = ledger
        self.terms = terms
        self.today = opened
        self.receivable = f"card:{self.id}:receivable"

        ledger.open_account(self.receivable, AccountType.ASSET)
        ledger.ensure_account(SETTLEMENT, AccountType.LIABILITY)
        ledger.ensure_account(CASH, AccountType.ASSET)
        ledger.ensure_account(INTEREST_INCOME, AccountType.INCOME)
        ledger.ensure_account(FEE_INCOME, AccountType.INCOME)

        self._auths: dict[str, Authorization] = {}
        self._auth_keys: dict[str, str] = {}
        self._accrued = Decimal(0)
        self.grace_active = True
        self._cycle = _Cycle(start=opened, opening_balance=0)
        self._due: _Due | None = None
        self.statements: list[Statement] = []

    # ----- balances -----
    @property
    def balance(self) -> int:
        """Posted balance owed by the cardholder (negative = credit balance)."""
        return self.ledger.balance(self.receivable)

    @property
    def pending_holds(self) -> int:
        return sum(a.amount for a in self._auths.values() if a.status is AuthStatus.PENDING)

    @property
    def available_credit(self) -> int:
        return max(0, self.terms.credit_limit - self.balance - self.pending_holds)

    @property
    def accrued_interest(self) -> Decimal:
        """Interest accrued this cycle but not yet posted (fractional cents)."""
        return self._accrued

    def authorization(self, auth_id: str) -> Authorization:
        try:
            return self._auths[auth_id]
        except KeyError:
            raise NotFound(f"authorization {auth_id}") from None

    @property
    def authorizations(self) -> list[Authorization]:
        return list(self._auths.values())

    # ----- transactions -----
    def authorize(
        self, merchant: str, amount: int, idempotency_key: str | None = None
    ) -> Authorization:
        if idempotency_key is not None and idempotency_key in self._auth_keys:
            existing = self._auths[self._auth_keys[idempotency_key]]
            if existing.amount != amount or existing.merchant != merchant:
                raise InvalidOperation("idempotency key reused with different payload")
            return existing
        if amount <= 0:
            raise InvalidOperation("amount must be positive")
        if amount > self.available_credit:
            raise Declined("insufficient_credit")

        auth = Authorization(
            id=uuid.uuid4().hex[:12], merchant=merchant, amount=amount, created=self.today
        )
        self._auths[auth.id] = auth
        if idempotency_key is not None:
            self._auth_keys[idempotency_key] = auth.id
        return auth

    def capture(self, auth_id: str, amount: int | None = None) -> Authorization:
        auth = self.authorization(auth_id)
        if auth.status is AuthStatus.CAPTURED:
            return auth  # idempotent
        if auth.status is not AuthStatus.PENDING:
            raise InvalidOperation(f"cannot capture a {auth.status.value} authorization")
        amt = auth.amount if amount is None else amount
        if not (0 < amt <= auth.amount):
            raise InvalidOperation("capture amount must be in (0, authorized amount]")

        self.ledger.post(
            self.today,
            f"Purchase at {auth.merchant}",
            [(self.receivable, amt), (SETTLEMENT, -amt)],
            idempotency_key=f"{self.id}:capture:{auth.id}",
        )
        auth.status = AuthStatus.CAPTURED
        auth.captured_amount = amt  # any uncaptured remainder is released
        self._cycle.purchases += amt
        return auth

    def void(self, auth_id: str) -> Authorization:
        auth = self.authorization(auth_id)
        if auth.status is AuthStatus.VOIDED:
            return auth
        if auth.status is not AuthStatus.PENDING:
            raise InvalidOperation("only pending authorizations can be voided")
        auth.status = AuthStatus.VOIDED
        return auth

    def refund(self, auth_id: str, amount: int, idempotency_key: str | None = None) -> None:
        auth = self.authorization(auth_id)
        if auth.status is not AuthStatus.CAPTURED:
            raise InvalidOperation("only captured transactions can be refunded")
        if not (0 < amount <= auth.captured_amount - auth.refunded_amount):
            raise InvalidOperation("refund exceeds refundable amount")
        key = f"{self.id}:refund:{idempotency_key}" if idempotency_key else None
        if key and self.ledger.find(key) is not None:
            return
        self.ledger.post(
            self.today,
            f"Refund from {auth.merchant}",
            [(SETTLEMENT, amount), (self.receivable, -amount)],
            idempotency_key=key,
        )
        auth.refunded_amount += amount
        self._cycle.credits += amount

    def pay(self, amount: int, idempotency_key: str | None = None) -> None:
        if amount <= 0:
            raise InvalidOperation("payment must be positive")
        key = f"{self.id}:payment:{idempotency_key}" if idempotency_key else None
        if key and self.ledger.find(key) is not None:
            return
        self.ledger.post(
            self.today,
            "Payment received",
            [(CASH, amount), (self.receivable, -amount)],
            idempotency_key=key,
        )
        self._cycle.credits += amount
        if self._due is not None:
            self._due.paid += amount

    # ----- time -----
    def advance(self, days: int) -> list[Statement]:
        if days < 0:
            raise InvalidOperation("cannot go back in time")
        return self.advance_to(self.today + timedelta(days=days))

    def advance_to(self, day: date) -> list[Statement]:
        """Run end-of-day processing for every day until ``day``.

        Returns any statements closed along the way.
        """
        if day < self.today:
            raise InvalidOperation("cannot go back in time")
        closed: list[Statement] = []
        while self.today < day:
            self._end_of_day()
            self.today += timedelta(days=1)
            self._check_due_date()
            if (self.today - self._cycle.start).days >= self.terms.cycle_days:
                closed.append(self._close_statement())
        return closed

    def _end_of_day(self) -> None:
        if not self.grace_active and self.balance > 0:
            self._accrued += Decimal(self.balance) * self.terms.daily_rate

    def _check_due_date(self) -> None:
        due = self._due
        if due is None or self.today <= due.due_date:
            return
        # Day after the due date: settle the grace period and late fees.
        self.grace_active = due.paid >= due.statement_balance
        if due.paid < due.minimum:
            fee = min(self.terms.late_fee, due.minimum)
            self.ledger.post(
                self.today,
                "Late payment fee",
                [(self.receivable, fee), (FEE_INCOME, -fee)],
                idempotency_key=f"{self.id}:latefee:{due.due_date.isoformat()}",
            )
            self._cycle.fees += fee
        self._due = None

    def _close_statement(self) -> Statement:
        interest = _round_cents(self._accrued)
        self._accrued = Decimal(0)
        period_end = self.today - timedelta(days=1)
        if interest > 0:
            self.ledger.post(
                period_end,
                "Interest charge",
                [(self.receivable, interest), (INTEREST_INCOME, -interest)],
                idempotency_key=f"{self.id}:interest:{period_end.isoformat()}",
            )
            self._cycle.interest += interest

        c = self._cycle
        closing = self.balance
        minimum = self._minimum_payment(closing, c.interest, c.fees)
        stmt = Statement(
            period_start=c.start,
            period_end=period_end,
            opening_balance=c.opening_balance,
            purchases=c.purchases,
            payments_and_credits=c.credits,
            interest=c.interest,
            fees=c.fees,
            closing_balance=closing,
            minimum_payment=minimum,
            due_date=period_end + timedelta(days=self.terms.grace_days),
        )
        self.statements.append(stmt)
        self._due = _Due(closing, minimum, stmt.due_date) if closing > 0 else None
        self._cycle = _Cycle(start=self.today, opening_balance=closing)
        return stmt

    def _minimum_payment(self, closing: int, interest: int, fees: int) -> int:
        if closing <= 0:
            return 0
        pct = _round_cents(Decimal(closing) * self.terms.min_payment_pct)
        return min(closing, max(self.terms.min_payment_floor, pct + interest + fees))
