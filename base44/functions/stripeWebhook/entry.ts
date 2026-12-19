// Base44 backend function: Stripe webhook -> https://<app-domain>/functions/stripeWebhook
// Stripe Dashboard -> Developers -> Webhooks -> add endpoint, events:
//   checkout.session.completed, checkout.session.async_payment_succeeded,
//   checkout.session.async_payment_failed, checkout.session.expired, charge.refunded
// Secrets: STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET
import { createClientFromRequest } from "npm:@base44/sdk";
import { secrets } from "base44:runtime";
import Stripe from "npm:stripe@17";

// Deno has no Node crypto by default, so use the async WebCrypto verifier.
const cryptoProvider = Stripe.createSubtleCryptoProvider();

export default async function (req: Request): Promise<Response> {
  const stripe = new Stripe(secrets.get("STRIPE_SECRET_KEY")!);
  const raw = await req.text(); // verify the raw body, never a re-serialised JSON object
  let event: Stripe.Event;
  try {
    event = await stripe.webhooks.constructEventAsync(raw, req.headers.get("Stripe-Signature") ?? "",
      secrets.get("STRIPE_WEBHOOK_SECRET")!, undefined, cryptoProvider);
  } catch {
    return new Response("invalid signature", { status: 400 });
  }

  const db = createClientFromRequest(req).asServiceRole.entities;
  // Stripe delivers at-least-once: record the event id first and skip repeats.
  if ((await db.WebhookEvent.filter({ provider: "stripe", event_id: event.id })).length) {
    return Response.json({ outcome: "duplicate" });
  }
  await db.WebhookEvent.create({ provider: "stripe", event_id: event.id, event_type: event.type });

  let outcome = "ignored";
  if (event.type === "checkout.session.completed" || event.type === "checkout.session.async_payment_succeeded") {
    const cs = event.data.object as Stripe.Checkout.Session;
    const [payment] = await db.Payment.filter({ checkout_id: cs.id });
    if (cs.payment_status !== "paid") outcome = "awaiting async payment";
    else if (!payment) outcome = "unknown checkout";
    else if (cs.amount_total !== payment.amount_cents || cs.currency !== "aud") outcome = "amount mismatch";
    else {
      await db.Payment.update(payment.id, { status: "paid", payment_intent_id: String(cs.payment_intent) });
      await db.Session.update(payment.session_id, { paid: true });
      outcome = "paid";
    }
  } else if (event.type === "checkout.session.expired" || event.type === "checkout.session.async_payment_failed") {
    const cs = event.data.object as Stripe.Checkout.Session;
    const [payment] = await db.Payment.filter({ checkout_id: cs.id });
    if (payment) await db.Payment.update(payment.id, { status: event.type.endsWith("expired") ? "expired" : "failed" });
    outcome = event.type.split(".").pop()!;
  } else if (event.type === "charge.refunded") {
    const charge = event.data.object as Stripe.Charge;
    const [payment] = await db.Payment.filter({ payment_intent_id: String(charge.payment_intent) });
    if (payment) {
      await db.Payment.update(payment.id, { status: "refunded" });
      await db.Session.update(payment.session_id, { paid: false });
    }
    outcome = "refunded";
  }
  return Response.json({ outcome });
}
