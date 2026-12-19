# Harbourline

**Two-way Australian SMS, Gmail, Australia Post and Stripe, wired into a booking backend, with the same workflows written as Base44 backend functions.**

A portfolio project built around a small Sydney physio & pilates studio (fictional). It covers:

| Integration | What it does here |
|---|---|
| **Two-way SMS** (Twilio, Australian `+61 4xx` mobile) | "Confirm your session" texts, inbound webhook with signature verification, keyword auto-replies (Y / N / R / STOP / START / HELP), free-text acknowledgement with loop protection, delivery-status callbacks |
| **Gmail API** | Receipts, staff alerts and email fallback for opted-out clients (`users.messages.send`), inbound mail via Pub/Sub push + `users.history.list` |
| **Australia Post** | Domestic postage quotes (PAC API), parcel tracking (Shipping & Tracking API) batched to its 10-ids / 10-calls-per-minute limits, "delivered" SMS sent once |
| **Stripe** | Checkout Sessions in AUD texted as a pay link, signed webhooks, exactly-once processing, amount checks, async payments, refunds |
| **Base44** | The same workflows as Base44 backend functions (JavaScript/TypeScript on Deno), entity schemas, and Python examples for the Base44 REST API |
| **UI** | A front-desk dashboard: appointment book, live SMS thread, webhook activity feed, parcel tracking, inbox and payments |

![Dashboard](docs/screenshots/dashboard.png)

> **Demo mode.** By default every provider runs as an in-process fake with the same request shapes
> and the same signature checks, so the whole thing runs with no accounts and no cost. Set
> `PROVIDER_MODE=live` with real credentials to use Twilio, Gmail, Australia Post and Stripe.
> No real phone number, mailbox or Stripe account is attached to this repo.

## Run it

```bash
pip install -r requirements.txt
uvicorn app.asgi:app --reload
# open http://localhost:8000
```

Then click **Send "confirm your session" texts**, pick a client, and reply as them with the chips (Y, N, R, STOP)
or by typing. Every text goes through the real `/webhooks/sms` handler with a valid `X-Twilio-Signature`,
and **Send a forged SMS webhook** shows a bad signature being rejected. **Text pay link** opens a stand-in
checkout page that posts a correctly signed `checkout.session.completed` webhook back to the server.

Tests:

```bash
pip install -r requirements-dev.txt && pytest -q        # 37 Python tests
cd base44 && deno test -A                               # 12 tests for the Base44 functions
```

CI runs both on every push (Python 3.11 to 3.13, plus `deno check`, `deno lint` and `deno test`).

## How each integration works

### Two-way SMS

```
client's phone ──SMS──▶ Twilio (+61 number) ──POST form──▶ /webhooks/sms
                                                     verify X-Twilio-Signature (HMAC-SHA1 over the public URL + sorted params)
                                                     dedupe on MessageSid (Twilio retries on timeout)
                                                     classify: opt_out | opt_in | help | confirm | decline | reschedule | other
                                                     update the session, alert staff by email if needed
            ◀──SMS── Twilio ◀── TwiML <Response><Message>…</Message></Response> (same HTTP response)
```

- **"Confirm your session"**: `POST /api/tasks/send-confirmations` (call it from cron every 15 minutes) texts every
  booked session in the next 48 hours: *"Hi Mia, it's Saltbush Physio & Pilates. Confirming your Initial physio
  assessment with Dr Priya Shah on Sun 20 Dec at 9:00am. Reply Y to confirm, N to cancel or R to reschedule.
  Reply STOP to opt out."* Each session is claimed with a conditional `UPDATE` before sending, so overlapping
  cron runs can't double-text anyone, and a failed send releases the claim for the next run.
- **Quiet hours**: automated texts only go out 8am to 8pm in the business time zone. Replies to a client's own
  message are always immediate.
- **Opt-out (Spam Act 2003)**: STOP sets `sms_opt_out`, and from then on reminders go by email instead. The
  keyword list mirrors Twilio's default opt-out list, which includes **CANCEL**. That's why reminders say
  "N to cancel": a client who texts "CANCEL" is opted out of all texts by Twilio, not just cancelled.
- **Auto-replies**: Y/N/R change the next session and answer straight away. Anything else gets one
  "we've passed this to the front desk" reply per 6 hours (so two auto-responders can never ping-pong),
  and staff get every message by email.
- **Phone numbers** are normalised to E.164 (`0412 345 678` → `+61412345678`) on the way in, so inbound
  texts always match the client record.
- **Signature URL gotcha**: Twilio signs the public URL it called. Behind a proxy or load balancer the app
  sees a different host, so verification uses `PUBLIC_BASE_URL`, and a test checks that.

### Gmail

- **Send**: OAuth refresh token → access token (cached), RFC 2822 message base64url-encoded into
  `users.messages.send`. Used for receipts, staff alerts and the email fallback for opted-out clients.
- **Receive**: `users.watch` publishes to a Pub/Sub topic, Pub/Sub pushes to `/webhooks/gmail?token=…`,
  and the handler calls `users.history.list` from the last stored `historyId`, then fetches each new
  message's From/Subject/snippet and links it to a client by email. Pub/Sub redeliveries are dropped by
  message id. In production you can also verify Pub/Sub's OIDC token instead of the shared token.

### Australia Post

- **Quote**: `GET /postage/parcel/domestic/service.json` with the `AUTH-KEY` header. Validates the postcode,
  22 kg and 105 cm limits before calling, and handles PAC returning a single object instead of a list.
- **Track**: `GET /shipping/v1/track?tracking_ids=…` with basic auth + `Account-Number`, batched to 10 ids
  per call behind a sliding-window rate limiter (10 calls/min). When a parcel turns `Delivered`, the client
  gets one SMS. Labels are created in MyPost Business or the Shipping API, so live mode takes the tracking id
  as input. Tracking needs a contract account; the PAC key is free.

### Stripe

- `POST /api/sessions/{id}/checkout` creates a Checkout Session in AUD with the booking id in metadata and
  an idempotency key, and can text the link to the client.
- `/webhooks/stripe` verifies `Stripe-Signature` on the **raw body** with the official library (5-minute
  tolerance), records `event.id` first in the same transaction as its effects (so redelivered events do
  nothing), checks the amount and currency against what we charged, handles async payments
  (`async_payment_succeeded` / `failed`), expiry and refunds, and sends the receipt only after commit.
- The booking is marked paid **only** by the webhook, never by the success redirect.

## Base44

[`base44/`](base44) has the same workflows as Base44 backend functions. Each one is deployed at
`https://<app-domain>/functions/<name>`, and webhooks use `asServiceRole` because there's no logged-in user.

| Function | Trigger | Does |
|---|---|---|
| [`smsInbound`](base44/functions/smsInbound/entry.ts) | Twilio "a message comes in" webhook | Verifies the signature with WebCrypto, dedupes, classifies, updates `Session`, replies with TwiML |
| [`sendSessionConfirmations`](base44/functions/sendSessionConfirmations/entry.ts) | Scheduled, `X-Cron-Token` | "Confirm your session" texts via the Twilio REST API, 8am-8pm only, never to opted-out clients |
| [`stripeWebhook`](base44/functions/stripeWebhook/entry.ts) | Stripe webhook | `constructEventAsync` with the SubtleCrypto provider (Deno), exactly-once via `WebhookEvent` |
| [`createCheckout`](base44/functions/createCheckout/entry.ts) | UI: `base44.functions.invoke("createCheckout", { sessionId })` | Checkout Session + optional SMS pay link (logged-in staff only) |
| [`auspostQuote`](base44/functions/auspostQuote/entry.ts) | UI | PAC quote with the key kept server-side |
| [`auspostTrack`](base44/functions/auspostTrack/entry.ts) | Scheduled | Batched tracking + one "delivered" SMS |
| [`gmailSend`](base44/functions/gmailSend/entry.ts) / [`gmailPush`](base44/functions/gmailPush/entry.ts) | UI / Pub/Sub push | Send as the business mailbox; receive new mail into `Message` |

Calling them from the app's frontend:

```js
import { base44 } from "@/api/base44Client";

const { data: quotes } = await base44.functions.invoke("auspostQuote", {
  toPostcode: "3121", weightKg: 1.2, lengthCm: 30, widthCm: 20, heightCm: 8,
});
const { data } = await base44.functions.invoke("createCheckout", { sessionId: session.id, textLink: true });
```

Entity schemas are in [`base44/entities`](base44/entities). Secrets are read with `secrets.get()` from
`base44:runtime`. The tests swap the SDK and runtime for in-memory stubs through `base44/deno.json`, check the
Twilio signature against Twilio's own documented example, and run the Stripe verifier for real.

**Python** ([`base44/python`](base44/python)): a small client for the Base44 REST API (`/api/apps/{app_id}/entities/...`,
`Authorization: Bearer <token>`, cursor paging on `v2/list` with `q` filters), plus examples: list sessions that
still need confirming, trigger the confirmation function from an outside scheduler, and import clients from CSV
with phone numbers normalised to `+61`.

## Going live: the Australian number

See [docs/going-live.md](docs/going-live.md) for the full checklist: buying and registering an Australian mobile
number, the Sender ID Register rules, Gmail OAuth and Pub/Sub, the Australia Post keys, and Stripe webhooks.

## Layout

```
app/
  main.py            webhooks, dashboard API, demo helpers (demo routes are off in live mode)
  workflows.py       the business logic, provider-agnostic
  autoreply.py       SMS keyword/intent classification
  providers/         sms.py · gmail.py · auspost.py · stripe_pay.py  (live + fake for each)
  phone.py           AU number normalisation
  schema.sql         SQLite schema (webhook_events is the idempotency ledger)
  static/            dashboard (plain HTML/CSS/JS, no build step)
base44/
  functions/*/entry.ts   Base44 backend functions
  entities/*.json        entity schemas
  python/                Base44 REST examples
  test/                  Deno tests + SDK/runtime stubs
tests/                   pytest suite
```

## API quick reference

| Method | Path | Notes |
|---|---|---|
| POST | `/webhooks/sms` | Twilio inbound (form-encoded, signed) → TwiML |
| POST | `/webhooks/sms/status` | Twilio delivery status callback |
| POST | `/webhooks/stripe` | Stripe events (raw body, signed) |
| POST | `/webhooks/gmail?token=…` | Pub/Sub push from Gmail `watch` |
| POST | `/api/tasks/send-confirmations` | cron; `X-Cron-Token` when `CRON_TOKEN` is set |
| POST | `/api/tasks/refresh-tracking` | cron |
| POST | `/api/sessions/{id}/checkout` | `{"text_link": true}` |
| POST | `/api/shipping/quote` | `{"to_postcode": "3121", "weight_kg": 1.2, "length_cm": 30, ...}` |
| POST | `/api/shipments` | quote fields + `client_id`, `item`, `service_code`, `tracking_id` |
| GET | `/api/state` · `/healthz` | dashboard data · health |

MIT licensed.
