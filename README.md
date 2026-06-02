# Mock Payment Service

A fake payment gateway for practicing API testing. In-memory, no real DB, resets on restart.

## Run
```bash
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```
- Swagger UI: http://localhost:8000/docs
- ReDoc:      http://localhost:8000/redoc

## Run tests
```bash
pytest test_payments.py -v   # deps already in requirements.txt
```

## Postman
Import `collection.json` (Collection v2.1.0). Set the `baseUrl` variable to your host
(default `http://localhost:8000`). Includes a **Happy path** folder (chained create→get→refund,
auto-generated `orderId`, in-script HMAC signature, idempotency) and a **Negative tests** folder.

## Endpoints
| Method | Path | Purpose |
|---|---|---|
| GET  | `/health` | liveness check |
| POST | `/api/v1/payments` | create a payment |
| GET  | `/api/v1/payments/{order_id}` | fetch one (card masked) |
| GET  | `/api/v1/payments?status=SUCCESS` | list / filter |
| POST | `/api/v1/payments/{order_id}/refund` | refund a SUCCESS payment → status `CANCELLED` |

Create returns **201** with `{transaction_id, order_id, status, amount, currency, message, created_at}`.
A card that fails Luhn/expiry/issuer checks still returns **201** with `status: FAILED` (business outcome, not an HTTP error).

## Test-card behavior (deterministic — good for assertions)
- `4111111111111111` → **SUCCESS** (passes Luhn)
- `4000...` (e.g. `4000000000000002`) → **FAILED** "declined"
- card failing Luhn → **FAILED** "Luhn check"
- `expiration_date` in the past → **FAILED** "expired"

## Validations you can write negative tests against
- `amount` must equal sum(item.price * quantity) → **422**
- duplicate `order_id` of a non-FAILED payment → **409** (a FAILED order may be retried)
- bad `email` / `phone` (must be `0` + 9 digits) → **422**
- empty `items` → **422**
- wrong `signature` → **400**

## Signature (optional field)
HMAC-SHA256 over `order_id|amount|currency` with key `test_secret_key_123`.
```python
import hmac, hashlib
sig = hmac.new(b"test_secret_key_123", b"ORD-SIG|1550000|VND", hashlib.sha256).hexdigest()
```

## Curl examples
```bash
# create (success)
curl -X POST http://localhost:8000/api/v1/payments \
  -H "Content-Type: application/json" \
  -d '{"order_id":"ORD-1","amount":1550000,"currency":"VND",
       "payment_method":"credit_card",
       "payment_details":{"card_number":"4111111111111111","card_holder_name":"NGUYEN VAN A","expiration_date":"12/28","cvv":"123"},
       "customer":{"customer_id":"CUST-7721","name":"Nguyen Van A","email":"vana@email.com","phone":"0901234567"},
       "items":[{"item_id":"PROD-001","item_name":"Giay Sneaker","quantity":1,"price":1550000}],
       "return_url":"https://myshop.com/success","cancel_url":"https://myshop.com/cancel"}'

# get
curl http://localhost:8000/api/v1/payments/ORD-1

# refund
curl -X POST http://localhost:8000/api/v1/payments/ORD-1/refund

# idempotent create — same key replays the first response, no double charge
curl -X POST http://localhost:8000/api/v1/payments \
  -H "Content-Type: application/json" -H "Idempotency-Key: abc-123" \
  -d '{...same body as above...}'
```

## Idempotency
Send an `Idempotency-Key` header on create; a repeated request with the same key
replays the original response (same `transaction_id`) instead of creating a new one.

## Notes
- The CVV and full card number are never returned; GET responses mask the card.
- `expiration_date` must be a real month `01`–`12` (e.g. `13/25` → **422**).
- Timestamps (`created_at`) are UTC ISO-8601.
- Use this only for testing — it does no real processing.