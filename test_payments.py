"""
Run:  pytest test_payments.py -v
Needs: pip install pytest httpx
"""
import copy
import hashlib
import hmac

import pytest
from fastapi.testclient import TestClient

from main import app, ORDERS, IDEMPOTENCY, SECRET_KEY

client = TestClient(app)

BASE = {
    "order_id": "ORD-TEST-1",
    "amount": 1550000,
    "currency": "VND",
    "description": "Thanh toan mua giay Sneaker size 41",
    "payment_method": "credit_card",
    "payment_details": {
        "card_number": "4111111111111111",  # passes Luhn
        "card_holder_name": "NGUYEN VAN A",
        "expiration_date": "12/28",
        "cvv": "123",
    },
    "customer": {
        "customer_id": "CUST-7721",
        "name": "Nguyen Van A",
        "email": "vana@email.com",
        "phone": "0901234567",
    },
    "items": [
        {"item_id": "PROD-001", "item_name": "Giay Sneaker", "quantity": 1, "price": 1550000}
    ],
    "return_url": "https://myshop.com/checkout/success",
    "cancel_url": "https://myshop.com/checkout/cancel",
}


def payload(**over):
    p = copy.deepcopy(BASE)
    p.update(over)
    return p


@pytest.fixture(autouse=True)
def clear_db():
    ORDERS.clear()
    IDEMPOTENCY.clear()
    yield
    ORDERS.clear()
    IDEMPOTENCY.clear()


def test_health():
    assert client.get("/health").json()["status"] == "ok"


def test_successful_payment():
    r = client.post("/api/v1/payments", json=payload())
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "SUCCESS"
    assert body["transaction_id"].startswith("TXN-")


def test_card_masked_in_get():
    client.post("/api/v1/payments", json=payload())
    r = client.get("/api/v1/payments/ORD-TEST-1")
    assert r.json()["card_masked"].endswith("1111")
    assert "*" in r.json()["card_masked"]


def test_declined_card():
    p = payload(order_id="ORD-DECLINE",
                payment_details={**BASE["payment_details"], "card_number": "4000000000000002"})
    r = client.post("/api/v1/payments", json=p)
    assert r.json()["status"] == "FAILED"


def test_luhn_failure():
    p = payload(order_id="ORD-BADLUHN",
                payment_details={**BASE["payment_details"], "card_number": "4111111111111112"})
    assert client.post("/api/v1/payments", json=p).json()["message"] == "Card failed Luhn check"


def test_expired_card():
    p = payload(order_id="ORD-EXP",
                payment_details={**BASE["payment_details"], "expiration_date": "01/20"})
    assert client.post("/api/v1/payments", json=p).json()["status"] == "FAILED"


def test_amount_mismatch():
    p = payload(order_id="ORD-MISMATCH", amount=999)
    assert client.post("/api/v1/payments", json=p).status_code == 422


def test_duplicate_order():
    client.post("/api/v1/payments", json=payload())
    assert client.post("/api/v1/payments", json=payload()).status_code == 409


def test_invalid_email():
    p = payload(order_id="ORD-EMAIL", customer={**BASE["customer"], "email": "not-an-email"})
    assert client.post("/api/v1/payments", json=p).status_code == 422


def test_invalid_phone():
    p = payload(order_id="ORD-PHONE", customer={**BASE["customer"], "phone": "123"})
    assert client.post("/api/v1/payments", json=p).status_code == 422


def test_empty_items():
    p = payload(order_id="ORD-NOITEMS", items=[], amount=1)
    assert client.post("/api/v1/payments", json=p).status_code == 422


def test_signature_valid():
    sig = hmac.new(SECRET_KEY.encode(), b"ORD-SIG|1550000|VND", hashlib.sha256).hexdigest()
    p = payload(order_id="ORD-SIG", signature=sig)
    assert client.post("/api/v1/payments", json=p).status_code == 201


def test_signature_invalid():
    p = payload(order_id="ORD-BADSIG", signature="deadbeef")
    assert client.post("/api/v1/payments", json=p).status_code == 400


def test_refund_flow():
    client.post("/api/v1/payments", json=payload())
    r = client.post("/api/v1/payments/ORD-TEST-1/refund")
    assert r.json()["status"] == "CANCELLED"


def test_refund_nonexistent():
    assert client.post("/api/v1/payments/NOPE/refund").status_code == 404


def test_get_not_found():
    assert client.get("/api/v1/payments/NOPE").status_code == 404


def test_list_filter():
    client.post("/api/v1/payments", json=payload())
    r = client.get("/api/v1/payments", params={"status": "SUCCESS"})
    assert r.json()["count"] == 1


def test_invalid_month_rejected_not_500():
    # structurally invalid month must be a clean 422, never an unhandled 500
    p = payload(order_id="ORD-BADMONTH",
                payment_details={**BASE["payment_details"], "expiration_date": "13/25"})
    assert client.post("/api/v1/payments", json=p).status_code == 422


def test_idempotency_key_replays_response():
    headers = {"Idempotency-Key": "key-123"}
    r1 = client.post("/api/v1/payments", json=payload(), headers=headers)
    r2 = client.post("/api/v1/payments", json=payload(), headers=headers)
    assert r1.status_code == r2.status_code == 201
    # same key -> identical transaction, not a 409 and not a second charge
    assert r1.json()["transaction_id"] == r2.json()["transaction_id"]


def test_retry_allowed_after_failed():
    # a declined (FAILED) order can be re-attempted under the same order_id
    declined = payload(order_id="ORD-RETRY",
                       payment_details={**BASE["payment_details"], "card_number": "4000000000000002"})
    assert client.post("/api/v1/payments", json=declined).json()["status"] == "FAILED"
    # retry with a good card succeeds instead of returning 409
    good = payload(order_id="ORD-RETRY")
    r = client.post("/api/v1/payments", json=good)
    assert r.status_code == 201
    assert r.json()["status"] == "SUCCESS"


def test_created_at_is_utc():
    r = client.post("/api/v1/payments", json=payload())
    assert r.json()["created_at"].endswith("+00:00")