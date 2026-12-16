"""Payment-gateway provider framework (Prompt 9): provider interface, registry, credential encryption, Razorpay adapter.

Providers only move money and report status; they never touch fee rules or the ledger. Each school uses its own merchant
account; credentials are encrypted at rest with PAYMENT_CREDENTIALS_KEY (comma-separated Fernet keys, newest first, so
the platform key can be rotated) and are only decrypted server-side for a provider call.
"""
import hashlib
import hmac
import json
import os

import httpx
from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class ProviderError(Exception):
    """kind: 'auth' (credentials wrong), 'rejected' (provider refused the request), 'unavailable' (network/5xx, retry later)."""

    def __init__(self, kind: str, message: str, code: str | None = None):
        super().__init__(message)
        self.kind, self.message, self.code = kind, message, code


# ---------------- credential encryption ----------------
def _fernet() -> MultiFernet:
    keys = [k.strip() for k in os.environ["PAYMENT_CREDENTIALS_KEY"].split(",") if k.strip()]
    return MultiFernet([Fernet(k.encode()) for k in keys])


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        raise ProviderError("auth", "Stored payment credentials cannot be decrypted; re-enter them in School Settings → Payments")


def hint(secret: str) -> str:
    return f"••••{secret[-4:]}" if len(secret) >= 8 else "••••"


def live_allowed() -> bool:
    return os.environ.get("PAYMENTS_LIVE_ENABLED", "").lower() == "true"


# ---------------- Razorpay ----------------
_PAY_STATUS = {"created": "pending", "authorized": "authorized", "captured": "captured", "refunded": "captured", "failed": "failed"}


def _payment(e: dict) -> dict:
    return {"id": e.get("id"), "order_id": e.get("order_id"), "status": _PAY_STATUS.get(e.get("status"), "pending"),
            "amount": e.get("amount"), "currency": e.get("currency"), "method": e.get("method"),
            "error_code": e.get("error_code"), "error_description": e.get("error_description"),
            "amount_refunded": e.get("amount_refunded") or 0}


def _refund(e: dict) -> dict:
    return {"id": e.get("id"), "payment_id": e.get("payment_id"), "status": {"processed": "processed", "failed": "failed"}.get(e.get("status"), "pending"),
            "amount": e.get("amount"), "receipt": e.get("receipt")}


class RazorpayAdapter:
    code = "razorpay"
    label = "Razorpay"
    currencies = {"INR"}
    min_amount = 100
    base_url = "https://api.razorpay.com/v1"
    transport: httpx.AsyncBaseTransport | None = None  # tests inject a mock transport; never a real network call in tests

    @staticmethod
    def validate_keys(mode: str, key_id: str) -> str | None:
        want = "rzp_test_" if mode == "sandbox" else "rzp_live_"
        return None if key_id.startswith(want) else f"A {mode} Razorpay key id starts with {want}"

    async def _call(self, creds: dict, method: str, path: str, headers: dict | None = None, **kw) -> dict:
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=15.0, transport=self.transport) as c:
                r = await c.request(method, path, auth=(creds["key_id"], creds["key_secret"]), headers=headers, **kw)
        except httpx.HTTPError:
            raise ProviderError("unavailable", "Razorpay could not be reached. Try again shortly.")
        if r.status_code in (401, 403):
            raise ProviderError("auth", "Razorpay rejected the school's API keys. Check them in School Settings → Payments.")
        if r.status_code >= 500 or r.status_code == 429:
            raise ProviderError("unavailable", "Razorpay is temporarily unavailable. Try again shortly.")
        body = r.json() if r.content else {}
        if r.status_code >= 400:
            e = body.get("error") or {}
            raise ProviderError("rejected", e.get("description") or "Razorpay refused the request", e.get("code"))
        return body

    async def verify_credentials(self, creds: dict) -> None:
        await self._call(creds, "GET", "/orders", params={"count": 1})

    async def create_order(self, creds: dict, *, amount: int, currency: str, receipt: str, notes: dict) -> dict:
        b = await self._call(creds, "POST", "/orders", json={"amount": amount, "currency": currency, "receipt": receipt[:40], "notes": notes})
        return {"id": b["id"], "amount": b.get("amount"), "currency": b.get("currency")}

    async def orders_by_receipt(self, creds: dict, receipt: str) -> list[dict]:
        b = await self._call(creds, "GET", "/orders", params={"receipt": receipt[:40]})
        return [{"id": o["id"], "amount": o.get("amount"), "currency": o.get("currency")} for o in b.get("items") or [] if o.get("receipt") == receipt[:40]]

    async def order_payments(self, creds: dict, provider_order_id: str) -> list[dict]:
        b = await self._call(creds, "GET", f"/orders/{provider_order_id}/payments")
        return [_payment(p) for p in b.get("items") or []]

    async def fetch_payment(self, creds: dict, payment_id: str) -> dict:
        return _payment(await self._call(creds, "GET", f"/payments/{payment_id}"))

    async def capture(self, creds: dict, payment_id: str, amount: int, currency: str) -> dict:
        return _payment(await self._call(creds, "POST", f"/payments/{payment_id}/capture", json={"amount": amount, "currency": currency}))

    async def create_refund(self, creds: dict, payment_id: str, *, amount: int, key: str, notes: dict) -> dict:
        b = await self._call(creds, "POST", f"/payments/{payment_id}/refund", headers={"X-Refund-Idempotency": key},
                             json={"amount": amount, "receipt": key[:40], "notes": notes})
        return _refund(b)

    async def fetch_refund(self, creds: dict, payment_id: str, refund_id: str) -> dict:
        return _refund(await self._call(creds, "GET", f"/payments/{payment_id}/refunds/{refund_id}"))

    @staticmethod
    def verify_checkout(creds: dict, provider_order_id: str, payment_id: str, signature: str) -> bool:
        want = hmac.new(creds["key_secret"].encode(), f"{provider_order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(want, signature or "")

    @staticmethod
    def verify_webhook(raw: bytes, headers, secret: str) -> bool:
        sig = headers.get("x-razorpay-signature") or ""
        return bool(sig) and hmac.compare_digest(hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest(), sig)

    @staticmethod
    def parse_webhook(raw: bytes, headers) -> dict:
        body = json.loads(raw)
        pl = body.get("payload") or {}
        pay = ((pl.get("payment") or {}).get("entity")) or None
        ref = ((pl.get("refund") or {}).get("entity")) or None
        order = ((pl.get("order") or {}).get("entity")) or {}
        p = _payment(pay) if pay else None
        return {"event_id": headers.get("x-razorpay-event-id"), "type": body.get("event"), "payment": p,
                "refund": _refund(ref) if ref else None, "provider_order_id": (p or {}).get("order_id") or order.get("id")}

    @staticmethod
    def checkout(account: dict, order: dict, school_name: str) -> dict:
        return {"provider": "razorpay", "key_id": account["key_id"], "order_id": order["provider_order_id"], "amount": order["amount"],
                "currency": order["currency"], "name": school_name, "description": f"School fees — {order['student_name']}"}


PROVIDERS = {"razorpay": RazorpayAdapter()}


def adapter(code: str):
    return PROVIDERS[code]


def creds(account: dict) -> dict:
    return {"key_id": account["key_id"], "key_secret": decrypt(account["key_secret_enc"])}
