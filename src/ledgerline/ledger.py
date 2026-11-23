"""Double-entry ledger.

Every money movement is a journal entry made of postings that sum to zero.
Amounts are integer minor units (cents) so there is no floating-point drift.
Positive amounts are debits, negative amounts are credits.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum


class AccountType(StrEnum):
    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    INCOME = "income"
    EXPENSE = "expense"

    @property
    def is_debit_normal(self) -> bool:
        return self in (AccountType.ASSET, AccountType.EXPENSE)


class LedgerError(Exception):
    """Base class for ledger errors."""


class UnbalancedEntryError(LedgerError):
    pass


class UnknownAccountError(LedgerError):
    pass


class DuplicateAccountError(LedgerError):
    pass


class IdempotencyConflictError(LedgerError):
    """Same idempotency key reused with a different payload."""


@dataclass(frozen=True)
class Posting:
    account: str
    amount: int  # cents; + debit, - credit


@dataclass(frozen=True)
class JournalEntry:
    id: str
    effective: date
    description: str
    postings: tuple[Posting, ...]
    idempotency_key: str | None = None


class Ledger:
    """An append-only, in-memory double-entry ledger."""

    def __init__(self) -> None:
        self._accounts: dict[str, AccountType] = {}
        self._balances: dict[str, int] = {}
        self._entries: list[JournalEntry] = []
        self._by_key: dict[str, JournalEntry] = {}

    # ----- accounts -----
    def open_account(self, name: str, type_: AccountType) -> None:
        if name in self._accounts:
            raise DuplicateAccountError(name)
        self._accounts[name] = type_
        self._balances[name] = 0

    def ensure_account(self, name: str, type_: AccountType) -> None:
        if name not in self._accounts:
            self.open_account(name, type_)

    def has_account(self, name: str) -> bool:
        return name in self._accounts

    @property
    def accounts(self) -> dict[str, AccountType]:
        return dict(self._accounts)

    # ----- posting -----
    def post(
        self,
        effective: date,
        description: str,
        postings: Iterable[tuple[str, int]],
        idempotency_key: str | None = None,
    ) -> JournalEntry:
        normalized = tuple(Posting(a, amt) for a, amt in postings)

        if idempotency_key is not None and idempotency_key in self._by_key:
            existing = self._by_key[idempotency_key]
            if existing.postings != normalized:
                raise IdempotencyConflictError(idempotency_key)
            return existing

        self._validate(normalized)

        entry = JournalEntry(
            id=str(uuid.uuid4()),
            effective=effective,
            description=description,
            postings=normalized,
            idempotency_key=idempotency_key,
        )
        for p in normalized:
            self._balances[p.account] += p.amount
        self._entries.append(entry)
        if idempotency_key is not None:
            self._by_key[idempotency_key] = entry
        return entry

    def _validate(self, postings: tuple[Posting, ...]) -> None:
        if len(postings) < 2:
            raise UnbalancedEntryError("an entry needs at least two postings")
        for p in postings:
            if not isinstance(p.amount, int) or isinstance(p.amount, bool):
                raise TypeError(f"amount must be int cents, got {type(p.amount).__name__}")
            if p.amount == 0:
                raise UnbalancedEntryError("zero-amount postings are not allowed")
            if p.account not in self._accounts:
                raise UnknownAccountError(p.account)
        total = sum(p.amount for p in postings)
        if total != 0:
            raise UnbalancedEntryError(f"postings sum to {total}, expected 0")

    # ----- queries -----
    def balance(self, account: str) -> int:
        """Raw balance: debits minus credits."""
        if account not in self._balances:
            raise UnknownAccountError(account)
        return self._balances[account]

    def normal_balance(self, account: str) -> int:
        """Balance signed by the account's normal side (e.g. income shows positive)."""
        raw = self.balance(account)
        return raw if self._accounts[account].is_debit_normal else -raw

    def trial_balance(self) -> int:
        """Sum of all raw balances. Always 0 for a healthy ledger."""
        return sum(self._balances.values())

    def find(self, idempotency_key: str) -> JournalEntry | None:
        return self._by_key.get(idempotency_key)

    @property
    def entries(self) -> tuple[JournalEntry, ...]:
        return tuple(self._entries)

    def entries_for(self, account: str) -> list[JournalEntry]:
        return [e for e in self._entries if any(p.account == account for p in e.postings)]
