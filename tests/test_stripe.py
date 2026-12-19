from __future__ import annotations

import json
import time

from app.providers.stripe_pay import sign_payload


def checkout(client, session_id=2):
    r = client.post(f"/api/sessions/{session_id}/checkout", json={"text_link": True})
    assert r.status_code == 200
    return client.db.one("SELECT * FROM payments WHERE session_id=?", session_id)


def event(checkout_id, amount, etype="checkout.session.completed", eid="evt_1", **extra):
    obj = {"id": checkout_id, "object": "checkout.session", "amount_total": amount, "currency": "aud",
           "payment_status": "paid", "payment_intent": "pi_1", **extra}
    return json.dumps({"id": eid, "object": "event", "type": etype, "data": {"object": obj}}).encode()


def post(client, payload, secret="whsec_test", ts=None):
    return client.post("/webhooks/stripe", content=payload,
                       headers={"Stripe-Signature": sign_payload(payload, secret, ts), "Content-Type": "application/json"})


def test_checkout_texts_link_and_reuses_open_checkout(client):
    pay = checkout(client)
    assert pay["amount_cents"] == 8500 and pay["status"] == "open"
    assert client.p.sms.sent[-1][2].startswith("Hi Jack, here's your secure payment link")
    checkout(client)
    assert client.db.one("SELECT COUNT(*) n FROM payments")["n"] == 1


def test_paid_session_cannot_checkout_again(client):
    assert client.post("/api/sessions/3/checkout", json={}).status_code == 409


def test_bad_signature_and_stale_timestamp_rejected(client):
    pay = checkout(client)
    payload = event(pay["checkout_id"], 8500)
    assert post(client, payload, secret="whsec_wrong").status_code == 400
    assert post(client, payload, ts=int(time.time()) - 3600).status_code == 400
    assert client.db.one("SELECT paid FROM sessions WHERE id=2")["paid"] == 0


def test_completed_marks_paid_once_and_emails_receipt(client):
    pay = checkout(client)
    payload = event(pay["checkout_id"], 8500)
    assert post(client, payload).json() == {"outcome": "paid"}
    assert post(client, payload).json() == {"outcome": "duplicate"}
    assert client.db.one("SELECT paid FROM sessions WHERE id=2")["paid"] == 1
    receipts = [m for m in client.p.gmail.sent if m["subject"].startswith("Receipt")]
    assert len(receipts) == 1 and receipts[0]["to"] == "jack.nguyen@example.com"


def test_amount_mismatch_is_flagged_not_paid(client):
    pay = checkout(client)
    assert post(client, event(pay["checkout_id"], 100)).json() == {"outcome": "amount mismatch, flagged"}
    assert client.db.one("SELECT paid FROM sessions WHERE id=2")["paid"] == 0


def test_async_payment_waits_for_success_event(client):
    pay = checkout(client)
    assert post(client, event(pay["checkout_id"], 8500, payment_status="unpaid")).json()["outcome"] == "awaiting async payment"
    ok = event(pay["checkout_id"], 8500, etype="checkout.session.async_payment_succeeded", eid="evt_2")
    assert post(client, ok).json()["outcome"] == "paid"


def test_refund_unmarks_session(client):
    pay = checkout(client)
    post(client, event(pay["checkout_id"], 8500))
    refund = json.dumps({"id": "evt_r", "type": "charge.refunded",
                         "data": {"object": {"id": "ch_1", "object": "charge", "payment_intent": "pi_1"}}}).encode()
    assert post(client, refund).json()["outcome"] == "refunded"
    assert client.db.one("SELECT paid FROM sessions WHERE id=2")["paid"] == 0


def test_demo_checkout_page_runs_the_real_webhook_path(client):
    pay = checkout(client)
    assert "Pay A$ 85.00" in client.get(f"/demo/checkout/{pay['checkout_id']}").text
    r = client.post(f"/demo/checkout/{pay['checkout_id']}/pay", follow_redirects=False)
    assert r.status_code == 303
    assert client.db.one("SELECT status FROM payments WHERE id=?", pay["id"])["status"] == "paid"
    assert client.post("/demo/stripe/replay").json() == {"outcome": "duplicate"}
