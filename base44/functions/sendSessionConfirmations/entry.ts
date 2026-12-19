// Base44 backend function: "Confirm your session" texts.
// Run it from a scheduled automation (or any cron) every 15 minutes:
//   POST https://<app-domain>/functions/sendSessionConfirmations   header X-Cron-Token: <CRON_TOKEN>
// Secrets: TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER (+61...), CRON_TOKEN,
//          BUSINESS_NAME, BUSINESS_TZ (e.g. Australia/Sydney), STATUS_CALLBACK_URL (optional)
import { createClientFromRequest } from "npm:@base44/sdk";
import { secrets } from "base44:runtime";

export function localWhen(iso: string, tz: string): string {
  return new Intl.DateTimeFormat("en-AU", {
    timeZone: tz, weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit",
  }).format(new Date(iso)).replace(",", "");
}

export function localHour(now: Date, tz: string): number {
  return Number(new Intl.DateTimeFormat("en-AU", { timeZone: tz, hour: "numeric", hourCycle: "h23" }).format(now));
}

export function confirmationText(biz: string, client: any, session: any, tz: string): string {
  const first = (client.name || "there").split(" ")[0];
  return `Hi ${first}, it's ${biz}. Confirming your ${session.service} with ${session.practitioner} on ` +
    `${localWhen(session.starts_at, tz)}. Reply Y to confirm, N to cancel or R to reschedule. Reply STOP to opt out.`;
}

export async function sendSms(to: string, body: string): Promise<string> {
  const sid = secrets.get("TWILIO_ACCOUNT_SID")!;
  const form = new URLSearchParams({ To: to, From: secrets.get("TWILIO_FROM_NUMBER")!, Body: body });
  const cb = secrets.get("STATUS_CALLBACK_URL");
  if (cb) form.set("StatusCallback", cb);
  const res = await fetch(`https://api.twilio.com/2010-04-01/Accounts/${sid}/Messages.json`, {
    method: "POST",
    headers: { Authorization: "Basic " + btoa(`${sid}:${secrets.get("TWILIO_AUTH_TOKEN")}`) },
    body: form,
  });
  if (!res.ok) throw new Error(`Twilio ${res.status}: ${await res.text()}`);
  return (await res.json()).sid;
}

export default async function (req: Request): Promise<Response> {
  if (req.headers.get("X-Cron-Token") !== secrets.get("CRON_TOKEN")) {
    return new Response("forbidden", { status: 403 });
  }
  const tz = secrets.get("BUSINESS_TZ") ?? "Australia/Sydney";
  const biz = secrets.get("BUSINESS_NAME") ?? "our studio";
  const now = new Date();
  const hour = localHour(now, tz);
  if (hour < 8 || hour >= 20) return Response.json({ sent: 0, skipped: "outside 8am-8pm send window" });

  const db = createClientFromRequest(req).asServiceRole.entities;
  const horizon = new Date(now.getTime() + 48 * 3600 * 1000).toISOString();
  const due = (await db.Session.filter({ status: "booked" }, "starts_at", 200))
    .filter((s: any) => !s.confirm_sent_at && s.starts_at > now.toISOString() && s.starts_at <= horizon);

  let sent = 0, failed = 0, skipped = 0;
  for (const session of due) {
    const client = await db.Client.get(session.client_id);
    if (!client || client.sms_opt_out) { skipped++; continue; }    // Spam Act: no texts after STOP
    // Mark first, so an overlapping run skips it; undo if Twilio rejects the send.
    await db.Session.update(session.id, { confirm_sent_at: now.toISOString() });
    try {
      const body = confirmationText(biz, client, session, tz);
      const providerId = await sendSms(client.phone_e164, body);
      await db.Message.create({ client_id: client.id, channel: "sms", direction: "out",
        address: client.phone_e164, body, provider_id: providerId, status: "queued" });
      sent++;
    } catch (err) {
      await db.Session.update(session.id, { confirm_sent_at: null });
      console.error("confirmation failed", session.id, String(err));
      failed++;
    }
  }
  return Response.json({ sent, failed, skipped });
}
