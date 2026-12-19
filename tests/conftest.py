from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.providers import Providers
from app.providers.auspost import FakeAusPost
from app.providers.gmail import FakeGmail
from app.providers.sms import FakeSms
from app.providers.stripe_pay import FakeStripe

BASE = "https://studio.example"


@pytest.fixture
def settings(tmp_path) -> Settings:
    return replace(Settings(), provider_mode="fake", db_path=str(tmp_path / "t.db"), public_base_url=BASE,
                   twilio_auth_token="test-twilio-token", stripe_webhook_secret="whsec_test",
                   gmail_push_token="push-secret", cron_token="")


@pytest.fixture
def providers(settings) -> Providers:
    return Providers(FakeSms(), FakeGmail(), FakeAusPost(step_minutes=1), FakeStripe(settings))


@pytest.fixture
def client(settings, providers):
    app = create_app(settings, providers)
    with TestClient(app, base_url=BASE) as c:
        c.db = app.state.db
        c.p = providers
        c.s = settings
        yield c


def sydney(y, m, d, h, mi=0) -> datetime:
    from zoneinfo import ZoneInfo
    return datetime(y, m, d, h, mi, tzinfo=ZoneInfo("Australia/Sydney")).astimezone(UTC)
