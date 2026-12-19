// Base44 backend function: inbound SMS webhook (Twilio -> https://<app-domain>/functions/smsInbound)
//
// Twilio console: Phone Numbers -> your +61 number -> Messaging -> "A message comes in" -> Webhook,
// HTTP POST, URL above. Set secrets TWILIO_AUTH_TOKEN and PUBLIC_FUNCTION_URL (the exact URL Twilio calls).
//
// Webhooks arrive with no logged-in user, so every entity call uses asServiceRole.
import { createClientFromRequest } from "npm:@base44/sdk";
import { secrets } from "base44:runtime";

// Twilio's default opt-out / opt-in keywords. Twilio enforces these itself; we mirror them so the
// Client.sms_opt_out flag always matches what Twilio will deliver. CANCEL is an opt-out word,
// which is why reminders say "N to cancel".
const OPT_OUT = new Set(["STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "OPTOUT", "REVOKE"]);
const OPT_IN = new Set(["START", "UNSTOP", "YES"]);
const CONFIRM = new Set(["Y", "YES", "YEP", "YEAH", "CONFIRM", "CONFIRMED", "OK", "OKAY", "C"]);
const DECLINE = new Set(["N", "NO", "NOPE"]);
const RESCHEDULE = new Set(["R", "RESCHEDULE", "MOVE", "CHANGE"]);
const RESCHEDULE_PHRASE = /\b(resched\w*|can'?t make it|cannot make it|different (time|day))\b/i;
const AUTOREPLY_COOLDOWN_MS = 6 * 60 * 60 * 1000;

export function classify(body: string, optedOut: boolean): string {
  const word = (body || "").replace(/[\s.!]+/g, " ").trim().toUpperCase();
  if (OPT_OUT.has(word)) return "opt_out";
  if (optedOut && OPT_IN.has(word)) return "opt_in";
  if (word === "HELP" || word === "INFO") return "help";
  if (CONFIRM.has(word)) return "confirm";
  if (DECLINE.has(word)) return "decline";
  if (RESCHEDULE.has(word) || RESCHEDULE_PHRASE.test(body || "")) return "reschedule";
  return "other";
}

// 0412 345 678 / +61 412 345 678 / 61412345678 -> +61412345678
export function toE164AU(raw: string): string | null {
  let d = (raw || "").replace(/\D/g, "");
  if (d.startsWith("0061")) d = d.slice(4);
  else if (d.startsWith("61")) d = d.slice(2);
  else if (d.startsWith("0")) d = d.slice(1);
  return d.length === 9 && d.startsWith("4") ? "+61" + d : null;
}

// X-Twilio-Signature = base64(HMAC-SHA1(authToken, url + each POST param name+value, sorted by name))
export async function twilioSignature(authToken: string, url: string, params: Record<string, string>) {
  const data = url + Object.keys(params).sort().map((k) => k + params[k]).join("");
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(authToken),
    { name: "HMAC", hash: "SHA-1" }, false, ["sign"]);
  const mac = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(data));
  return btoa(String.fromCharCode(...new Uint8Array(mac)));
}

function timingSafeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

const xmlEscape = (s: string) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&apos;");

export function twiml(reply: string | null): Response {
  const inner = reply ? `<Message>${xmlEscape(reply)}</Message>` : "";
  return new Response(`<?xml version="1.0" encoding="UTF-8"?><Response>${inner}</Response>`,
    { headers: { "Content-Type": "text/xml" } });
}

export default async function (req: Request): Promise<Response> {
  if (req.method !== "POST") return new Response("Method not allowed", { status: 405 });

  const params = Object.fromEntries(new URLSearchParams(await req.text())) as Record<string, string>;
  const expected = await twilioSignature(secrets.get("TWILIO_AUTH_TOKEN") ?? "",
    secrets.get("PUBLIC_FUNCTION_URL") ?? "", params);
  if (!timingSafeEqual(expected, req.headers.get("X-Twilio-Signature") ?? "")) {
    return new Response("invalid signature", { status: 403 });
  }

  const base44 = createClientFromRequest(req);
  const db = base44.asServiceRole.entities;
  const from = toE164AU(params.From) ?? params.From;
  const body = params.Body ?? "";

  // Idempotency: Twilio retries on timeout with the same MessageSid.
  const seen = await db.Message.filter({ provider_id: params.MessageSid });
  if (seen.length) return twiml(null);

  const [client] = await db.Client.filter({ phone_e164: from });
  const intent = classify(body, Boolean(client?.sms_opt_out));
  await db.Message.create({
    client_id: client?.id ?? null, channel: "sms", direction: "in", address: from,
    body, intent, provider_id: params.MessageSid, status: "received",
  });

  if (!client) {
    return twiml("Thanks for texting us. We couldn't match this number to a booking. Reply with your name and we'll get back to you.");
  }
  const name = (client.name || "there").split(" ")[0];

  if (intent === "opt_out") { await db.Client.update(client.id, { sms_opt_out: true }); return twiml(null); }
  if (intent === "opt_in") { await db.Client.update(client.id, { sms_opt_out: false }); return twiml(null); }
  if (intent === "help") return twiml("Session reminders and replies. Reply Y/N/R to a reminder. Reply STOP to opt out.");

  const nowIso = new Date().toISOString();
  const upcoming = (await db.Session.filter({ client_id: client.id }, "starts_at", 20))
    .filter((s: any) => s.starts_at > nowIso && ["booked", "confirmed", "reschedule_requested"].includes(s.status));
  const session = upcoming[0];

  let reply: string | null = null;
  if (["confirm", "decline", "reschedule"].includes(intent) && !session) {
    reply = `Hi ${name}, we couldn't find an upcoming session for you. A team member will be in touch.`;
  } else if (intent === "confirm") {
    await db.Session.update(session.id, { status: "confirmed" });
    reply = `Thanks ${name}, you're confirmed. See you then!`;
  } else if (intent === "decline") {
    await db.Session.update(session.id, { status: "cancelled" });
    reply = `No worries ${name}, your session is cancelled. Reply R any time to book a new time.`;
  } else if (intent === "reschedule") {
    await db.Session.update(session.id, { status: "reschedule_requested" });
    reply = `Thanks ${name}, we'll text you some new times shortly.`;
  } else {
    // Free text: one automated acknowledgement per 6 hours, so two auto-responders can't loop.
    const last = client.last_autoreply_at ? Date.parse(client.last_autoreply_at) : 0;
    if (Date.now() - last > AUTOREPLY_COOLDOWN_MS) {
      await db.Client.update(client.id, { last_autoreply_at: nowIso });
      reply = `Thanks ${name}! We've passed your message to the front desk and will reply shortly.`;
    }
  }

  if (reply) {
    await db.Message.create({
      client_id: client.id, channel: "sms", direction: "out", address: from, body: reply,
      provider_id: `${params.MessageSid}-reply`, status: "twiml",
    });
  }
  return twiml(reply);
}
