# Going live checklist

## 1. Australian mobile number for two-way SMS

- **Why a real number:** an alphanumeric sender ID (e.g. `SALTBUSH`) can't receive replies, so two-way
  SMS needs a dedicated Australian mobile number (`+61 4xx xxx xxx`).
- **Twilio:** buy an Australian mobile number with SMS capability. Australian numbers need an approved
  regulatory bundle (business details and proof of an Australian address) before Twilio activates them,
  so start this first; it can take a few business days. Australian SMS providers such as ClickSend,
  MessageMedia or Cellcast also sell dedicated numbers with inbound webhooks. The adapter in
  `app/providers/sms.py` is the only file that changes.
- **Point the number at the webhook:** Messaging → "A message comes in" → `https://<host>/webhooks/sms`
  (HTTP POST). In Base44: `https://<app-domain>/functions/smsInbound`.
- **Status callbacks** are set per message (`StatusCallback` → `/webhooks/sms/status`).
- **SMS Sender ID Register:** since 1 July 2026, alphanumeric sender IDs sent to Australian phones must be
  registered with the ACMA, or carriers label them "Unverified". This only matters if you also send
  one-way messages from a business name; replies from the mobile number are unaffected.
- **Spam Act 2003:** every automated message identifies the business and says how to opt out
  ("Reply STOP to opt out"). Opt-outs take effect straight away, and opted-out clients are never texted again.
- Set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER`, `PUBLIC_BASE_URL`.

## 2. Gmail

1. Google Cloud project → enable the Gmail API and Pub/Sub.
2. OAuth client (web or desktop) → get a refresh token for the business mailbox with scopes
   `gmail.send` and `gmail.readonly`.
3. Pub/Sub topic → grant `gmail-api-push@system.gserviceaccount.com` the Publisher role → push
   subscription to `https://<host>/webhooks/gmail?token=<GMAIL_PUSH_TOKEN>`.
4. Call `users.watch` with the topic (`LiveGmail.watch()`), and renew it at least every 7 days (a daily cron is fine).
5. Set `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN`, `GMAIL_SENDER`, `GMAIL_PUSH_TOKEN`.

## 3. Australia Post

- **PAC (postage quotes):** free API key from the Australia Post developer centre → `AUSPOST_PAC_KEY`.
- **Shipping & Tracking:** needs an Australia Post contract (eParcel / MyPost Business with API access).
  You get an account number plus an API key and password → `AUSPOST_ACCOUNT_NUMBER`, `AUSPOST_API_KEY`,
  `AUSPOST_API_PASSWORD`. Limits: 10 tracking ids per request, 10 requests per minute.

## 4. Stripe

- Use test mode first: `sk_test_…` key, then Developers → Webhooks → add endpoint `https://<host>/webhooks/stripe`
  with `checkout.session.completed`, `checkout.session.async_payment_succeeded`,
  `checkout.session.async_payment_failed`, `checkout.session.expired` and `charge.refunded`.
- Local testing: `stripe listen --forward-to localhost:8000/webhooks/stripe` prints a `whsec_…` secret.
- Set `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`.

## 5. Run

```bash
PROVIDER_MODE=live CRON_TOKEN=... uvicorn app.asgi:app --host 0.0.0.0 --port 8000 --proxy-headers
# cron:
*/15 * * * *  curl -fsS -X POST -H "X-Cron-Token: $CRON_TOKEN" https://<host>/api/tasks/send-confirmations
*/30 * * * *  curl -fsS -X POST -H "X-Cron-Token: $CRON_TOKEN" https://<host>/api/tasks/refresh-tracking
```

In live mode the `/demo/*` routes return 404, and the app refuses to start if a required credential is missing.
