"""Australia Post APIs.

PAC (Postage Assessment Calculator): public API key in the AUTH-KEY header.
  GET /postage/parcel/domestic/service.json   -> services available for a parcel
  GET /postage/parcel/domestic/calculate.json -> price for one service_code
Shipping & Tracking (needs a contract account): basic auth + Account-Number header.
  GET /shipping/v1/track?tracking_ids=a,b,c   -> max 10 ids per call, 10 calls/min
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

import httpx

from ..config import Settings

BASE = "https://digitalapi.auspost.com.au"
TRACK_BATCH = 10            # Australia Post limit: tracking ids per request
TRACK_CALLS_PER_MIN = 10    # Australia Post limit: requests per minute


@dataclass
class Parcel:
    from_postcode: str
    to_postcode: str
    length_cm: float
    width_cm: float
    height_cm: float
    weight_kg: float

    def validate(self) -> None:
        for pc in (self.from_postcode, self.to_postcode):
            if not (pc.isdigit() and len(pc) == 4):
                raise ValueError(f"invalid Australian postcode: {pc!r}")
        if not 0 < self.weight_kg <= 22:
            raise ValueError("domestic parcels must weigh 0-22 kg")
        if max(self.length_cm, self.width_cm, self.height_cm) > 105:
            raise ValueError("no side may exceed 105 cm")

    def params(self) -> dict[str, str]:
        return {"from_postcode": self.from_postcode, "to_postcode": self.to_postcode,
                "length": str(self.length_cm), "width": str(self.width_cm),
                "height": str(self.height_cm), "weight": str(self.weight_kg)}


@dataclass
class Quote:
    code: str
    name: str
    price_cents: int


@dataclass
class TrackResult:
    tracking_id: str
    status: str
    events: list[dict] = field(default_factory=list)  # newest first: {date, location, description}


class AusPost(Protocol):
    def quote(self, parcel: Parcel) -> list[Quote]: ...
    def track(self, tracking_ids: list[str]) -> list[TrackResult]: ...


def batched(ids: list[str], size: int = TRACK_BATCH) -> list[list[str]]:
    return [ids[i:i + size] for i in range(0, len(ids), size)]


class RateLimiter:
    """Sliding one-minute window so a batch refresh never exceeds the tracking API limit."""

    def __init__(self, per_minute: int, clock=time.monotonic, sleep=time.sleep):
        self.per_minute, self.clock, self.sleep = per_minute, clock, sleep
        self.calls: list[float] = []

    def wait(self) -> None:
        now = self.clock()
        self.calls = [t for t in self.calls if now - t < 60]
        if len(self.calls) >= self.per_minute:
            self.sleep(60 - (now - self.calls[0]))
            now = self.clock()
            self.calls = [t for t in self.calls if now - t < 60]
        self.calls.append(now)


def _cents(price: str | float) -> int:
    return int(round(float(price) * 100))


class LiveAusPost:
    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.s = settings
        self.http = client or httpx.Client(timeout=15)
        self.limiter = RateLimiter(TRACK_CALLS_PER_MIN)

    def quote(self, parcel: Parcel) -> list[Quote]:
        parcel.validate()
        r = self.http.get(f"{BASE}/postage/parcel/domestic/service.json",
                          params=parcel.params(), headers={"AUTH-KEY": self.s.auspost_pac_key})
        r.raise_for_status()
        services = r.json()["services"]["service"]
        if isinstance(services, dict):  # PAC returns an object, not a list, when there is one service
            services = [services]
        return [Quote(s["code"], s["name"], _cents(s["price"])) for s in services if "price" in s]

    def track(self, tracking_ids: list[str]) -> list[TrackResult]:
        results: list[TrackResult] = []
        for chunk in batched(tracking_ids):
            self.limiter.wait()
            r = self.http.get(
                f"{BASE}/shipping/v1/track",
                params={"tracking_ids": ",".join(chunk)},
                headers={"Account-Number": self.s.auspost_account_number},
                auth=(self.s.auspost_api_key, self.s.auspost_api_password),
            )
            r.raise_for_status()
            for tr in r.json().get("tracking_results", []):
                items = tr.get("trackable_items") or [{}]
                events = [{"date": e.get("date"), "location": e.get("location", ""),
                           "description": e.get("description", "")} for e in items[0].get("events", [])]
                results.append(TrackResult(tr["tracking_id"], tr.get("status", "Unknown"), events))
        return results


# Fake: deterministic prices and a tracking timeline that advances with real time,
# so the dashboard shows a parcel moving from "Created" to "Delivered".
_FAKE_SERVICES = [("AUS_PARCEL_REGULAR", "Parcel Post", 9.70, 1.80),
                  ("AUS_PARCEL_EXPRESS", "Express Post", 13.15, 2.60)]
_FAKE_STEPS = [("Created", "Shipping information received by Australia Post", "SYDNEY NSW"),
               ("In transit", "Item processed at facility", "CHULLORA NSW"),
               ("In transit", "In transit to next facility", "SYDNEY NSW"),
               ("Awaiting collection", "Onboard for delivery", "{dest}"),
               ("Delivered", "Delivered", "{dest}")]


class FakeAusPost:
    def __init__(self, step_minutes: float = 2.0, clock=lambda: datetime.now(UTC)):
        self.step = timedelta(minutes=step_minutes)
        self.clock = clock
        self.created: dict[str, tuple[datetime, str]] = {}
        self.calls = 0

    def quote(self, parcel: Parcel) -> list[Quote]:
        parcel.validate()
        zone = abs(int(parcel.to_postcode) - int(parcel.from_postcode)) // 1000  # 0..7, crude distance
        cubic = parcel.length_cm * parcel.width_cm * parcel.height_cm / 4000  # 250 kg/m3 cubic weight
        billable = max(parcel.weight_kg, cubic)
        return [Quote(code, name, _cents(base + per_kg * billable + zone * 0.85))
                for code, name, base, per_kg in _FAKE_SERVICES]

    def register(self, tracking_id: str, dest_postcode: str) -> None:
        self.created[tracking_id] = (self.clock(), dest_postcode)

    def track(self, tracking_ids: list[str]) -> list[TrackResult]:
        out = []
        for chunk in batched(tracking_ids):
            self.calls += 1
            for tid in chunk:
                start, dest = self.created.get(tid, (self.clock(), "2000"))
                done = min(int((self.clock() - start) / self.step), len(_FAKE_STEPS) - 1)
                events = [{"date": (start + self.step * i).strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                           "location": loc.format(dest=f"POSTCODE {dest}"), "description": desc}
                          for i, (_, desc, loc) in enumerate(_FAKE_STEPS[:done + 1])]
                out.append(TrackResult(tid, _FAKE_STEPS[done][0], list(reversed(events))))
        return out


def fake_tracking_id(seed: str) -> str:
    return "33LJ" + hashlib.sha1(seed.encode()).hexdigest()[:10].upper() + "01000"
