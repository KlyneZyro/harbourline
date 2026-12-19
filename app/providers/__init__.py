"""Provider adapters. Each has a live implementation and an in-process fake with the same interface."""
from __future__ import annotations

from dataclasses import dataclass

from ..config import Settings
from .auspost import AusPost, FakeAusPost, LiveAusPost
from .gmail import FakeGmail, Gmail, LiveGmail
from .sms import FakeSms, Sms, TwilioSms
from .stripe_pay import FakeStripe, LiveStripe, Payments


@dataclass
class Providers:
    sms: Sms
    gmail: Gmail
    auspost: AusPost
    payments: Payments


def build_providers(settings: Settings) -> Providers:
    if settings.is_fake:
        return Providers(FakeSms(), FakeGmail(), FakeAusPost(), FakeStripe(settings))
    missing = settings.check_live()
    if missing:
        raise RuntimeError(f"PROVIDER_MODE=live but these settings are missing: {', '.join(missing)}")
    return Providers(TwilioSms(settings), LiveGmail(settings), LiveAusPost(settings), LiveStripe(settings))
