"""PostgreSQL journal store.

The database is the source of truth for money movement. It enforces the
ledger's core rules on its own, so a bug in the application can't corrupt
the books:

* every journal entry's postings must sum to zero (checked at commit time)
* the journal is append-only: UPDATE and DELETE are rejected
* an idempotency key can be used by at most one entry

Writes run in SERIALIZABLE transactions and are retried with backoff on
serialization failures. If the connection drops, the store reconnects on
the next call.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from typing import TypeVar

import psycopg
from psycopg import errors
from psycopg.rows import TupleRow

from .ledger import AccountType, JournalEntry, PersistenceError, Posting

log = logging.getLogger("ledgerline.postgres")

T = TypeVar("T")

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    name        TEXT PRIMARY KEY,
    type        TEXT NOT NULL
                CHECK (type IN ('asset', 'liability', 'equity', 'income', 'expense')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS journal_entries (
    seq              BIGSERIAL PRIMARY KEY,
    id               UUID NOT NULL UNIQUE,
    effective        DATE NOT NULL,
    description      TEXT NOT NULL,
    idempotency_key  TEXT UNIQUE,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS postings (
    entry_id  UUID NOT NULL REFERENCES journal_entries (id),
    line      SMALLINT NOT NULL,
    account   TEXT NOT NULL REFERENCES accounts (name),
    amount    BIGINT NOT NULL CHECK (amount <> 0),
    PRIMARY KEY (entry_id, line)
);

CREATE INDEX IF NOT EXISTS postings_account_idx ON postings (account);

-- Every entry must balance. Deferred so it runs once all postings are inserted.
CREATE OR REPLACE FUNCTION ledgerline_check_balanced() RETURNS trigger AS $$
DECLARE
    total BIGINT;
BEGIN
    SELECT COALESCE(SUM(amount), 0) INTO total FROM postings WHERE entry_id = NEW.entry_id;
    IF total <> 0 THEN
        RAISE EXCEPTION 'journal entry % is unbalanced (sum = %)', NEW.entry_id, total
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS postings_balanced ON postings;
CREATE CONSTRAINT TRIGGER postings_balanced
    AFTER INSERT ON postings
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION ledgerline_check_balanced();

-- The journal is append-only. Corrections are new entries, never edits.
CREATE OR REPLACE FUNCTION ledgerline_reject_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'the journal is append-only (% on %)', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS journal_entries_append_only ON journal_entries;
CREATE TRIGGER journal_entries_append_only
    BEFORE UPDATE OR DELETE ON journal_entries
    FOR EACH ROW EXECUTE FUNCTION ledgerline_reject_mutation();

DROP TRIGGER IF EXISTS postings_append_only ON postings;
CREATE TRIGGER postings_append_only
    BEFORE UPDATE OR DELETE ON postings
    FOR EACH ROW EXECUTE FUNCTION ledgerline_reject_mutation();
"""


class PostgresStore:
    """Durable journal store backed by PostgreSQL (psycopg 3)."""

    def __init__(
        self,
        dsn: str,
        *,
        max_retries: int = 5,
        connect_timeout: int = 5,
    ) -> None:
        self._dsn = dsn
        self._max_retries = max_retries
        self._connect_timeout = connect_timeout
        self._lock = threading.Lock()
        self._conn: psycopg.Connection[TupleRow] | None = None
        self._run(self._migrate)

    # ----- connection management -----
    def _connect(self) -> psycopg.Connection[TupleRow]:
        if self._conn is None or self._conn.closed or self._conn.broken:
            if self._conn is not None:
                log.warning("database connection lost, reconnecting")
            conn = psycopg.connect(
                self._dsn, autocommit=True, connect_timeout=self._connect_timeout
            )
            conn.isolation_level = psycopg.IsolationLevel.SERIALIZABLE
            self._conn = conn
        return self._conn

    def _run(self, fn: Callable[[psycopg.Connection[TupleRow]], T]) -> T:
        """Run ``fn`` in a transaction, retrying serialization failures with backoff."""
        with self._lock:
            for attempt in range(1, self._max_retries + 1):
                try:
                    conn = self._connect()
                    with conn.transaction():
                        return fn(conn)
                except errors.SerializationFailure:
                    if attempt == self._max_retries:
                        raise PersistenceError("gave up after serialization conflicts") from None
                    delay = 0.01 * 2 ** (attempt - 1)
                    log.info("serialization conflict, retry %d in %.2fs", attempt, delay)
                    time.sleep(delay)
                except psycopg.OperationalError as exc:
                    raise PersistenceError(f"database unavailable: {exc}") from exc
                except psycopg.Error as exc:
                    raise PersistenceError(f"database rejected write: {exc}") from exc
        raise AssertionError("unreachable")

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()

    # ----- schema -----
    @staticmethod
    def _migrate(conn: psycopg.Connection[TupleRow]) -> None:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ledgerline_migrate'))")
        conn.execute(SCHEMA)

    # ----- JournalStore protocol -----
    def load(self) -> tuple[dict[str, AccountType], list[JournalEntry]]:
        def q(
            conn: psycopg.Connection[TupleRow],
        ) -> tuple[dict[str, AccountType], list[JournalEntry]]:
            accounts = {
                name: AccountType(type_)
                for name, type_ in conn.execute("SELECT name, type FROM accounts").fetchall()
            }
            postings: dict[uuid.UUID, list[Posting]] = {}
            for entry_id, account, amount in conn.execute(
                "SELECT entry_id, account, amount FROM postings ORDER BY entry_id, line"
            ):
                postings.setdefault(entry_id, []).append(Posting(account, amount))
            entries = [
                JournalEntry(
                    id=str(entry_id),
                    effective=effective,
                    description=description,
                    postings=tuple(postings[entry_id]),
                    idempotency_key=key,
                )
                for entry_id, effective, description, key in conn.execute(
                    "SELECT id, effective, description, idempotency_key "
                    "FROM journal_entries ORDER BY seq"
                )
            ]
            return accounts, entries

        accounts, entries = self._run(q)
        log.info("loaded %d accounts and %d journal entries", len(accounts), len(entries))
        return accounts, entries

    def save_account(self, name: str, type_: AccountType) -> None:
        self._run(
            lambda conn: conn.execute(
                "INSERT INTO accounts (name, type) VALUES (%s, %s) ON CONFLICT (name) DO NOTHING",
                (name, type_.value),
            )
        )

    def append(self, entry: JournalEntry) -> None:
        def write(conn: psycopg.Connection[TupleRow]) -> None:
            conn.execute(
                "INSERT INTO journal_entries (id, effective, description, idempotency_key) "
                "VALUES (%s, %s, %s, %s)",
                (entry.id, entry.effective, entry.description, entry.idempotency_key),
            )
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO postings (entry_id, line, account, amount) "
                    "VALUES (%s, %s, %s, %s)",
                    [(entry.id, i, p.account, p.amount) for i, p in enumerate(entry.postings)],
                )

        self._run(write)

    def ping(self) -> bool:
        try:
            self._run(lambda conn: conn.execute("SELECT 1").fetchone())
        except PersistenceError:
            return False
        return True
