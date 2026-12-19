// Base44 backend function: refresh Australia Post tracking for undelivered parcels and text the
// client once on delivery. Schedule every 30-60 min with header X-Cron-Token.
// Australia Post Shipping & Tracking API: max 10 tracking ids per request, 10 requests per minute.
// Secrets: AUSPOST_ACCOUNT_NUMBER, AUSPOST_API_KEY, AUSPOST_API_PASSWORD, CRON_TOKEN, Twilio secrets.
import { createClientFromRequest } from "npm:@base44/sdk";
import { secrets } from "base44:runtime";

export const chunk = <T,>(xs: T[], n = 10): T[][] =>
  Array.from({ length: Math.ceil(xs.length / n) }, (_, i) => xs.slice(i * n, i * n + n));

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export default async function (req: Request): Promise<Response> {
  if (req.headers.get("X-Cron-Token") !== secrets.get("CRON_TOKEN")) return new Response("forbidden", { status: 403 });
  const db = createClientFromRequest(req).asServiceRole.entities;
  const open = (await db.Shipment.list("-created_date", 500))
    .filter((s: any) => s.status !== "Delivered" || !s.delivered_notified);

  const auth = "Basic " + btoa(`${secrets.get("AUSPOST_API_KEY")}:${secrets.get("AUSPOST_API_PASSWORD")}`);
  let checked = 0, notified = 0;
  for (const [i, batch] of chunk(open).entries()) {
    if (i > 0) await sleep(6500); // stay under 10 requests/minute
    const ids = batch.map((s: any) => s.tracking_id).join(",");
    const res = await fetch(`https://digitalapi.auspost.com.au/shipping/v1/track?tracking_ids=${ids}`, {
      headers: { Authorization: auth, "Account-Number": secrets.get("AUSPOST_ACCOUNT_NUMBER")! },
    });
    if (!res.ok) { console.error("track failed", res.status); continue; }
    const byId = new Map((await res.json()).tracking_results.map((r: any) => [r.tracking_id, r]));

    for (const s of batch) {
      const r: any = byId.get(s.tracking_id);
      if (!r) continue;
      checked++;
      const events = r.trackable_items?.[0]?.events ?? [];
      await db.Shipment.update(s.id, { status: r.status, events });
      if (r.status === "Delivered" && !s.delivered_notified) {
        await db.Shipment.update(s.id, { delivered_notified: true });
        const client = await db.Client.get(s.client_id);
        if (client && !client.sms_opt_out) {
          const sid = secrets.get("TWILIO_ACCOUNT_SID")!;
          await fetch(`https://api.twilio.com/2010-04-01/Accounts/${sid}/Messages.json`, {
            method: "POST",
            headers: { Authorization: "Basic " + btoa(`${sid}:${secrets.get("TWILIO_AUTH_TOKEN")}`) },
            body: new URLSearchParams({ To: client.phone_e164, From: secrets.get("TWILIO_FROM_NUMBER")!,
              Body: `Hi ${client.name.split(" ")[0]}, your ${s.item} has been delivered by Australia Post (${s.tracking_id}).` }),
          });
          notified++;
        }
      }
    }
  }
  return Response.json({ checked, notified });
}
