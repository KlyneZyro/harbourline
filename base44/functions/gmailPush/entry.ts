// Base44 backend function: Gmail inbound via Pub/Sub push.
// Setup: create a Pub/Sub topic, grant gmail-api-push@system.gserviceaccount.com publish rights,
// create a push subscription to https://<app-domain>/functions/gmailPush?token=<GMAIL_PUSH_TOKEN>,
// then call users.watch({ topicName, labelIds: ["INBOX"] }) and renew it at least every 7 days.
// Secrets: GMAIL_PUSH_TOKEN + the gmailSend OAuth secrets.
import { createClientFromRequest } from "npm:@base44/sdk";
import { secrets } from "base44:runtime";

async function token(): Promise<string> {
  const res = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST",
    body: new URLSearchParams({
      client_id: secrets.get("GMAIL_CLIENT_ID")!, client_secret: secrets.get("GMAIL_CLIENT_SECRET")!,
      refresh_token: secrets.get("GMAIL_REFRESH_TOKEN")!, grant_type: "refresh_token",
    }),
  });
  return (await res.json()).access_token;
}

export const parseFrom = (h: string) => (h.match(/<([^>]+)>/)?.[1] ?? h).trim().toLowerCase();

export default async function (req: Request): Promise<Response> {
  if (new URL(req.url).searchParams.get("token") !== secrets.get("GMAIL_PUSH_TOKEN")) {
    return new Response("forbidden", { status: 403 });
  }
  const envelope = await req.json();
  const { historyId } = JSON.parse(atob(envelope.message.data));
  const db = createClientFromRequest(req).asServiceRole.entities;

  // Pub/Sub is at-least-once too.
  if ((await db.WebhookEvent.filter({ provider: "gmail", event_id: envelope.message.messageId })).length) {
    return new Response(null, { status: 204 });
  }
  await db.WebhookEvent.create({ provider: "gmail", event_id: envelope.message.messageId, event_type: "push" });

  const [cursor] = await db.Setting.filter({ key: "gmail_history_id" });
  const start = cursor?.value ?? String(Number(historyId) - 1);
  const auth = { Authorization: `Bearer ${await token()}` };
  const G = "https://gmail.googleapis.com/gmail/v1/users/me";
  const hist = await (await fetch(`${G}/history?startHistoryId=${start}&historyTypes=messageAdded&labelId=INBOX`,
    { headers: auth })).json();

  let stored = 0;
  for (const h of hist.history ?? []) {
    for (const { message } of h.messagesAdded ?? []) {
      if ((await db.Message.filter({ provider_id: message.id })).length) continue;
      const m = await (await fetch(`${G}/messages/${message.id}?format=metadata&metadataHeaders=From&metadataHeaders=Subject`,
        { headers: auth })).json();
      const hdr = Object.fromEntries(m.payload.headers.map((x: any) => [x.name.toLowerCase(), x.value]));
      const from = parseFrom(hdr.from ?? "");
      const [client] = await db.Client.filter({ email: from });
      await db.Message.create({ client_id: client?.id ?? null, channel: "email", direction: "in", address: from,
        subject: hdr.subject ?? "", body: m.snippet ?? "", provider_id: m.id, status: "received" });
      stored++;
    }
  }
  const latest = String(hist.historyId ?? historyId);
  if (cursor) await db.Setting.update(cursor.id, { value: latest });
  else await db.Setting.create({ key: "gmail_history_id", value: latest });
  return Response.json({ stored }); // any 2xx acknowledges the Pub/Sub message
}
