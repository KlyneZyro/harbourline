"""Business workflows. Every function is provider-agnostic: it only talks to the adapters."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from . import autoreply
from .config import Settings
from .db import Database, iso, parse_iso
from .phone import display_au
from .providers import Providers
from .providers.auspost import FakeAusPost, Parcel, fake_tracking_id
from .providers.gmail import InboundEmail

log = logging.getLogger("harbourline")

AUTOREPLY_COOLDOWN = timedelta(hours=6)


def first_name(name: str) -> str:
    return name.split()[0] if name else "there"


def local_when(settings: Settings, starts_at_utc: str) -> str:
    dt = parse_iso(starts_at_utc).astimezone(settings.tz)
    return dt.strftime("%a %-d %b at %-I:%M%p").replace("AM", "am").replace("PM", "pm")


def in_send_window(settings: Settings, now: datetime) -> bool:
    hour = now.astimezone(settings.tz).hour
    return settings.send_window_start <= hour < settings.send_window_end


# ----------------------------------------------------------------- outbound SMS / email

def send_sms(db: Database, p: Providers, client, body: str) -> str | None:
    """Send an SMS unless the client opted out. Writes the message row after the provider accepts it."""
    if client["sms_opt_out"]:
        db.log("sms", "skipped", f"{client['name']} has opted out of SMS", ok=True)
        return None
    sid = p.sms.send(client["phone_e164"], body)
    db.run("INSERT INTO messages(client_id, channel, direction, address, body, provider_id, status) "
           "VALUES (?, 'sms', 'out', ?, ?, ?, 'queued')", client["id"], client["phone_e164"], body, sid)
    db.log("sms", "outbound", f"to {display_au(client['phone_e164'])}: {body[:60]}")
    return sid


def send_email(db: Database, p: Providers, client_id: int | None, to: str, subject: str, text: str) -> str:
    mid = p.gmail.send(to, subject, text)
    db.run("INSERT INTO messages(client_id, channel, direction, address, subject, body, provider_id) "
           "VALUES (?, 'email', 'out', ?, ?, ?, ?)", client_id, to, subject, text, mid)
    db.log("gmail", "sent", f"to {to}: {subject}")
    return mid


# ----------------------------------------------------------------- "confirm your session"

def confirmation_text(settings: Settings, client, session) -> str:
    return (f"Hi {first_name(client['name'])}, it's {settings.business_name}. Confirming your "
            f"{session['service']} with {session['practitioner']} on "
            f"{local_when(settings, session['starts_at'])}. "
            f"Reply Y to confirm, N to cancel or R to reschedule. Reply STOP to opt out.")


def send_session_confirmations(db: Database, p: Providers, s: Settings, now: datetime,
                               horizon_hours: int = 48) -> dict:
    """Text every booked session in the next `horizon_hours` that hasn't been asked yet.

    Safe to run from cron every few minutes: each session is claimed with a conditional UPDATE
    before sending, so overlapping runs cannot double-text a client.
    """
    if not in_send_window(s, now):
        return {"sent": 0, "skipped": "outside send window"}
    due = db.all(
        "SELECT s.*, c.name, c.phone_e164, c.email, c.sms_opt_out, c.id AS cid FROM sessions s "
        "JOIN clients c ON c.id = s.client_id WHERE s.status='booked' AND s.confirm_sent_at IS NULL "
        "AND s.starts_at > ? AND s.starts_at <= ? ORDER BY s.starts_at",
        iso(now), iso(now + timedelta(hours=horizon_hours)))
    sent = emailed = 0
    for row in due:
        claimed = db.run("UPDATE sessions SET confirm_sent_at=? WHERE id=? AND confirm_sent_at IS NULL",
                         iso(now), row["id"]).rowcount
        if not claimed:
            continue
        client = {"id": row["cid"], "name": row["name"], "phone_e164": row["phone_e164"],
                  "sms_opt_out": row["sms_opt_out"]}
        try:
            if row["sms_opt_out"]:
                # Spam Act: an opted-out number gets no more texts. Fall back to email.
                send_email(db, p, row["cid"], row["email"], f"Please confirm your session, "
                           f"{local_when(s, row['starts_at'])}",
                           confirmation_text(s, client, row).replace(" Reply STOP to opt out.", "")
                           .replace("Reply Y", "Reply to this email with Y"))
                emailed += 1
            else:
                send_sms(db, p, client, confirmation_text(s, client, row))
                sent += 1
        except Exception:
            db.run("UPDATE sessions SET confirm_sent_at=NULL WHERE id=?", row["id"])  # release the claim
            log.exception("confirmation failed for session %s", row["id"])
            db.log("sms", "error", f"confirmation for session {row['id']} failed; will retry", ok=False)
    return {"sent": sent, "emailed": emailed}


# ----------------------------------------------------------------- inbound SMS

def _next_session(db: Database, client_id: int, now: datetime):
    return db.one("SELECT * FROM sessions WHERE client_id=? AND starts_at > ? "
                  "AND status IN ('booked','confirmed','reschedule_requested') ORDER BY starts_at LIMIT 1",
                  client_id, iso(now))


def handle_inbound_sms(db: Database, p: Providers, s: Settings, *, message_sid: str, from_e164: str,
                       body: str, now: datetime) -> str | None:
    """Process one inbound text and return the reply body (sent back as TwiML), or None.

    The caller has already verified the Twilio signature. Idempotent on MessageSid: Twilio retries
    on timeouts, and a retried message must not cancel a session twice or send a second reply.
    """
    client = db.one("SELECT * FROM clients WHERE phone_e164=?", from_e164)
    intent = autoreply.classify(body, opted_out=bool(client and client["sms_opt_out"]))
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO messages(client_id, channel, direction, address, body, intent, provider_id, status) "
            "VALUES (?, 'sms', 'in', ?, ?, ?, ?, 'received') ON CONFLICT(provider_id) DO NOTHING",
            (client["id"] if client else None, from_e164, body, intent, message_sid))
        if cur.rowcount == 0:
            conn.execute("INSERT INTO activity(provider, kind, detail) VALUES ('sms','duplicate',?)",
                         (f"ignored retry of {message_sid}",))
            return None

        reply, staff_note = _decide(conn, s, client, intent, body, now)

    db.log("sms", "inbound", f"from {display_au(from_e164)} [{intent}]: {body[:60]}")
    if staff_note and client:
        send_email(db, p, client["id"], s.staff_email, staff_note[0], staff_note[1])
    if reply:
        # The reply goes back in the webhook response (TwiML); record it so the thread is complete.
        db.run("INSERT INTO messages(client_id, channel, direction, address, body, provider_id, status) "
               "VALUES (?, 'sms', 'out', ?, ?, ?, 'twiml')",
               client["id"] if client else None, from_e164, reply, f"{message_sid}-reply")
    return reply


def _decide(conn, s: Settings, client, intent: str, body: str, now: datetime):
    """Pure-ish decision table. Returns (reply text or None, (subject, body) for staff or None)."""
    biz = s.business_name
    if client is None:
        return (f"Thanks for texting {biz}. We couldn't match this number to a booking. "
                f"Reply with your name and a team member will get back to you."), None

    name = first_name(client["name"])
    if intent == "opt_out":
        conn.execute("UPDATE clients SET sms_opt_out=1 WHERE id=?", (client["id"],))
        return None, None  # Twilio sends the carrier-standard opt-out confirmation itself
    if intent == "opt_in":
        conn.execute("UPDATE clients SET sms_opt_out=0 WHERE id=?", (client["id"],))
        return None, None  # likewise, Twilio confirms the re-subscribe
    if intent == "help":
        return f"{biz}: session reminders and replies. Reply Y/N/R to a reminder. Reply STOP to opt out.", None

    session = conn.execute(
        "SELECT * FROM sessions WHERE client_id=? AND starts_at > ? "
        "AND status IN ('booked','confirmed','reschedule_requested') ORDER BY starts_at LIMIT 1",
        (client["id"], iso(now))).fetchone()
    when = local_when(s, session["starts_at"]) if session else ""

    if intent in ("confirm", "decline", "reschedule") and session is None:
        return f"Hi {name}, we couldn't find an upcoming session for you. A team member will be in touch.", None
    if intent == "confirm":
        conn.execute("UPDATE sessions SET status='confirmed' WHERE id=?", (session["id"],))
        return f"Thanks {name}, you're confirmed for {when}. See you then!", None
    if intent == "decline":
        conn.execute("UPDATE sessions SET status='cancelled' WHERE id=?", (session["id"],))
        return (f"No worries {name}, your {when} session is cancelled. Reply R any time to book a new time.",
                (f"Cancelled by SMS: {client['name']}, {when}",
                 f"{client['name']} cancelled their {session['service']} on {when} by replying N."))
    if intent == "reschedule":
        conn.execute("UPDATE sessions SET status='reschedule_requested' WHERE id=?", (session["id"],))
        return (f"Thanks {name}, we'll text you some new times for your session shortly.",
                (f"Reschedule request: {client['name']}, {when}",
                 f"{client['name']} asked to reschedule {session['service']} on {when}.\n\nTheir message: {body}"))

    # Free text: one automated acknowledgement per cooldown window, then stay quiet so two
    # auto-responders can never ping-pong. Staff always get the message.
    last = client["last_autoreply_at"]
    staff = (f"New SMS from {client['name']}", f"{client['name']} ({display_au(client['phone_e164'])}) wrote:\n\n{body}")
    if last and now - parse_iso(last) < AUTOREPLY_COOLDOWN:
        return None, staff
    conn.execute("UPDATE clients SET last_autoreply_at=? WHERE id=?", (iso(now), client["id"]))
    if in_send_window(s, now):
        return f"Thanks {name}! We've passed your message to the front desk and will reply shortly.", staff
    return f"Thanks {name}! We're closed right now and will reply after {s.send_window_start}am.", staff


def handle_sms_status(db: Database, message_sid: str, status: str) -> bool:
    return db.run("UPDATE messages SET status=? WHERE provider_id=?", status, message_sid).rowcount == 1


# ----------------------------------------------------------------- Gmail inbound

def handle_gmail_push(db: Database, p: Providers, *, pubsub_message_id: str, history_id: str) -> int:
    """Pub/Sub push from Gmail watch(). Returns the number of new emails stored."""
    with db.tx() as conn:
        cur = conn.execute("INSERT INTO webhook_events(provider, event_id, event_type, verified) "
                           "VALUES ('gmail', ?, 'push', 1) ON CONFLICT DO NOTHING", (pubsub_message_id,))
        if cur.rowcount == 0:
            return 0
        row = conn.execute("SELECT value FROM kv WHERE key='gmail_history_id'").fetchone()
    start = row["value"] if row else str(int(history_id) - 1)
    emails, latest = p.gmail.new_messages_since(start)
    stored = sum(_store_email(db, e) for e in emails)
    db.run("INSERT INTO kv(key, value) VALUES ('gmail_history_id', ?) "
           "ON CONFLICT(key) DO UPDATE SET value=excluded.value", latest)
    return stored


def _store_email(db: Database, e: InboundEmail) -> int:
    client = db.one("SELECT id FROM clients WHERE lower(email)=?", e.from_addr)
    cur = db.run("INSERT INTO messages(client_id, channel, direction, address, subject, body, provider_id, status) "
                 "VALUES (?, 'email', 'in', ?, ?, ?, ?, 'received') ON CONFLICT(provider_id) DO NOTHING",
                 client["id"] if client else None, e.from_addr, e.subject, e.snippet, e.message_id)
    if cur.rowcount:
        db.log("gmail", "inbound", f"from {e.from_addr}: {e.subject}")
    return cur.rowcount


# ----------------------------------------------------------------- Stripe

def create_checkout(db: Database, p: Providers, session_id: int, *, text_link: bool) -> dict:
    row = db.one("SELECT s.*, c.name, c.email, c.id AS cid, c.phone_e164, c.sms_opt_out FROM sessions s "
                 "JOIN clients c ON c.id=s.client_id WHERE s.id=?", session_id)
    if row is None:
        raise LookupError("session not found")
    if row["paid"]:
        raise ValueError("session already paid")
    existing = db.one("SELECT * FROM payments WHERE session_id=? AND status='open'", session_id)
    if existing:
        checkout_url = existing["checkout_url"]
    else:
        co = p.payments.create_checkout(session_id=session_id, amount_cents=row["price_cents"],
                                        description=f"{row['service']} with {row['practitioner']}",
                                        customer_email=row["email"])
        db.run("INSERT INTO payments(session_id, checkout_id, checkout_url, amount_cents) VALUES (?,?,?,?)",
               session_id, co.id, co.url, row["price_cents"])
        db.log("stripe", "checkout", f"created {co.id} for session {session_id} (${row['price_cents'] / 100:.2f})")
        checkout_url = co.url
    if text_link:
        client = {"id": row["cid"], "name": row["name"], "phone_e164": row["phone_e164"],
                  "sms_opt_out": row["sms_opt_out"]}
        send_sms(db, p, client, f"Hi {first_name(row['name'])}, here's your secure payment link for "
                 f"{row['service']} (${row['price_cents'] / 100:.2f}): {checkout_url}")
    return {"url": checkout_url}


def handle_stripe_event(db: Database, p: Providers, s: Settings, event: dict) -> str:
    """Apply one verified Stripe event exactly once. Returns a short outcome string."""
    etype, obj = event["type"], event["data"]["object"]
    email_after = None
    with db.tx() as conn:
        if conn.execute("INSERT INTO webhook_events(provider, event_id, event_type, verified) "
                        "VALUES ('stripe', ?, ?, 1) ON CONFLICT DO NOTHING",
                        (event["id"], etype)).rowcount == 0:
            conn.execute("INSERT INTO activity(provider, kind, detail) VALUES ('stripe', 'duplicate', ?)",
                         (f"{event['id']} already processed, ignored",))
            return "duplicate"

        if etype in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
            if obj.get("payment_status") != "paid":
                outcome = "awaiting async payment"
            else:
                pay = conn.execute("SELECT * FROM payments WHERE checkout_id=?", (obj["id"],)).fetchone()
                if pay is None:
                    outcome = "unknown checkout"
                elif obj.get("amount_total") != pay["amount_cents"] or obj.get("currency") != "aud":
                    outcome = "amount mismatch, flagged"
                else:
                    conn.execute("UPDATE payments SET status='paid', payment_intent_id=? WHERE id=?",
                                 (obj.get("payment_intent"), pay["id"]))
                    conn.execute("UPDATE sessions SET paid=1 WHERE id=?", (pay["session_id"],))
                    outcome = "paid"
                    email_after = pay["session_id"]
        elif etype in ("checkout.session.expired", "checkout.session.async_payment_failed"):
            conn.execute("UPDATE payments SET status=? WHERE checkout_id=? AND status='open'",
                         ("expired" if etype.endswith("expired") else "failed", obj["id"]))
            outcome = etype.rsplit(".", 1)[1]
        elif etype == "charge.refunded":
            conn.execute("UPDATE payments SET status='refunded' WHERE payment_intent_id=?",
                         (obj.get("payment_intent"),))
            conn.execute("UPDATE sessions SET paid=0 WHERE id IN "
                         "(SELECT session_id FROM payments WHERE payment_intent_id=?)", (obj.get("payment_intent"),))
            outcome = "refunded"
        else:
            outcome = "ignored"
        conn.execute("UPDATE webhook_events SET outcome=? WHERE provider='stripe' AND event_id=?",
                     (outcome, event["id"]))
        conn.execute("INSERT INTO activity(provider, kind, detail, ok) VALUES ('stripe', 'webhook', ?, ?)",
                     (f"{etype} -> {outcome}", int("mismatch" not in outcome)))

    if email_after:  # side effects after commit; a failure here never un-marks the payment
        row = db.one("SELECT s.*, c.name, c.email, c.id AS cid FROM sessions s JOIN clients c "
                     "ON c.id=s.client_id WHERE s.id=?", email_after)
        try:
            send_email(db, p, row["cid"], row["email"], f"Receipt: {row['service']}, {local_when(s, row['starts_at'])}",
                       f"Hi {first_name(row['name'])},\n\nThanks, we've received ${row['price_cents'] / 100:.2f} AUD "
                       f"for your {row['service']} with {row['practitioner']} on "
                       f"{local_when(s, row['starts_at'])}.\n\n{s.business_name}")
        except Exception:
            log.exception("receipt email failed")
            db.log("gmail", "error", f"receipt for session {email_after} failed", ok=False)
    return outcome


# ----------------------------------------------------------------- Australia Post

def create_shipment(db: Database, p: Providers, s: Settings, *, client_id: int, item: str, parcel: Parcel,
                    service_code: str, tracking_id: str | None = None) -> dict:
    quotes = {q.code: q for q in p.auspost.quote(parcel)}
    if service_code not in quotes:
        raise ValueError(f"service {service_code} not available for this parcel")
    if tracking_id is None:
        if not isinstance(p.auspost, FakeAusPost):
            raise ValueError("tracking_id required: create the label in MyPost Business / the Shipping API")
        tracking_id = fake_tracking_id(f"{client_id}-{item}-{datetime.now().timestamp()}")
    if isinstance(p.auspost, FakeAusPost):
        p.auspost.register(tracking_id, parcel.to_postcode)
    db.run("INSERT INTO shipments(client_id, item, to_postcode, service_code, postage_cents, tracking_id) "
           "VALUES (?,?,?,?,?,?)", client_id, item, parcel.to_postcode, service_code,
           quotes[service_code].price_cents, tracking_id)
    db.log("auspost", "shipment", f"{item} via {quotes[service_code].name} -> {parcel.to_postcode} ({tracking_id})")
    return {"tracking_id": tracking_id, "postage_cents": quotes[service_code].price_cents}


def refresh_tracking(db: Database, p: Providers, s: Settings) -> dict:
    """Poll Australia Post for every undelivered parcel (batched 10 per call) and text on delivery."""
    rows = db.all("SELECT * FROM shipments WHERE status != 'Delivered' OR delivered_notified = 0")
    if not rows:
        return {"checked": 0, "notified": 0}
    results = {r.tracking_id: r for r in p.auspost.track([r["tracking_id"] for r in rows])}
    notified = 0
    for row in rows:
        r = results.get(row["tracking_id"])
        if r is None:
            continue
        db.run("UPDATE shipments SET status=?, events_json=?, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') "
               "WHERE id=?", r.status, json.dumps(r.events), row["id"])
        if r.status == "Delivered" and not row["delivered_notified"]:
            if db.run("UPDATE shipments SET delivered_notified=1 WHERE id=? AND delivered_notified=0",
                      row["id"]).rowcount:
                client = db.one("SELECT * FROM clients WHERE id=?", row["client_id"])
                send_sms(db, p, client, f"Hi {first_name(client['name'])}, your {row['item']} from "
                         f"{s.business_name} has been delivered by Australia Post ({row['tracking_id']}).")
                notified += 1
    return {"checked": len(rows), "notified": notified}
