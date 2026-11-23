"""Property-based tests: throw random operation sequences at a card and check invariants."""

from datetime import date

from hypothesis import given, settings
from hypothesis import strategies as st

from ledgerline import AuthStatus, CardTerms, CreditCard, Declined, InvalidOperation, Ledger

amounts = st.integers(min_value=1, max_value=60_000)

op = st.one_of(
    st.tuples(st.just("auth"), amounts),
    st.tuples(st.just("capture"), st.integers(0, 50)),
    st.tuples(st.just("void"), st.integers(0, 50)),
    st.tuples(st.just("refund"), st.integers(0, 50), amounts),
    st.tuples(st.just("pay"), amounts),
    st.tuples(st.just("advance"), st.integers(0, 45)),
)


@settings(max_examples=300, deadline=None)
@given(st.lists(op, max_size=60))
def test_invariants_hold_under_random_activity(ops: list[tuple]) -> None:  # type: ignore[type-arg]
    ledger = Ledger()
    card = CreditCard(ledger, CardTerms(credit_limit=200_000), opened=date(2026, 1, 1))

    for o in ops:
        auths = card.authorizations
        try:
            match o:
                case ("auth", amt):
                    before = card.available_credit
                    card.authorize("m", amt)
                    assert card.available_credit == before - amt
                case ("capture", i) if auths:
                    card.capture(auths[i % len(auths)].id)
                case ("void", i) if auths:
                    card.void(auths[i % len(auths)].id)
                case ("refund", i, amt) if auths:
                    card.refund(auths[i % len(auths)].id, amt)
                case ("pay", amt):
                    card.pay(amt)
                case ("advance", days):
                    card.advance(days)
        except (Declined, InvalidOperation):
            pass

        # 1. Double-entry: the books always balance.
        assert ledger.trial_balance() == 0
        # 2. Holds only count pending authorizations.
        assert card.pending_holds == sum(
            a.amount for a in card.authorizations if a.status is AuthStatus.PENDING
        )
        # 3. Refunds never exceed captures.
        for a in card.authorizations:
            assert 0 <= a.refunded_amount <= a.captured_amount <= a.amount
        # 4. Available credit is never negative.
        assert card.available_credit >= 0

    # 5. Every statement reconciles line by line, and chains to the next.
    prev_close = 0
    for s in card.statements:
        assert s.opening_balance == prev_close
        assert s.closing_balance == (
            s.opening_balance + s.purchases - s.payments_and_credits + s.interest + s.fees
        )
        assert 0 <= s.minimum_payment <= max(0, s.closing_balance)
        prev_close = s.closing_balance
