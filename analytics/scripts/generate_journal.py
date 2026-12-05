"""Fill PostgreSQL with simulated card activity for the dbt models.

Runs a portfolio of credit cards through the real Ledgerline engine for a few
months, so every row in ``accounts``, ``journal_entries`` and ``postings`` is a
balanced entry the engine actually posted. Cardholders get one of three
behaviors, so the analytics models have something to segment:

* transactor: pays the full statement balance every month (never charged interest)
* revolver:   pays only the minimum, so interest accrues
* late:       usually pays the minimum, sometimes misses it and gets a late fee

Usage:
    python analytics/scripts/generate_journal.py --database-url postgresql://... --reset
"""

from __future__ import annotations

import argparse
import os
import random
from dataclasses import dataclass, field
from datetime import date, timedelta

import psycopg

from ledgerline.card import CardTerms, CreditCard, Declined, Statement
from ledgerline.ledger import Ledger
from ledgerline.postgres import PostgresStore

MERCHANTS = [
    ("Trader Joe's", 2_000, 12_000),
    ("Shell", 3_000, 7_500),
    ("Amazon", 1_500, 25_000),
    ("Uber", 1_200, 4_500),
    ("Chipotle", 1_100, 3_500),
    ("Target", 2_500, 18_000),
    ("Delta Air Lines", 15_000, 65_000),
    ("Spotify", 1_199, 1_199),
    ("Best Buy", 5_000, 150_000),
    ("Starbucks", 450, 1_200),
]
BEHAVIORS = ["transactor", "revolver", "late"]


@dataclass
class Cardholder:
    card: CreditCard
    behavior: str
    purchase_rate: float
    payments_due: list[tuple[date, Statement]] = field(default_factory=list)


def reset(dsn: str) -> None:
    """Drop the journal tables. DROP is allowed; the triggers only block UPDATE/DELETE."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS postings, journal_entries, accounts CASCADE")


def pay(holder: Cardholder, stmt: Statement, rng: random.Random) -> None:
    if stmt.closing_balance <= 0:
        return
    if holder.behavior == "transactor":
        amount = stmt.closing_balance
    elif holder.behavior == "late" and rng.random() < 0.4:
        return  # missed payment: the engine charges a late fee after the due date
    else:
        amount = stmt.minimum_payment
    amount = min(amount, holder.card.balance)
    if amount > 0:
        holder.card.pay(amount)


def simulate(dsn: str, cards: int, start: date, days: int, seed: int) -> Ledger:
    rng = random.Random(seed)
    ledger = Ledger(PostgresStore(dsn))
    holders = []
    for i in range(cards):
        behavior = BEHAVIORS[i % len(BEHAVIORS)]
        opened = start + timedelta(days=rng.randrange(0, 20))
        terms = CardTerms(credit_limit=rng.choice([300_000, 500_000, 1_000_000]))
        card = CreditCard(ledger, terms, opened=start, card_id=f"c{i + 1:03d}")
        card.advance_to(opened)
        holders.append(Cardholder(card, behavior, purchase_rate=rng.uniform(0.15, 0.6)))

    for _ in range(days):
        for h in holders:
            today = h.card.today
            if rng.random() < h.purchase_rate:
                name, low, high = rng.choice(MERCHANTS)
                try:
                    auth = h.card.authorize(name, rng.randint(low, high))
                except Declined:
                    pass
                else:
                    h.card.capture(auth.id)
                    if rng.random() < 0.04:
                        h.card.refund(auth.id, max(1, auth.amount // rng.choice([1, 2, 4])))
            for due in [d for d in h.payments_due if d[0] == today]:
                pay(h, due[1], rng)
                h.payments_due.remove(due)
            for stmt in h.card.advance(1):
                pay_on = stmt.period_end + timedelta(days=rng.randint(3, 20))
                h.payments_due.append((pay_on, stmt))
    return ledger


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--database-url",
        default=os.environ.get(
            "DATABASE_URL", "postgresql://ledgerline:ledgerline@localhost/ledgerline"
        ),
    )
    parser.add_argument("--cards", type=int, default=60)
    parser.add_argument("--days", type=int, default=180)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2026, 1, 1))
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--reset", action="store_true", help="drop existing journal tables first")
    args = parser.parse_args()

    if args.reset:
        reset(args.database_url)
    ledger = simulate(args.database_url, args.cards, args.start, args.days, args.seed)
    print(
        f"Posted {ledger.entry_count} journal entries for {args.cards} cards "
        f"over {args.days} days (trial balance {ledger.trial_balance()})"
    )


if __name__ == "__main__":
    main()
