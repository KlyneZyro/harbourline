"""HTTP layer: webhooks, the dashboard API and (in fake mode) demo helpers."""
from __future__ import annotations

import base64
import hmac
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

import stripe
from fastapi import Body, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from twilio.request_validator import RequestValidator

from . import workflows
from .config import Settings, get_settings
from .db import Database, utcnow
from .phone import InvalidPhone, display_au, to_e164_au
from .providers import Providers, build_providers
from .providers.auspost import Parcel
from .providers.sms import twiml_reply
from .providers.stripe_pay import FakeStripe, sign_payload, verify_event
from .seed import seed

log = logging.getLogger("harbourline")
STATIC = Path(__file__).parent / "static"


# ---------------------------------------------------------------- request bodies

class CheckoutIn(BaseModel):
    text_link: bool = True


class QuoteIn(BaseModel):
    to_postcode: str = Field(pattern=r"^\d{4}$")
    length_cm: float = 30
    width_cm: float = 20
    height_cm: float = 10
    weight_kg: float = 1.5

    def parcel(self, origin: str) -> Parcel:
        return Parcel(origin, self.to_postcode, self.length_cm, self.width_cm,
                      self.height_cm, self.weight_kg)


class ShipmentIn(QuoteIn):
    client_id: int
    item: str = Field(min_length=1, max_length=80)
    service_code: str
    tracking_id: str | None = None


class DemoSms(BaseModel):
    from_phone: str
    body: str = Field(min_length=1, max_length=480)


class DemoEmail(BaseModel):
    from_addr: str
    subject: str
    body: str


def create_app(settings: Settings | None = None, providers: Providers | None = None) -> FastAPI:
    s = settings or get_settings()
    db = Database(s.db_path)
    p = providers or build_providers(s)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if s.is_fake and db.one("SELECT COUNT(*) AS n FROM clients")["n"] == 0:
            seed(db, s, utcnow())
        yield

    app = FastAPI(title="Harbourline", version="0.1.0", lifespan=lifespan)
    app.state.db, app.state.providers, app.state.settings = db, p, s

    # ------------------------------------------------------------ webhook cores
    # Route handlers and demo helpers both go through these, so the demo exercises real verification.

    def process_twilio(path: str, params: dict[str, str], signature: str) -> str | None:
        url = s.public_base_url.rstrip("/") + path  # the URL Twilio called, not the one behind our proxy
        if not RequestValidator(s.twilio_auth_token).validate(url, params, signature):
            db.log("sms", "rejected", "invalid X-Twilio-Signature", ok=False)
            raise HTTPException(403, "invalid signature")
        try:
            sender = to_e164_au(params.get("From", ""))
        except InvalidPhone:
            sender = params.get("From", "")
        return workflows.handle_inbound_sms(db, p, s, message_sid=params["MessageSid"], from_e164=sender,
                                            body=params.get("Body", ""), now=utcnow())

    def process_stripe(payload: bytes, sig: str) -> str:
        try:
            event = verify_event(payload, sig, s.stripe_webhook_secret)
        except (stripe.SignatureVerificationError, ValueError):
            db.log("stripe", "rejected", "invalid Stripe-Signature", ok=False)
            raise HTTPException(400, "invalid signature") from None
        return workflows.handle_stripe_event(db, p, s, event)

    def process_gmail(envelope: dict) -> int:
        msg = envelope.get("message") or {}
        try:
            data = json.loads(base64.b64decode(msg["data"]))
        except (KeyError, ValueError):
            raise HTTPException(400, "malformed Pub/Sub message") from None
        return workflows.handle_gmail_push(db, p, pubsub_message_id=msg.get("messageId", ""),
                                           history_id=str(data["historyId"]))

    # ------------------------------------------------------------ webhooks

    @app.post("/webhooks/sms")
    async def sms_inbound(request: Request, x_twilio_signature: str = Header("")):
        params = dict((await request.form()).items())
        reply = process_twilio("/webhooks/sms", params, x_twilio_signature)
        return Response(twiml_reply(reply), media_type="application/xml")

    @app.post("/webhooks/sms/status")
    async def sms_status(request: Request, x_twilio_signature: str = Header("")):
        params = dict((await request.form()).items())
        url = s.public_base_url.rstrip("/") + "/webhooks/sms/status"
        if not RequestValidator(s.twilio_auth_token).validate(url, params, x_twilio_signature):
            raise HTTPException(403, "invalid signature")
        workflows.handle_sms_status(db, params.get("MessageSid", ""), params.get("MessageStatus", ""))
        return Response(status_code=204)

    @app.post("/webhooks/stripe")
    async def stripe_webhook(request: Request, stripe_signature: str = Header("")):
        return {"outcome": process_stripe(await request.body(), stripe_signature)}  # raw body, never re-serialised

    @app.post("/webhooks/gmail")
    async def gmail_push(request: Request, token: str = ""):
        if not hmac.compare_digest(token, s.gmail_push_token):
            raise HTTPException(403, "bad push token")
        stored = process_gmail(await request.json())
        return {"stored": stored}  # any 2xx acks the Pub/Sub message

    # ------------------------------------------------------------ dashboard API

    def _require_cron(token: str) -> None:
        if s.cron_token and not hmac.compare_digest(token, s.cron_token):
            raise HTTPException(403, "bad cron token")

    @app.post("/api/tasks/send-confirmations")
    def task_confirmations(ignore_window: bool = False, x_cron_token: str = Header("")):
        _require_cron(x_cron_token)
        now = utcnow()
        if ignore_window and s.is_fake:  # demo only: pretend it is 10am in the business time zone
            now = now.astimezone(s.tz).replace(hour=10).astimezone(now.tzinfo)
        return workflows.send_session_confirmations(db, p, s, now)

    @app.post("/api/tasks/refresh-tracking")
    def task_tracking(x_cron_token: str = Header("")):
        _require_cron(x_cron_token)
        return workflows.refresh_tracking(db, p, s)

    @app.post("/api/sessions/{session_id}/checkout")
    def checkout(session_id: int, body: CheckoutIn = Body(default_factory=CheckoutIn)):
        try:
            return workflows.create_checkout(db, p, session_id, text_link=body.text_link)
        except LookupError:
            raise HTTPException(404, "session not found") from None
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.post("/api/shipping/quote")
    def quote(body: QuoteIn):
        try:
            return [q.__dict__ for q in p.auspost.quote(body.parcel(s.origin_postcode))]
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @app.post("/api/shipments")
    def shipment(body: ShipmentIn):
        try:
            return workflows.create_shipment(db, p, s, client_id=body.client_id, item=body.item,
                                             parcel=body.parcel(s.origin_postcode), service_code=body.service_code,
                                             tracking_id=body.tracking_id)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @app.get("/api/state")
    def state():
        rows = lambda sql, *a: [dict(r) for r in db.all(sql, *a)]  # noqa: E731
        clients = rows("SELECT * FROM clients ORDER BY id")
        for c in clients:
            c["phone_display"] = display_au(c["phone_e164"])
        return {
            "mode": s.provider_mode,
            "business": s.business_name,
            "tz": s.business_tz,
            "clients": clients,
            "sessions": rows("SELECT s.*, c.name FROM sessions s JOIN clients c ON c.id=s.client_id ORDER BY starts_at"),
            "messages": rows("SELECT * FROM messages ORDER BY id"),
            "payments": rows("SELECT * FROM payments ORDER BY id DESC"),
            "shipments": rows("SELECT s.*, c.name FROM shipments s JOIN clients c ON c.id=s.client_id ORDER BY s.id DESC"),
            "activity": rows("SELECT * FROM activity ORDER BY id DESC LIMIT 60"),
        }

    @app.get("/healthz")
    def healthz():
        db.one("SELECT 1")
        return {"ok": True, "mode": s.provider_mode}

    # ------------------------------------------------------------ demo helpers (fake mode only)

    def _demo_only() -> None:
        if not s.is_fake:
            raise HTTPException(404)

    @app.post("/demo/sms")
    def demo_sms(m: DemoSms):
        """Simulate a client texting the business. Signs the request like Twilio, then runs the real webhook path."""
        _demo_only()
        n = db.one("SELECT COUNT(*) AS n FROM messages")["n"]
        params = {"MessageSid": f"SMdemo{n + 1:026d}", "AccountSid": "ACdemo", "From": m.from_phone,
                  "To": s.twilio_from_number, "Body": m.body, "NumMedia": "0"}
        url = s.public_base_url.rstrip("/") + "/webhooks/sms"
        sig = RequestValidator(s.twilio_auth_token).compute_signature(url, params)
        reply = process_twilio("/webhooks/sms", params, sig)
        db.log("sms", "verified", "X-Twilio-Signature valid (HMAC-SHA1)")
        return {"reply": reply, "twiml": twiml_reply(reply)}

    @app.post("/demo/sms/forged")
    def demo_forged():
        """Show that an unsigned request is rejected."""
        _demo_only()
        try:
            process_twilio("/webhooks/sms", {"MessageSid": "SMforged", "From": "+61400000000", "Body": "Y"}, "bogus")
        except HTTPException as e:
            return {"status": e.status_code, "detail": e.detail}
        return {"status": 200}

    @app.post("/demo/email")
    def demo_email(m: DemoEmail):
        _demo_only()
        history_id = p.gmail.deliver(m.from_addr, m.subject, m.body)  # type: ignore[attr-defined]
        envelope = {"message": {"messageId": f"pubsub-{history_id}", "data": base64.b64encode(
            json.dumps({"emailAddress": s.gmail_sender, "historyId": history_id}).encode()).decode()},
            "subscription": "projects/demo/subscriptions/gmail-push"}
        return {"stored": process_gmail(envelope)}

    @app.get("/demo/checkout/{checkout_id}", response_class=HTMLResponse)
    def demo_checkout_page(checkout_id: str):
        _demo_only()
        pay = db.one("SELECT p.*, s.service FROM payments p JOIN sessions s ON s.id=p.session_id "
                     "WHERE checkout_id=?", checkout_id)
        if pay is None:
            raise HTTPException(404)
        return (STATIC / "checkout.html").read_text().replace("{{service}}", pay["service"]).replace(
            "{{amount}}", f"{pay['amount_cents'] / 100:.2f}").replace("{{id}}", checkout_id)

    @app.post("/demo/checkout/{checkout_id}/pay")
    def demo_checkout_pay(checkout_id: str):
        _demo_only()
        if not isinstance(p.payments, FakeStripe) or checkout_id not in p.payments.created:
            raise HTTPException(404)
        payload = p.payments.completed_event(checkout_id)
        outcome = process_stripe(payload, sign_payload(payload, s.stripe_webhook_secret))
        db.log("stripe", "verified", "Stripe-Signature valid (HMAC-SHA256, 5 min tolerance)")
        return RedirectResponse(f"/?{urlencode({'paid': outcome})}", status_code=303)

    @app.post("/demo/stripe/replay")
    def demo_stripe_replay():
        """Redeliver the most recent Stripe event to show it is applied only once."""
        _demo_only()
        last = db.one("SELECT event_id FROM webhook_events WHERE provider='stripe' ORDER BY received_at DESC LIMIT 1")
        if last is None or not isinstance(p.payments, FakeStripe):
            return {"outcome": "no event yet"}
        # rebuild the identical event body
        evt = {"id": last["event_id"], "type": "checkout.session.completed", "data": {"object": {}}}
        payload = json.dumps(evt).encode()
        return {"outcome": process_stripe(payload, sign_payload(payload, s.stripe_webhook_secret))}

    @app.post("/demo/reset")
    def demo_reset():
        _demo_only()
        seed(db, s, utcnow())
        return {"ok": True}

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


