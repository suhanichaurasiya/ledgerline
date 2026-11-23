from fastapi.testclient import TestClient

from ledgerline.api import create_app


def client() -> TestClient:
    return TestClient(create_app())


def test_end_to_end_flow() -> None:
    c = client()
    card = c.post("/cards", json={"credit_limit": 100_000, "opened": "2026-01-01"}).json()
    cid = card["id"]
    assert card["available_credit"] == 100_000

    auth = c.post(
        f"/cards/{cid}/authorizations",
        json={"merchant": "Coffee", "amount": 650},
        headers={"Idempotency-Key": "a1"},
    ).json()
    retry = c.post(
        f"/cards/{cid}/authorizations",
        json={"merchant": "Coffee", "amount": 650},
        headers={"Idempotency-Key": "a1"},
    ).json()
    assert retry["id"] == auth["id"]

    r = c.post(f"/cards/{cid}/authorizations/{auth['id']}/capture")
    assert r.status_code == 200 and r.json()["status"] == "captured"

    stmts = c.post(f"/cards/{cid}/advance", json={"days": 30}).json()
    assert len(stmts) == 1 and stmts[0]["closing_balance"] == 650

    r = c.post(f"/cards/{cid}/payments", json={"amount": 650})
    assert r.json()["balance"] == 0

    assert c.get("/ledger/trial-balance").json() == {"total": 0, "balanced": True}


def test_decline_returns_402() -> None:
    c = client()
    cid = c.post("/cards", json={"credit_limit": 1_000}).json()["id"]
    r = c.post(f"/cards/{cid}/authorizations", json={"merchant": "TV", "amount": 5_000})
    assert r.status_code == 402
    assert r.json()["reason"] == "insufficient_credit"


def test_invalid_operation_returns_409() -> None:
    c = client()
    cid = c.post("/cards", json={"credit_limit": 1_000}).json()["id"]
    auth = c.post(f"/cards/{cid}/authorizations", json={"merchant": "x", "amount": 100}).json()
    c.post(f"/cards/{cid}/authorizations/{auth['id']}/void")
    r = c.post(f"/cards/{cid}/authorizations/{auth['id']}/capture")
    assert r.status_code == 409


def test_validation_and_not_found() -> None:
    c = client()
    assert c.post("/cards", json={"credit_limit": -5}).status_code == 422
    assert c.get("/cards/missing").status_code == 404
