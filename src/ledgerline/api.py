"""REST API for the card engine (FastAPI). All amounts are integer cents."""

from __future__ import annotations

import logging
import os
from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .card import (
    Authorization,
    CardError,
    CardTerms,
    CreditCard,
    Declined,
    InvalidOperation,
    NotFound,
    Statement,
)
from .ledger import JournalStore, Ledger, LedgerError, PersistenceError
from .observability import configure_logging, instrument

log = logging.getLogger("ledgerline.api")

IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key")]


# ----- schemas -----
class CreateCard(BaseModel):
    credit_limit: int = Field(gt=0, description="cents")
    purchase_apr: Decimal = Field(default=Decimal("0.2499"), ge=0, lt=1)
    opened: date = Field(default_factory=date.today)


class CardView(BaseModel):
    id: str
    today: date
    credit_limit: int
    balance: int
    pending_holds: int
    available_credit: int
    grace_active: bool


class AuthorizeRequest(BaseModel):
    merchant: str = Field(min_length=1, max_length=120)
    amount: int = Field(gt=0)


class CaptureRequest(BaseModel):
    amount: int | None = Field(default=None, gt=0)


class AmountRequest(BaseModel):
    amount: int = Field(gt=0)


class AdvanceRequest(BaseModel):
    days: int = Field(ge=0, le=3650)


class AuthView(BaseModel):
    id: str
    merchant: str
    amount: int
    status: str
    captured_amount: int
    refunded_amount: int
    created: date


class StatementView(BaseModel):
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


def _card_view(c: CreditCard) -> CardView:
    return CardView(
        id=c.id,
        today=c.today,
        credit_limit=c.terms.credit_limit,
        balance=c.balance,
        pending_holds=c.pending_holds,
        available_credit=c.available_credit,
        grace_active=c.grace_active,
    )


def _auth_view(a: Authorization) -> AuthView:
    return AuthView(
        id=a.id,
        merchant=a.merchant,
        amount=a.amount,
        status=a.status.value,
        captured_amount=a.captured_amount,
        refunded_amount=a.refunded_amount,
        created=a.created,
    )


def _stmt_view(s: Statement) -> StatementView:
    return StatementView(**s.__dict__)


def store_from_env() -> JournalStore | None:
    """Use PostgreSQL when DATABASE_URL is set; otherwise stay in memory."""
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        return None
    from .postgres import PostgresStore  # optional dependency

    return PostgresStore(dsn)


def create_app(store: JournalStore | None = None) -> FastAPI:
    app = FastAPI(
        title="Ledgerline",
        description="A double-entry credit card ledger engine.",
        version="0.2.0",
    )
    ledger = Ledger(store)
    if ledger.trial_balance() != 0:
        log.error("ledger loaded unbalanced: trial balance %d", ledger.trial_balance())
    cards: dict[str, CreditCard] = {}
    instrument(app, ledger)

    def get_card(card_id: str) -> CreditCard:
        if card_id not in cards:
            raise HTTPException(404, f"card {card_id} not found")
        return cards[card_id]

    @app.exception_handler(Declined)
    async def _declined(_: Request, exc: Declined) -> JSONResponse:
        return JSONResponse({"error": "declined", "reason": exc.reason}, status_code=402)

    @app.exception_handler(NotFound)
    async def _not_found(_: Request, exc: NotFound) -> JSONResponse:
        return JSONResponse({"error": "not_found", "detail": str(exc)}, status_code=404)

    @app.exception_handler(PersistenceError)
    async def _unavailable(_: Request, exc: PersistenceError) -> JSONResponse:
        log.error("persistence failure: %s", exc)
        return JSONResponse({"error": "unavailable", "detail": str(exc)}, status_code=503)

    @app.exception_handler(InvalidOperation)
    @app.exception_handler(LedgerError)
    @app.exception_handler(CardError)
    async def _conflict(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"error": "conflict", "detail": str(exc)}, status_code=409)

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness: the process is up."""
        return {"status": "ok"}

    @app.get("/ready")
    def ready() -> JSONResponse:
        """Readiness: the store answers and the books balance."""
        store_ok = ledger.is_store_healthy()
        balanced = ledger.trial_balance() == 0
        ok = store_ok and balanced
        return JSONResponse(
            {"status": "ready" if ok else "not_ready", "store": store_ok, "balanced": balanced},
            status_code=200 if ok else 503,
        )

    @app.post("/cards", status_code=201)
    def create_card(body: CreateCard) -> CardView:
        terms = CardTerms(credit_limit=body.credit_limit, purchase_apr=body.purchase_apr)
        card = CreditCard(ledger, terms, opened=body.opened)
        cards[card.id] = card
        return _card_view(card)

    @app.get("/cards/{card_id}")
    def read_card(card_id: str) -> CardView:
        return _card_view(get_card(card_id))

    @app.post("/cards/{card_id}/authorizations", status_code=201)
    def authorize(card_id: str, body: AuthorizeRequest, idem: IdempotencyKey = None) -> AuthView:
        auth = get_card(card_id).authorize(body.merchant, body.amount, idempotency_key=idem)
        return _auth_view(auth)

    @app.get("/cards/{card_id}/authorizations")
    def list_auths(card_id: str) -> list[AuthView]:
        return [_auth_view(a) for a in get_card(card_id).authorizations]

    @app.post("/cards/{card_id}/authorizations/{auth_id}/capture")
    def capture(card_id: str, auth_id: str, body: CaptureRequest | None = None) -> AuthView:
        amount = body.amount if body else None
        return _auth_view(get_card(card_id).capture(auth_id, amount))

    @app.post("/cards/{card_id}/authorizations/{auth_id}/void")
    def void(card_id: str, auth_id: str) -> AuthView:
        return _auth_view(get_card(card_id).void(auth_id))

    @app.post("/cards/{card_id}/authorizations/{auth_id}/refund")
    def refund(
        card_id: str, auth_id: str, body: AmountRequest, idem: IdempotencyKey = None
    ) -> AuthView:
        card = get_card(card_id)
        card.refund(auth_id, body.amount, idempotency_key=idem)
        return _auth_view(card.authorization(auth_id))

    @app.post("/cards/{card_id}/payments")
    def pay(card_id: str, body: AmountRequest, idem: IdempotencyKey = None) -> CardView:
        card = get_card(card_id)
        card.pay(body.amount, idempotency_key=idem)
        return _card_view(card)

    @app.post("/cards/{card_id}/advance")
    def advance(card_id: str, body: AdvanceRequest) -> list[StatementView]:
        return [_stmt_view(s) for s in get_card(card_id).advance(body.days)]

    @app.get("/cards/{card_id}/statements")
    def statements(card_id: str) -> list[StatementView]:
        return [_stmt_view(s) for s in get_card(card_id).statements]

    @app.get("/ledger/trial-balance")
    def trial_balance() -> dict[str, int | bool]:
        total = ledger.trial_balance()
        return {"total": total, "balanced": total == 0}

    @app.get("/ledger/accounts")
    def accounts() -> dict[str, int]:
        return {name: ledger.normal_balance(name) for name in ledger.accounts}

    return app


configure_logging()
app = create_app(store_from_env())
