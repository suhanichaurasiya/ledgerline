"""Simulate three billing cycles and print the statements.

Run with:  python -m ledgerline.demo
"""

from __future__ import annotations

from datetime import date

from .card import CardTerms, CreditCard, Statement
from .ledger import Ledger


def usd(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:,.2f}"


def print_statement(s: Statement) -> None:
    print(f"\n  Statement {s.period_start} -> {s.period_end}")
    print(f"    Opening balance        {usd(s.opening_balance):>12}")
    print(f"    Purchases            + {usd(s.purchases):>12}")
    print(f"    Payments & credits   - {usd(s.payments_and_credits):>12}")
    print(f"    Interest             + {usd(s.interest):>12}")
    print(f"    Fees                 + {usd(s.fees):>12}")
    print(f"    Closing balance        {usd(s.closing_balance):>12}")
    print(f"    Minimum due {s.due_date}  {usd(s.minimum_payment):>12}")


def main() -> None:
    ledger = Ledger()
    card = CreditCard(ledger, CardTerms(credit_limit=500_000), opened=date(2026, 1, 1))

    print("Cycle 1: buy groceries + a laptop, partial refund on the laptop")
    groceries = card.authorize("Trader Joe's", 8_734)
    laptop = card.authorize("Best Buy", 129_999)
    card.capture(groceries.id)
    card.advance(3)
    card.capture(laptop.id)
    card.advance(10)
    card.refund(laptop.id, 20_000)
    for s in card.advance(17):
        print_statement(s)

    print("\nCycle 2: pay only the minimum -> grace period is lost, interest starts")
    card.advance(5)
    card.pay(card.statements[-1].minimum_payment)
    card.capture(card.authorize("Shell", 5_210).id)
    for s in card.advance(25):
        print_statement(s)

    print("\nCycle 3: miss the payment entirely -> late fee + more interest")
    for s in card.advance(30):
        print_statement(s)

    print(f"\nTrial balance: {ledger.trial_balance()} (always 0)")
    print(f"Journal entries posted: {len(ledger.entries)}")


if __name__ == "__main__":
    main()
