"""Gmail API: send mail as the business mailbox, and receive new mail via Pub/Sub push.

Inbound flow (Gmail push notifications):
  users.watch(topicName) -> Gmail publishes {"emailAddress", "historyId"} to Pub/Sub ->
  Pub/Sub pushes to /webhooks/gmail -> we call users.history.list(startHistoryId) ->
  fetch each new message's From/Subject/snippet.
"""
from __future__ import annotations

import base64
import time
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import Protocol

import httpx

from ..config import Settings

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"


@dataclass
class InboundEmail:
    message_id: str
    from_addr: str
    subject: str
    snippet: str


def build_raw(sender_name: str, sender: str, to: str, subject: str, text: str, html: str | None = None) -> str:
    """RFC 2822 message, base64url-encoded, as users.messages.send expects in `raw`."""
    msg = EmailMessage()
    msg["From"] = formataddr((sender_name, sender))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1])
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


def parse_from(header: str) -> str:
    """'Jane Doe <jane@x.com>' -> 'jane@x.com'"""
    if "<" in header and ">" in header:
        return header.split("<", 1)[1].split(">", 1)[0].strip().lower()
    return header.strip().lower()


class Gmail(Protocol):
    def send(self, to: str, subject: str, text: str, html: str | None = None) -> str: ...
    def new_messages_since(self, history_id: str) -> tuple[list[InboundEmail], str]: ...


class LiveGmail:
    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.s = settings
        self.http = client or httpx.Client(timeout=15)
        self._token: str | None = None
        self._token_exp = 0.0

    def _auth(self) -> dict[str, str]:
        if not self._token or time.time() > self._token_exp - 60:
            r = self.http.post("https://oauth2.googleapis.com/token", data={
                "client_id": self.s.gmail_client_id,
                "client_secret": self.s.gmail_client_secret,
                "refresh_token": self.s.gmail_refresh_token,
                "grant_type": "refresh_token",
            })
            r.raise_for_status()
            body = r.json()
            self._token, self._token_exp = body["access_token"], time.time() + body["expires_in"]
        return {"Authorization": f"Bearer {self._token}"}

    def send(self, to: str, subject: str, text: str, html: str | None = None) -> str:
        raw = build_raw(self.s.business_name, self.s.gmail_sender, to, subject, text, html)
        r = self.http.post(f"{GMAIL}/messages/send", headers=self._auth(), json={"raw": raw})
        r.raise_for_status()
        return r.json()["id"]

    def watch(self, topic: str) -> dict:
        """Call once, then at least every 7 days (Gmail watches expire)."""
        r = self.http.post(f"{GMAIL}/watch", headers=self._auth(),
                           json={"topicName": topic, "labelIds": ["INBOX"]})
        r.raise_for_status()
        return r.json()

    def new_messages_since(self, history_id: str) -> tuple[list[InboundEmail], str]:
        out: list[InboundEmail] = []
        params = {"startHistoryId": history_id, "historyTypes": "messageAdded", "labelId": "INBOX"}
        latest = history_id
        while True:
            r = self.http.get(f"{GMAIL}/history", headers=self._auth(), params=params)
            r.raise_for_status()
            body = r.json()
            latest = body.get("historyId", latest)
            for h in body.get("history", []):
                for added in h.get("messagesAdded", []):
                    out.append(self._fetch(added["message"]["id"]))
            if not body.get("nextPageToken"):
                return out, latest
            params["pageToken"] = body["nextPageToken"]

    def _fetch(self, msg_id: str) -> InboundEmail:
        r = self.http.get(f"{GMAIL}/messages/{msg_id}", headers=self._auth(),
                          params={"format": "metadata", "metadataHeaders": ["From", "Subject"]})
        r.raise_for_status()
        m = r.json()
        headers = {h["name"].lower(): h["value"] for h in m["payload"]["headers"]}
        return InboundEmail(m["id"], parse_from(headers.get("from", "")), headers.get("subject", ""),
                            m.get("snippet", ""))


class FakeGmail:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.inbox: list[tuple[int, InboundEmail]] = []  # (history id, message)
        self.history_id = 1000

    def send(self, to: str, subject: str, text: str, html: str | None = None) -> str:
        build_raw("Test", "test@example.com", to, subject, text, html)  # same encoding path as live
        mid = f"fake-gmail-{len(self.sent) + 1:06d}"
        self.sent.append({"id": mid, "to": to, "subject": subject, "text": text})
        return mid

    def deliver(self, from_addr: str, subject: str, snippet: str) -> int:
        """Test/demo helper: put a message in the inbox and return the new historyId."""
        self.history_id += 1
        self.inbox.append((self.history_id, InboundEmail(f"fake-in-{self.history_id}", from_addr.lower(),
                                                         subject, snippet)))
        return self.history_id

    def new_messages_since(self, history_id: str) -> tuple[list[InboundEmail], str]:
        start = int(history_id)
        return [m for h, m in self.inbox if h > start], str(self.history_id)
