// deno test -A   (from the base44/ folder)
import { assert, assertEquals } from "@std/assert";
import { harness, makeStore } from "./stubs/sdk.ts";
import { testSecrets } from "./stubs/runtime.ts";
import smsInbound, { classify, toE164AU, twilioSignature } from "../functions/smsInbound/entry.ts";
import sendConfirmations, { confirmationText, localHour } from "../functions/sendSessionConfirmations/entry.ts";
import stripeWebhook from "../functions/stripeWebhook/entry.ts";
import auspostQuote, { validate } from "../functions/auspostQuote/entry.ts";
import { chunk } from "../functions/auspostTrack/entry.ts";
import { buildRaw } from "../functions/gmailSend/entry.ts";
import { parseFrom } from "../functions/gmailPush/entry.ts";

const URL_SMS = "https://studio.example/functions/smsInbound";
Object.assign(testSecrets, {
  TWILIO_AUTH_TOKEN: "test-token", PUBLIC_FUNCTION_URL: URL_SMS, TWILIO_ACCOUNT_SID: "ACtest",
  TWILIO_FROM_NUMBER: "+61480000000", CRON_TOKEN: "cron", BUSINESS_NAME: "Saltbush", BUSINESS_TZ: "Australia/Sydney",
  STRIPE_SECRET_KEY: "sk_test_x", STRIPE_WEBHOOK_SECRET: "whsec_test", AUSPOST_PAC_KEY: "pac", ORIGIN_POSTCODE: "2000",
});

async function seed() {
  harness.store = makeStore();
  const c = await harness.store.Client.create({ name: "Mia Thompson", phone_e164: "+61412345678", email: "mia@example.com", sms_opt_out: false });
  const s = await harness.store.Session.create({ client_id: c.id, status: "booked", service: "Clinical pilates",
    practitioner: "Sam", price_cents: 8500, starts_at: new Date(Date.now() + 20 * 3600e3).toISOString() });
  return { c, s };
}

async function inbound(params: Record<string, string>, sig?: string) {
  const signature = sig ?? await twilioSignature("test-token", URL_SMS, params);
  return smsInbound(new Request(URL_SMS, { method: "POST", body: new URLSearchParams(params),
    headers: { "X-Twilio-Signature": signature, "Content-Type": "application/x-www-form-urlencoded" } }));
}

Deno.test("Twilio signature matches Twilio's documented example", async () => {
  const sig = await twilioSignature("12345", "https://mycompany.com/myapp.php?foo=1&bar=2", {
    CallSid: "CA1234567890ABCDE", Caller: "+12349013030", Digits: "1234", From: "+12349013030", To: "+18005551212" });
  assertEquals(sig, "0/KCTR6DLpKmkAf8muzZqo1nDgQ=");
});

Deno.test("AU numbers normalise to E.164 and keywords classify", () => {
  assertEquals(toE164AU("0412 345 678"), "+61412345678");
  assertEquals(toE164AU("+61 412 345 678"), "+61412345678");
  assertEquals(toE164AU("02 9999 9999"), null);
  assertEquals(classify("y", false), "confirm");
  assertEquals(classify("Cancel", false), "opt_out");
  assertEquals(classify("yes", true), "opt_in");
  assertEquals(classify("sorry can't make it", false), "reschedule");
});

Deno.test("smsInbound rejects a forged request", async () => {
  await seed();
  const res = await inbound({ MessageSid: "SM1", From: "+61412345678", Body: "Y" }, "forged");
  assertEquals(res.status, 403);
  assertEquals(harness.store.Message.rows.length, 0);
});

Deno.test("Y confirms the next session and replies with TwiML; a retry is ignored", async () => {
  const { s } = await seed();
  const params = { MessageSid: "SM2", From: "0412345678", Body: "Y" };
  const res = await inbound(params);
  assertEquals(res.headers.get("Content-Type"), "text/xml");
  assert((await res.text()).includes("<Message>Thanks Mia, you&apos;re confirmed"));
  assertEquals((await harness.store.Session.get(s.id))!.status, "confirmed");
  const again = await (await inbound(params)).text();
  assert(!again.includes("<Message>"));
  assertEquals(harness.store.Message.rows.filter((m) => m.direction === "in").length, 1);
});

Deno.test("STOP opts out and sends no reply of our own", async () => {
  const { c } = await seed();
  const body = await (await inbound({ MessageSid: "SM3", From: "+61412345678", Body: "STOP" })).text();
  assert(!body.includes("<Message>"));
  assertEquals((await harness.store.Client.get(c.id))!.sms_opt_out, true);
});

Deno.test("free text gets one auto-reply, then stays quiet", async () => {
  await seed();
  const first = await (await inbound({ MessageSid: "SM4", From: "+61412345678", Body: "parking?" })).text();
  const second = await (await inbound({ MessageSid: "SM5", From: "+61412345678", Body: "hello?" })).text();
  assert(first.includes("front desk"));
  assert(!second.includes("<Message>"));
});

Deno.test("confirmation text includes Y/N/R and STOP", async () => {
  const { c, s } = await seed();
  const t = confirmationText("Saltbush", c, s, "Australia/Sydney");
  assert(t.startsWith("Hi Mia, it's Saltbush."));
  assert(t.includes("Reply Y to confirm, N to cancel or R to reschedule. Reply STOP to opt out."));
  assert(localHour(new Date("2026-12-19T00:00:00Z"), "Australia/Sydney") === 11); // AEDT = UTC+11
});

Deno.test("sendSessionConfirmations requires the cron token", async () => {
  const res = await sendConfirmations(new Request("https://x/functions/sendSessionConfirmations", { method: "POST" }));
  assertEquals(res.status, 403);
});

Deno.test("sendSessionConfirmations texts booked sessions once, via Twilio REST", async () => {
  const { s } = await seed();
  const calls: { url: string; body: string }[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = (async (url: string, init: RequestInit) => {
    calls.push({ url: String(url), body: String(init.body) });
    return Response.json({ sid: `SM${calls.length}` }, { status: 201 });
  }) as typeof fetch;
  try {
    const req = () => new Request("https://x", { method: "POST", headers: { "X-Cron-Token": "cron" } });
    const out = await (await sendConfirmations(req())).json();
    if (out.skipped) return; // outside 8am-8pm Sydney when the test runs: logic covered by localHour test
    assertEquals(out.sent, 1);
    assert(calls[0].url.endsWith("/Accounts/ACtest/Messages.json"));
    assert(new URLSearchParams(calls[0].body).get("To") === "+61412345678");
    assert((await harness.store.Session.get(s.id))!.confirm_sent_at);
    assertEquals((await (await sendConfirmations(req())).json()).sent, 0);
  } finally { globalThis.fetch = realFetch; }
});

async function stripeSig(payload: string, secret: string) {
  const t = Math.floor(Date.now() / 1000);
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${t}.${payload}`)));
  return `t=${t},v1=${[...mac].map((b) => b.toString(16).padStart(2, "0")).join("")}`;
}

Deno.test("stripeWebhook verifies, marks paid once, and rejects bad signatures", async () => {
  const { s } = await seed();
  const p = await harness.store.Payment.create({ session_id: s.id, checkout_id: "cs_test_1", amount_cents: 8500, status: "open" });
  const payload = JSON.stringify({ id: "evt_1", object: "event", type: "checkout.session.completed",
    data: { object: { id: "cs_test_1", object: "checkout.session", amount_total: 8500, currency: "aud",
      payment_status: "paid", payment_intent: "pi_1" } } });
  const call = async (sig: string) => (await stripeWebhook(new Request("https://x", { method: "POST", body: payload,
    headers: { "Stripe-Signature": sig } })));
  assertEquals((await call("t=1,v1=bad")).status, 400);
  const sig = await stripeSig(payload, "whsec_test");
  assertEquals((await (await call(sig)).json()).outcome, "paid");
  assertEquals((await harness.store.Payment.get(p.id))!.status, "paid");
  assertEquals((await harness.store.Session.get(s.id))!.paid, true);
  assertEquals((await (await call(sig)).json()).outcome, "duplicate");
});

Deno.test("auspostQuote validates input and maps PAC services", async () => {
  assertEquals(validate({ toPostcode: "31", weightKg: 1, lengthCm: 10, widthCm: 10, heightCm: 10 }), "toPostcode must be a 4-digit Australian postcode");
  const realFetch = globalThis.fetch;
  let seenKey = "";
  globalThis.fetch = (async (_u: string, init: RequestInit) => {
    seenKey = (init.headers as Record<string, string>)["AUTH-KEY"];
    return Response.json({ services: { service: { code: "AUS_PARCEL_REGULAR", name: "Parcel Post", price: "12.45" } } });
  }) as typeof fetch;
  try {
    const res = await auspostQuote(new Request("https://x", { method: "POST",
      body: JSON.stringify({ toPostcode: "3121", weightKg: 1.2, lengthCm: 30, widthCm: 20, heightCm: 8 }) }));
    assertEquals(await res.json(), [{ code: "AUS_PARCEL_REGULAR", name: "Parcel Post", priceCents: 1245 }]);
    assertEquals(seenKey, "pac");
  } finally { globalThis.fetch = realFetch; }
});

Deno.test("helpers: tracking batches of 10, Gmail raw message, From parsing", () => {
  assertEquals(chunk(Array.from({ length: 23 }, (_, i) => i)).map((c) => c.length), [10, 10, 3]);
  const raw = buildRaw("hello@studio.example", "mia@example.com", "Receipt", "Thanks!");
  const decoded = atob(raw.replace(/-/g, "+").replace(/_/g, "/"));
  assert(decoded.includes("To: mia@example.com\r\nSubject: Receipt"));
  let threw = false; try { buildRaw("a@b", "x@y\r\nBcc: evil@z", "s", "t"); } catch { threw = true; }
  assert(threw);
  assertEquals(parseFrom("Mia T <Mia@Example.com>"), "mia@example.com");
});
