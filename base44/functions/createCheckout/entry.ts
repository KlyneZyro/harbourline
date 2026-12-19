// Base44 backend function, called from the app's UI by a logged-in staff user:
//   const { data } = await base44.functions.invoke("createCheckout", { sessionId, textLink: true });
// Secrets: STRIPE_SECRET_KEY, APP_URL, plus the Twilio secrets if textLink is used.
import { createClientFromRequest } from "npm:@base44/sdk";
import { secrets } from "base44:runtime";
import Stripe from "npm:stripe@17";

export default async function (req: Request): Promise<Response> {
  const base44 = createClientFromRequest(req);
  const user = await base44.auth.me().catch(() => null);
  if (!user) return new Response("Unauthorized", { status: 401 });

  const { sessionId, textLink = false } = await req.json();
  const db = base44.asServiceRole.entities;
  const session = await db.Session.get(sessionId);
  if (!session) return new Response("session not found", { status: 404 });
  if (session.paid) return new Response("already paid", { status: 409 });
  const client = await db.Client.get(session.client_id);

  const stripe = new Stripe(secrets.get("STRIPE_SECRET_KEY")!);
  const appUrl = secrets.get("APP_URL")!;
  const cs = await stripe.checkout.sessions.create({
    mode: "payment",
    currency: "aud",
    line_items: [{ quantity: 1, price_data: { currency: "aud", unit_amount: session.price_cents,
      product_data: { name: `${session.service} with ${session.practitioner}` } } }],
    customer_email: client?.email,
    metadata: { booking_session_id: String(session.id) },
    success_url: `${appUrl}/sessions/${session.id}?paid=1`,
    cancel_url: `${appUrl}/sessions/${session.id}`,
  }, { idempotencyKey: `checkout-${session.id}-${session.price_cents}` });

  await db.Payment.create({ session_id: session.id, checkout_id: cs.id, checkout_url: cs.url,
    amount_cents: session.price_cents, currency: "aud", status: "open" });

  if (textLink && client && !client.sms_opt_out) {
    const sid = secrets.get("TWILIO_ACCOUNT_SID")!;
    const body = `Hi ${client.name.split(" ")[0]}, here's your secure payment link ` +
      `(A$${(session.price_cents / 100).toFixed(2)}): ${cs.url}`;
    await fetch(`https://api.twilio.com/2010-04-01/Accounts/${sid}/Messages.json`, {
      method: "POST",
      headers: { Authorization: "Basic " + btoa(`${sid}:${secrets.get("TWILIO_AUTH_TOKEN")}`) },
      body: new URLSearchParams({ To: client.phone_e164, From: secrets.get("TWILIO_FROM_NUMBER")!, Body: body }),
    });
  }
  // The session is marked paid only by stripeWebhook, never by this response or the redirect.
  return Response.json({ url: cs.url });
}
