from __future__ import annotations

import base64
import email
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app import workflows
from app.config import Settings
from app.providers.auspost import FakeAusPost, LiveAusPost, Parcel, RateLimiter, batched
from app.providers.gmail import LiveGmail, build_raw, parse_from
from app.providers.sms import TwilioSms


def push(client, history_id, mid="ps-1", token="push-secret"):
    data = base64.b64encode(json.dumps({"emailAddress": "hello@x", "historyId": history_id}).encode()).decode()
    return client.post(f"/webhooks/gmail?token={token}", json={"message": {"data": data, "messageId": mid}})


def test_gmail_raw_message_is_valid_rfc2822():
    raw = build_raw("Saltbush", "hello@saltbush.example", "mia@example.com", "Receipt ✓", "Thanks")
    msg = email.message_from_bytes(base64.urlsafe_b64decode(raw))
    assert msg["To"] == "mia@example.com" and "Saltbush" in msg["From"]
    assert parse_from("Mia T <Mia@Example.com>") == "mia@example.com"


def test_gmail_push_requires_token_and_dedupes(client):
    assert push(client, 1, token="wrong").status_code == 403
    hid = client.p.gmail.deliver("Mia.Thompson@example.com", "Parking?", "Is there parking?")
    assert push(client, hid).json() == {"stored": 1}
    assert push(client, hid).json() == {"stored": 0}  # Pub/Sub redelivery
    row = client.db.one("SELECT * FROM messages WHERE channel='email' AND direction='in'")
    assert row["client_id"] == 1 and row["subject"] == "Parking?"
    hid2 = client.p.gmail.deliver("stranger@example.org", "Hello", "...")
    assert push(client, hid2, mid="ps-2").json() == {"stored": 1}  # only the new one, via stored cursor


def test_live_gmail_send_and_history_against_mock_api():
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path))
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        assert req.headers["Authorization"] == "Bearer at"
        if req.url.path.endswith("/messages/send"):
            assert "raw" in json.loads(req.content)
            return httpx.Response(200, json={"id": "18c0"})
        if req.url.path.endswith("/history"):
            return httpx.Response(200, json={"historyId": "12", "history": [{"messagesAdded": [{"message": {"id": "m1"}}]}]})
        return httpx.Response(200, json={"id": "m1", "snippet": "hi", "payload": {"headers": [
            {"name": "From", "value": "Mia <mia@example.com>"}, {"name": "Subject", "value": "Q"}]}})

    g = LiveGmail(Settings(gmail_refresh_token="rt"), httpx.Client(transport=httpx.MockTransport(handler)))
    assert g.send("mia@example.com", "Hi", "Body") == "18c0"
    emails, latest = g.new_messages_since("10")
    assert latest == "12" and emails[0].from_addr == "mia@example.com"
    assert sum(1 for m, p in seen if p == "/token") == 1  # token cached


def test_live_twilio_send_form_against_mock_api():
    def handler(req: httpx.Request):
        form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
        assert req.url.path == "/2010-04-01/Accounts/ACx/Messages.json"
        assert form["To"] == "%2B61412345678" and form["From"] == "%2B61480000000"
        assert "StatusCallback" in form
        return httpx.Response(201, json={"sid": "SM123"})

    s = Settings(twilio_account_sid="ACx", twilio_auth_token="t", twilio_from_number="+61480000000")
    assert TwilioSms(s, httpx.Client(transport=httpx.MockTransport(handler))).send("+61412345678", "hi") == "SM123"


def test_parcel_validation():
    with pytest.raises(ValueError):
        Parcel("2000", "31", 10, 10, 10, 1).validate()
    with pytest.raises(ValueError):
        Parcel("2000", "3121", 10, 10, 10, 30).validate()


def test_live_pac_quote_handles_single_service_object():
    def handler(req: httpx.Request):
        assert req.headers["AUTH-KEY"] == "pac"
        assert req.url.params["to_postcode"] == "3121"
        return httpx.Response(200, json={"services": {"service": {"code": "AUS_PARCEL_REGULAR", "name": "Parcel Post", "price": "12.45"}}})

    a = LiveAusPost(Settings(auspost_pac_key="pac"), httpx.Client(transport=httpx.MockTransport(handler)))
    q = a.quote(Parcel("2000", "3121", 30, 20, 8, 1.2))
    assert [(x.code, x.price_cents) for x in q] == [("AUS_PARCEL_REGULAR", 1245)]


def test_live_tracking_batches_and_auth():
    calls = []

    def handler(req: httpx.Request):
        ids = req.url.params["tracking_ids"].split(",")
        calls.append(len(ids))
        assert req.headers["Account-Number"] == "0001234567" and req.headers["Authorization"].startswith("Basic ")
        return httpx.Response(200, json={"tracking_results": [
            {"tracking_id": i, "status": "Delivered", "trackable_items": [{"events": [{"description": "Delivered", "location": "X", "date": "d"}]}]}
            for i in ids]})

    a = LiveAusPost(Settings(auspost_account_number="0001234567", auspost_api_key="k", auspost_api_password="p"),
                    httpx.Client(transport=httpx.MockTransport(handler)))
    a.limiter = RateLimiter(10, sleep=lambda s: None)
    out = a.track([f"T{i}" for i in range(23)])
    assert calls == [10, 10, 3] and len(out) == 23 and out[0].status == "Delivered"


def test_rate_limiter_waits_when_window_full():
    t = {"now": 0.0}
    slept = []
    rl = RateLimiter(2, clock=lambda: t["now"], sleep=lambda s: (slept.append(s), t.__setitem__("now", t["now"] + s)))
    for _ in range(3):
        rl.wait()
    assert slept == [60.0]
    assert batched(list(range(11))) == [list(range(10)), [10]]


def test_shipment_tracks_to_delivery_and_texts_once(client):
    q = client.post("/api/shipping/quote", json={"to_postcode": "3121", "weight_kg": 1.2}).json()
    assert {x["code"] for x in q} == {"AUS_PARCEL_REGULAR", "AUS_PARCEL_EXPRESS"}
    r = client.post("/api/shipments", json={"to_postcode": "3121", "client_id": 3, "item": "Band set",
                                            "service_code": "AUS_PARCEL_REGULAR"})
    tid = r.json()["tracking_id"]
    start = datetime.now(UTC)
    fake: FakeAusPost = client.p.auspost
    fake.clock = lambda: start + timedelta(minutes=10)
    assert workflows.refresh_tracking(client.db, client.p, client.s)["notified"] == 1
    assert workflows.refresh_tracking(client.db, client.p, client.s) == {"checked": 0, "notified": 0}
    row = client.db.one("SELECT * FROM shipments WHERE tracking_id=?", tid)
    assert row["status"] == "Delivered" and len(json.loads(row["events_json"])) == 5
    assert sum("has been delivered" in b for _, _, b in client.p.sms.sent) == 1


def test_bad_quote_input_is_422(client):
    assert client.post("/api/shipping/quote", json={"to_postcode": "31"}).status_code == 422
    assert client.post("/api/shipping/quote", json={"to_postcode": "3121", "weight_kg": 40}).status_code == 422
