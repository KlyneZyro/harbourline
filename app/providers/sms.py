"""Two-way SMS via Twilio on an Australian mobile number.

Outbound: REST API (Messages resource) with a status callback.
Inbound: Twilio POSTs form data to /webhooks/sms; we verify X-Twilio-Signature and
reply with TwiML in the same HTTP response (no second API call needed for replies).
"""
from __future__ import annotations

import itertools
from typing import Protocol
from xml.sax.saxutils import escape

import httpx

from ..config import Settings


class Sms(Protocol):
    def send(self, to_e164: str, body: str) -> str: ...


def twiml_reply(body: str | None) -> str:
    if not body:
        return '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'
    return f'<?xml version="1.0" encoding="UTF-8"?><Response><Message>{escape(body)}</Message></Response>'


class TwilioSms:
    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.s = settings
        self.http = client or httpx.Client(timeout=15)

    def send(self, to_e164: str, body: str) -> str:
        url = f"https://api.twilio.com/2010-04-01/Accounts/{self.s.twilio_account_sid}/Messages.json"
        r = self.http.post(
            url,
            auth=(self.s.twilio_account_sid, self.s.twilio_auth_token),
            data={
                "To": to_e164,
                "From": self.s.twilio_from_number,
                "Body": body,
                "StatusCallback": f"{self.s.public_base_url}/webhooks/sms/status",
            },
        )
        r.raise_for_status()
        return r.json()["sid"]


class FakeSms:
    """Records what would have been sent. ids look like Twilio SIDs so the data model is identical."""

    _seq = itertools.count(1)

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def send(self, to_e164: str, body: str) -> str:
        sid = f"SMfake{next(self._seq):026d}"
        self.sent.append((sid, to_e164, body))
        return sid
