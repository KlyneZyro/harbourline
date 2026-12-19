from __future__ import annotations

from twilio.request_validator import RequestValidator

from app import autoreply, workflows
from app.db import utcnow
from app.phone import InvalidPhone, display_au, to_e164_au

URL = "https://studio.example/webhooks/sms"


def text(client, frm: str, body: str, sid: str, signature: str | None = None):
    params = {"MessageSid": sid, "From": frm, "To": "+61480000000", "Body": body}
    sig = signature or RequestValidator("test-twilio-token").compute_signature(URL, params)
    return client.post("/webhooks/sms", data=params, headers={"X-Twilio-Signature": sig})


def test_au_phone_normalisation():
    for raw in ("0412 345 678", "412345678", "+61 412 345 678", "61412345678", "(04) 1234 5678", "0061412345678"):
        assert to_e164_au(raw) in ("+61412345678", "+61412345678")
    assert display_au("+61412345678") == "0412 345 678"
    for bad in ("02 9876 5432", "12345", ""):
        try:
            to_e164_au(bad)
            raise AssertionError(bad)
        except InvalidPhone:
            pass


def test_keyword_classification():
    c = autoreply.classify
    assert c("Y", opted_out=False) == "confirm"
    assert c("yes!", opted_out=False) == "confirm"
    assert c("Yes see you then", opted_out=False) == "confirm"
    assert c("n", opted_out=False) == "decline"
    assert c("STOP", opted_out=False) == "opt_out"
    assert c("cancel", opted_out=False) == "opt_out"          # Twilio treats CANCEL as opt-out
    assert c("YES", opted_out=True) == "opt_in"
    assert c("Sorry, can't make it tomorrow", opted_out=False) == "reschedule"
    assert c("Can I bring my own mat?", opted_out=False) == "other"


def test_forged_webhook_is_rejected_and_nothing_is_stored(client):
    r = text(client, "0412345678", "Y", "SM1", signature="not-a-real-signature")
    assert r.status_code == 403
    assert client.db.one("SELECT COUNT(*) n FROM messages")["n"] == 0


def test_signature_uses_public_url_not_internal_host(client):
    params = {"MessageSid": "SM1", "From": "+61412345678", "Body": "Y"}
    wrong = RequestValidator("test-twilio-token").compute_signature("http://10.0.0.5:8000/webhooks/sms", params)
    assert client.post("/webhooks/sms", data=params, headers={"X-Twilio-Signature": wrong}).status_code == 403


def test_y_confirms_next_session_with_twiml_reply(client):
    r = text(client, "+61412345678", "Y", "SM2")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/xml")
    assert "<Message>Thanks Mia, you're confirmed for" in r.text
    assert client.db.one("SELECT status FROM sessions WHERE client_id=1")["status"] == "confirmed"


def test_twilio_retry_is_idempotent(client):
    text(client, "+61412345678", "N", "SM3")
    r = text(client, "+61412345678", "N", "SM3")
    assert "<Message>" not in r.text
    assert client.db.one("SELECT COUNT(*) n FROM messages WHERE direction='in'")["n"] == 1
    staff_mails = [m for m in client.p.gmail.sent if m["to"] == client.s.staff_email]
    assert len(staff_mails) == 1 and "Cancelled by SMS" in staff_mails[0]["subject"]


def test_reschedule_alerts_staff_by_email(client):
    r = text(client, "0434 567 890", "Sorry can't make it, can we move it?", "SM4")
    assert "new times" in r.text
    assert client.db.one("SELECT status FROM sessions WHERE client_id=3")["status"] == "reschedule_requested"
    assert any("Reschedule request: Olivia Brown" in m["subject"] for m in client.p.gmail.sent)


def test_stop_opts_out_and_reminders_fall_back_to_email(client):
    r = text(client, "0412345678", "STOP", "SM5")
    assert "<Message>" not in r.text  # Twilio sends the standard opt-out confirmation itself
    assert client.db.one("SELECT sms_opt_out FROM clients WHERE id=1")["sms_opt_out"] == 1
    now = utcnow().astimezone(client.s.tz).replace(hour=10).astimezone(utcnow().tzinfo)
    workflows.send_session_confirmations(client.db, client.p, client.s, now)
    assert not any(to == "+61412345678" for _, to, _ in client.p.sms.sent)
    assert any(m["to"] == "mia.thompson@example.com" and "Please confirm" in m["subject"] for m in client.p.gmail.sent)
    text(client, "0412345678", "START", "SM6")
    assert client.db.one("SELECT sms_opt_out FROM clients WHERE id=1")["sms_opt_out"] == 0


def test_free_text_autoreply_has_cooldown(client):
    first = text(client, "0423456789", "Can I bring my own mat?", "SM7")
    second = text(client, "0423456789", "Also, parking?", "SM8")
    assert "front desk" in first.text or "closed" in first.text
    assert "<Message>" not in second.text
    assert sum("New SMS from Jack" in m["subject"] for m in client.p.gmail.sent) == 2  # staff see both


def test_unknown_number_gets_generic_reply(client):
    r = text(client, "0499 999 999", "hi", "SM9")
    assert "couldn't match this number" in r.text


def test_status_callback_updates_delivery_status(client):
    sid = workflows.send_sms(client.db, client.p, client.db.one("SELECT * FROM clients WHERE id=2"), "hello")
    params = {"MessageSid": sid, "MessageStatus": "delivered"}
    sig = RequestValidator("test-twilio-token").compute_signature(URL + "/status", params)
    assert client.post("/webhooks/sms/status", data=params, headers={"X-Twilio-Signature": sig}).status_code == 204
    assert client.db.one("SELECT status FROM messages WHERE provider_id=?", sid)["status"] == "delivered"
