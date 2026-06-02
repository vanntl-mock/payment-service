"""
Mock Payment Service — for learning API testing.
Run:  uvicorn main:app --reload --port 8000
Docs: http://localhost:8000/docs
"""
import hashlib
import hmac
import re
import time
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from fastapi import FastAPI, HTTPException, Header, Query
from pydantic import BaseModel, EmailStr, Field, field_validator

app = FastAPI(title="Mock Payment Service", version="1.0.0")

# ---- in-memory "DB" (resets on restart) ----
ORDERS: dict[str, dict] = {}

# Idempotency-Key -> the response that was returned for it, so a retried
# request with the same key replays the original result instead of re-charging.
IDEMPOTENCY: dict[str, "PaymentResponse"] = {}

# shared secret used to verify the request signature
SECRET_KEY = "test_secret_key_123"


# ---------- Enums ----------
class PaymentMethod(str, Enum):
    credit_card = "credit_card"
    debit_card = "debit_card"
    bank_transfer = "bank_transfer"
    e_wallet = "e_wallet"


class PaymentStatus(str, Enum):
    pending = "PENDING"
    success = "SUCCESS"
    failed = "FAILED"
    cancelled = "CANCELLED"


# ---------- Models ----------
class PaymentDetails(BaseModel):
    card_number: str = Field(..., min_length=13, max_length=19)
    card_holder_name: str
    expiration_date: str = Field(..., pattern=r"^(0[1-9]|1[0-2])/\d{2}$")
    cvv: str = Field(..., min_length=3, max_length=4)

    @field_validator("card_number")
    @classmethod
    def card_digits_only(cls, v):
        if not v.isdigit():
            raise ValueError("card_number must contain digits only")
        return v

    @field_validator("cvv")
    @classmethod
    def cvv_digits_only(cls, v):
        if not v.isdigit():
            raise ValueError("cvv must contain digits only")
        return v


class Customer(BaseModel):
    customer_id: str
    name: str
    email: EmailStr
    phone: str

    @field_validator("phone")
    @classmethod
    def valid_phone(cls, v):
        if not re.fullmatch(r"0\d{9}", v):
            raise ValueError("phone must be 10 digits starting with 0")
        return v


class Item(BaseModel):
    item_id: str
    item_name: str
    quantity: int = Field(..., gt=0)
    price: int = Field(..., ge=0)


class PaymentRequest(BaseModel):
    order_id: str
    amount: int = Field(..., gt=0)
    currency: str = Field(default="VND", pattern=r"^[A-Z]{3}$")
    description: Optional[str] = None
    payment_method: PaymentMethod
    payment_details: PaymentDetails
    customer: Customer
    items: list[Item]
    return_url: str
    cancel_url: str
    signature: Optional[str] = None

    @field_validator("items")
    @classmethod
    def items_not_empty(cls, v):
        if not v:
            raise ValueError("items must not be empty")
        return v


class PaymentResponse(BaseModel):
    transaction_id: str
    order_id: str
    status: PaymentStatus
    amount: int
    currency: str
    message: str
    created_at: str


# ---------- Helpers ----------
def mask_card(card_number: str) -> str:
    return "*" * (len(card_number) - 4) + card_number[-4:]


def luhn_ok(card_number: str) -> bool:
    digits = [int(d) for d in card_number][::-1]
    total = 0
    for i, d in enumerate(digits):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def expired(exp: str) -> bool:
    mm, yy = exp.split("/")
    exp_dt = datetime(2000 + int(yy), int(mm), 1)
    now = datetime.now()
    # expires at end of that month
    return (exp_dt.year, exp_dt.month) < (now.year, now.month)


def compute_signature(order_id: str, amount: int, currency: str) -> str:
    payload = f"{order_id}|{amount}|{currency}".encode()
    return hmac.new(SECRET_KEY.encode(), payload, hashlib.sha256).hexdigest()


# ---------- Routes ----------
@app.get("/health")
def health():
    return {"status": "ok", "time": time.time()}


@app.post("/api/v1/payments", response_model=PaymentResponse, status_code=201)
def create_payment(
    req: PaymentRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    # 0. idempotency: replay the original response for a repeated key
    if idempotency_key is not None and idempotency_key in IDEMPOTENCY:
        return IDEMPOTENCY[idempotency_key]

    # 1. duplicate order guard — a previously FAILED order may be retried
    existing = ORDERS.get(req.order_id)
    if existing is not None and existing["status"] != PaymentStatus.failed:
        raise HTTPException(status_code=409, detail="order_id already processed")

    # 2. amount must match items total
    items_total = sum(i.price * i.quantity for i in req.items)
    if items_total != req.amount:
        raise HTTPException(
            status_code=422,
            detail=f"amount {req.amount} != items total {items_total}",
        )

    # 3. optional signature check
    if req.signature is not None:
        expected = compute_signature(req.order_id, req.amount, req.currency)
        if not hmac.compare_digest(req.signature, expected):
            raise HTTPException(status_code=400, detail="invalid signature")

    card = req.payment_details

    # 4. card validations -> single response, funnelled so idempotency can cache it
    if not luhn_ok(card.card_number):
        response = _store_and_response(req, PaymentStatus.failed, "Card failed Luhn check")
    elif expired(card.expiration_date):
        response = _store_and_response(req, PaymentStatus.failed, "Card expired")
    elif card.card_number.startswith("4000"):
        # test-card behavior: 4000... declined, 4111... (+others passing Luhn) succeed
        response = _store_and_response(req, PaymentStatus.failed, "Card declined by issuer")
    else:
        response = _store_and_response(req, PaymentStatus.success, "Payment approved")

    if idempotency_key is not None:
        IDEMPOTENCY[idempotency_key] = response
    return response


def _store_and_response(req, status, message) -> PaymentResponse:
    txn_id = f"TXN-{uuid.uuid4().hex[:12].upper()}"
    created = datetime.now(timezone.utc).isoformat()
    ORDERS[req.order_id] = {
        "transaction_id": txn_id,
        "order_id": req.order_id,
        "status": status,
        "amount": req.amount,
        "currency": req.currency,
        "message": message,
        "created_at": created,
        "card_masked": mask_card(req.payment_details.card_number),
        "customer_id": req.customer.customer_id,
    }
    return PaymentResponse(
        transaction_id=txn_id,
        order_id=req.order_id,
        status=status,
        amount=req.amount,
        currency=req.currency,
        message=message,
        created_at=created,
    )


@app.get("/api/v1/payments/{order_id}")
def get_payment(order_id: str):
    rec = ORDERS.get(order_id)
    if not rec:
        raise HTTPException(status_code=404, detail="order not found")
    return rec


@app.post("/api/v1/payments/{order_id}/refund")
def refund(order_id: str):
    rec = ORDERS.get(order_id)
    if not rec:
        raise HTTPException(status_code=404, detail="order not found")
    if rec["status"] != PaymentStatus.success:
        raise HTTPException(status_code=409, detail="only SUCCESS payments can be refunded")
    rec["status"] = PaymentStatus.cancelled
    rec["message"] = "Refunded"
    return {"order_id": order_id, "status": rec["status"], "message": "Refund processed"}


@app.get("/api/v1/payments")
def list_payments(status: Optional[PaymentStatus] = Query(default=None)):
    data = list(ORDERS.values())
    if status:
        data = [d for d in data if d["status"] == status]
    return {"count": len(data), "payments": data}