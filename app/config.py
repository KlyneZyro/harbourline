"""Settings come from environment variables only, so secrets never live in the repo."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _default_db() -> str:
    # Serverless hosts (Vercel) only allow writes under /tmp; the demo re-seeds on each cold start.
    return "/tmp/harbourline.db" if os.environ.get("VERCEL") else "harbourline.db"


def _default_base_url() -> str:
    host = os.environ.get("VERCEL_PROJECT_PRODUCTION_URL") or os.environ.get("VERCEL_URL")
    return f"https://{host}" if host else "http://localhost:8000"


@dataclass(frozen=True)
class Settings:
    # "fake" runs every provider in-process (no accounts, no cost).
    # "live" calls Twilio, Gmail, Australia Post and Stripe for real.
    provider_mode: str = field(default_factory=lambda: _env("PROVIDER_MODE", "fake"))
    db_path: str = field(default_factory=lambda: _env("DB_PATH", _default_db()))
    public_base_url: str = field(default_factory=lambda: _env("PUBLIC_BASE_URL", _default_base_url()))
    business_name: str = field(default_factory=lambda: _env("BUSINESS_NAME", "Saltbush Physio & Pilates"))
    business_tz: str = field(default_factory=lambda: _env("BUSINESS_TZ", "Australia/Sydney"))
    staff_email: str = field(default_factory=lambda: _env("STAFF_EMAIL", "frontdesk@saltbush.example"))
    # If set, /api/tasks/* require this in X-Cron-Token (set it whenever the app is public).
    cron_token: str = field(default_factory=lambda: _env("CRON_TOKEN"))
    # Quiet hours for automated (non-reply) texts, local business time.
    send_window_start: int = field(default_factory=lambda: int(_env("SEND_WINDOW_START", "8")))
    send_window_end: int = field(default_factory=lambda: int(_env("SEND_WINDOW_END", "20")))

    # Twilio (Australian mobile number, E.164 e.g. +61412345678)
    twilio_account_sid: str = field(default_factory=lambda: _env("TWILIO_ACCOUNT_SID"))
    twilio_auth_token: str = field(default_factory=lambda: _env("TWILIO_AUTH_TOKEN", "fake-twilio-token"))
    twilio_from_number: str = field(default_factory=lambda: _env("TWILIO_FROM_NUMBER", "+61480000000"))

    # Gmail API (OAuth refresh token for the sending mailbox)
    gmail_client_id: str = field(default_factory=lambda: _env("GMAIL_CLIENT_ID"))
    gmail_client_secret: str = field(default_factory=lambda: _env("GMAIL_CLIENT_SECRET"))
    gmail_refresh_token: str = field(default_factory=lambda: _env("GMAIL_REFRESH_TOKEN"))
    gmail_sender: str = field(default_factory=lambda: _env("GMAIL_SENDER", "hello@saltbush.example"))
    gmail_push_token: str = field(default_factory=lambda: _env("GMAIL_PUSH_TOKEN", "fake-push-token"))

    # Australia Post: PAC (postage calculator) key + Shipping & Tracking account
    auspost_pac_key: str = field(default_factory=lambda: _env("AUSPOST_PAC_KEY"))
    auspost_account_number: str = field(default_factory=lambda: _env("AUSPOST_ACCOUNT_NUMBER"))
    auspost_api_key: str = field(default_factory=lambda: _env("AUSPOST_API_KEY"))
    auspost_api_password: str = field(default_factory=lambda: _env("AUSPOST_API_PASSWORD"))
    origin_postcode: str = field(default_factory=lambda: _env("ORIGIN_POSTCODE", "2000"))

    # Stripe
    stripe_secret_key: str = field(default_factory=lambda: _env("STRIPE_SECRET_KEY", "sk_test_fake"))
    stripe_webhook_secret: str = field(default_factory=lambda: _env("STRIPE_WEBHOOK_SECRET", "whsec_fake_secret"))

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.business_tz)

    @property
    def is_fake(self) -> bool:
        return self.provider_mode != "live"

    def check_live(self) -> list[str]:
        """Names of required live settings that are missing."""
        required = {
            "TWILIO_ACCOUNT_SID": self.twilio_account_sid,
            "GMAIL_REFRESH_TOKEN": self.gmail_refresh_token,
            "AUSPOST_PAC_KEY": self.auspost_pac_key,
            "STRIPE_SECRET_KEY": self.stripe_secret_key if self.stripe_secret_key != "sk_test_fake" else "",
        }
        return [k for k, v in required.items() if not v]


def get_settings() -> Settings:
    return Settings()
