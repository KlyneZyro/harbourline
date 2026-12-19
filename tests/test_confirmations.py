from __future__ import annotations

from datetime import timedelta

import pytest

from app import workflows
from app.db import iso
from app.seed import seed
from tests.conftest import sydney


@pytest.fixture
def fixed(client):
    """Re-seed relative to a fixed 'now' of Sat 19 Dec 2026, 10:00 Sydney time."""
    now = sydney(2026, 12, 19, 10)
    seed(client.db, client.s, now)
    return now


def test_sends_once_per_session_even_if_cron_overlaps(client, fixed):
    first = workflows.send_session_confirmations(client.db, client.p, client.s, fixed)
    second = workflows.send_session_confirmations(client.db, client.p, client.s, fixed + timedelta(minutes=5))
    assert first == {"sent": 4, "emailed": 1}  # client 4 opted out -> email instead
    assert second == {"sent": 0, "emailed": 0}
    body = client.p.sms.sent[0][2]
    assert body.startswith("Hi Mia, it's Saltbush Physio & Pilates. Confirming your Initial physio assessment")
    assert "Sun 20 Dec at 9:00am" in body
    assert body.endswith("Reply Y to confirm, N to cancel or R to reschedule. Reply STOP to opt out.")


def test_respects_quiet_hours(client, fixed):
    late = sydney(2026, 12, 19, 21, 30)
    assert workflows.send_session_confirmations(client.db, client.p, client.s, late)["skipped"] == "outside send window"
    assert client.p.sms.sent == []


def test_failed_send_releases_claim_for_retry(client, fixed):
    calls = {"n": 0}
    real = client.p.sms.send

    def flaky(to, body):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Twilio 503")
        return real(to, body)

    client.p.sms.send = flaky
    workflows.send_session_confirmations(client.db, client.p, client.s, fixed)
    pending = client.db.one("SELECT COUNT(*) n FROM sessions WHERE confirm_sent_at IS NULL")["n"]
    assert pending == 1
    again = workflows.send_session_confirmations(client.db, client.p, client.s, fixed + timedelta(minutes=15))
    assert again["sent"] == 1


def test_only_sessions_inside_horizon(client, fixed):
    client.db.run("UPDATE sessions SET starts_at=? WHERE id=1", iso(fixed + timedelta(days=5)))
    out = workflows.send_session_confirmations(client.db, client.p, client.s, fixed)
    assert out["sent"] == 3


def test_cron_token_enforced_when_set(client):
    object.__setattr__(client.s, "cron_token", "s3cret")
    assert client.post("/api/tasks/refresh-tracking").status_code == 403
    assert client.post("/api/tasks/refresh-tracking", headers={"X-Cron-Token": "s3cret"}).status_code == 200
