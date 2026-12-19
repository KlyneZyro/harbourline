"""Worked examples against a Base44 app with entities Client, Session, Message, Payment, Shipment.

  python -m base44.python.examples upcoming       # sessions in the next 48h still awaiting a reply
  python -m base44.python.examples trigger        # run the "confirm your session" function now
  python -m base44.python.examples import clients.csv
"""
from __future__ import annotations

import csv
import os
import sys
from datetime import UTC, datetime, timedelta

from .base44_api import Base44


def to_e164_au(raw: str) -> str:
    d = "".join(ch for ch in raw if ch.isdigit())
    d = d[4:] if d.startswith("0061") else d[2:] if d.startswith("61") else d[1:] if d.startswith("0") else d
    if len(d) != 9 or not d.startswith("4"):
        raise ValueError(f"not an Australian mobile: {raw!r}")
    return "+61" + d


def upcoming_unconfirmed(b44: Base44, hours: int = 48) -> list[dict]:
    """Sessions starting soon whose client hasn't replied Y yet: the front desk's call list."""
    now = datetime.now(UTC)
    q = {"status": "booked", "starts_at": {"$gt": now.isoformat(), "$lte": (now + timedelta(hours=hours)).isoformat()}}
    return list(b44.iter_records("Session", q=q, sort="starts_at"))


def trigger_confirmations(b44: Base44) -> dict:
    """Same call a scheduler makes every 15 minutes."""
    return b44.invoke("sendSessionConfirmations", {}, {"X-Cron-Token": os.environ["CRON_TOKEN"]})


def import_clients(b44: Base44, path: str) -> tuple[int, list[str]]:
    """Import name,phone,email rows. Phones are normalised to +61 so inbound SMS can be matched."""
    created, errors = 0, []
    existing = {c["phone_e164"] for c in b44.iter_records("Client")}
    with open(path, newline="") as f:
        for i, row in enumerate(csv.DictReader(f), start=2):
            try:
                phone = to_e164_au(row["phone"])
            except ValueError as e:
                errors.append(f"line {i}: {e}")
                continue
            if phone in existing:
                continue
            b44.create("Client", {"name": row["name"].strip(), "phone_e164": phone,
                                  "email": row.get("email", "").strip().lower(), "sms_opt_out": False})
            existing.add(phone)
            created += 1
    return created, errors


if __name__ == "__main__":
    b44 = Base44()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "upcoming"
    if cmd == "upcoming":
        for s in upcoming_unconfirmed(b44):
            print(s["starts_at"], s["service"], s.get("client_id"))
    elif cmd == "trigger":
        print(trigger_confirmations(b44))
    elif cmd == "import":
        print(import_clients(b44, sys.argv[2]))
