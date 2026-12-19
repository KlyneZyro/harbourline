"""Demo data: a small physio & pilates studio in Sydney with sessions over the next two days."""
from __future__ import annotations

from datetime import datetime, timedelta

from .config import Settings
from .db import Database, iso

CLIENTS = [
    ("Mia Thompson", "0412 345 678", "mia.thompson@example.com", "2026"),
    ("Jack Nguyen", "0423 456 789", "jack.nguyen@example.com", "2041"),
    ("Olivia Brown", "0434 567 890", "olivia.b@example.com", "3121"),
    ("Liam Wilson", "0445 678 901", "liam.wilson@example.com", "4101"),
    ("Charlotte Lee", "0456 789 012", "charlotte.lee@example.com", "2065"),
]
SERVICES = [("Initial physio assessment", "Dr Priya Shah", 11500),
            ("Clinical pilates (1:1)", "Sam Carter", 8500),
            ("Sports massage, 45 min", "Ella Morgan", 9500),
            ("Follow-up physio", "Dr Priya Shah", 9000),
            ("Reformer pilates (duet)", "Sam Carter", 6500)]


def seed(db: Database, settings: Settings, now: datetime) -> None:
    from .phone import to_e164_au
    with db.tx() as conn:
        for table in ("activity", "webhook_events", "shipments", "payments", "messages", "sessions",
                      "clients", "kv"):
            conn.execute(f"DELETE FROM {table}")
        local = now.astimezone(settings.tz)
        tomorrow = local.replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=1)
        for i, (name, phone, email, pc) in enumerate(CLIENTS, start=1):
            conn.execute("INSERT INTO clients(id, name, phone_e164, email, postcode, sms_opt_out) VALUES (?,?,?,?,?,?)",
                         (i, name, to_e164_au(phone), email, pc, 1 if i == 4 else 0))
            service, who, price = SERVICES[i - 1]
            starts = tomorrow + timedelta(hours=(i - 1) * 1.5 + (8 if i == 5 else 0))
            conn.execute("INSERT INTO sessions(client_id, starts_at, service, practitioner, price_cents, paid) "
                         "VALUES (?,?,?,?,?,?)", (i, iso(starts), service, who, price, 1 if i == 3 else 0))
        conn.execute("INSERT INTO activity(provider, kind, detail) VALUES ('system','seed',?)",
                     ("Demo data loaded: 5 clients, 5 sessions in the next 48 hours",))
