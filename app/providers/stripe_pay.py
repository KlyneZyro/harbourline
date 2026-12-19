"""Stripe Checkout for session payments.

We create a Checkout Session (AUD) with the booking id in metadata and an idempotency key,
then learn the outcome only from signed webhooks (never from the browser redirect).
"""
from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import time
from dataclasses import dataclass
from typing import Protocol

import stripe

from ..config import Settings


@dataclass
class Checkout:
    id: str
    url: str


class Payments(Protocol):
    def create_checkout(self, *, session_id: int, amount_cents: int, description: str,
                        customer_email: str | None) -> Checkout: ...


def verify_event(payload: bytes, sig_header: str, secret: str, tolerance: int = 300) -> dict:
    """Verify Stripe-Signature with the official library. Raises stripe.SignatureVerificationError."""
    event = stripe.Webhook.construct_event(payload, sig_header, secret, tolerance=tolerance)
    return event.to_dict() if hasattr(event, "to_dict") else dict(event)


def sign_payload(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    """Build a Stripe-Signature header exactly as Stripe does (t=...,v1=HMAC-SHA256(t.payload)).
    Used by tests and by the demo's fake checkout page."""
    ts = int(time.time()) if timestamp is None else timestamp
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


class LiveStripe:
    def __init__(self, settings: Settings):
        self.s = settings
        self.client = stripe.StripeClient(settings.stripe_secret_key)

    def create_checkout(self, *, session_id: int, amount_cents: int, description: str,
                        customer_email: str | None) -> Checkout:
        cs = self.client.checkout.sessions.create(
            params={
                "mode": "payment",
                "currency": "aud",
                "line_items": [{"quantity": 1, "price_data": {
                    "currency": "aud", "unit_amount": amount_cents,
                    "product_data": {"name": description}}}],
                "customer_email": customer_email,
                "metadata": {"booking_session_id": str(session_id)},
                "payment_intent_data": {"metadata": {"booking_session_id": str(session_id)}},
                "success_url": f"{self.s.public_base_url}/?paid={session_id}",
                "cancel_url": f"{self.s.public_base_url}/?cancelled={session_id}",
                "expires_at": int(time.time()) + 24 * 3600,
            },
            options={"idempotency_key": f"checkout-booking-{session_id}-{amount_cents}"},
        )
        return Checkout(cs.id, cs.url)


class FakeStripe:
    _seq = itertools.count(1)

    def __init__(self, settings: Settings):
        self.s = settings
        self.created: dict[str, dict] = {}

    def create_checkout(self, *, session_id: int, amount_cents: int, description: str,
                        customer_email: str | None) -> Checkout:
        cid = f"cs_test_fake{next(self._seq):020d}"
        self.created[cid] = {"session_id": session_id, "amount": amount_cents, "email": customer_email}
        return Checkout(cid, f"{self.s.public_base_url}/demo/checkout/{cid}")

    def completed_event(self, checkout_id: str) -> bytes:
        """The webhook body Stripe would send after a successful payment."""
        c = self.created[checkout_id]
        n = next(self._seq)
        return json.dumps({
            "id": f"evt_fake{n:020d}", "object": "event", "type": "checkout.session.completed",
            "created": int(time.time()), "livemode": False,
            "data": {"object": {
                "id": checkout_id, "object": "checkout.session", "amount_total": c["amount"],
                "currency": "aud", "payment_status": "paid", "status": "complete",
                "payment_intent": f"pi_fake{n:020d}",
                "metadata": {"booking_session_id": str(c["session_id"])}}},
        }).encode()
