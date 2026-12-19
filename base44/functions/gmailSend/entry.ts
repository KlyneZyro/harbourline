// Base44 backend function: send an email from the business Gmail / Google Workspace mailbox.
//   await base44.functions.invoke("gmailSend", { to, subject, text });
// Uses an OAuth refresh token (scope https://www.googleapis.com/auth/gmail.send, plus
// gmail.readonly for gmailPush). Secrets: GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, GMAIL_REFRESH_TOKEN, GMAIL_SENDER
import { createClientFromRequest } from "npm:@base44/sdk";
import { secrets } from "base44:runtime";

export async function accessToken(): Promise<string> {
  const res = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST",
    body: new URLSearchParams({
      client_id: secrets.get("GMAIL_CLIENT_ID")!, client_secret: secrets.get("GMAIL_CLIENT_SECRET")!,
      refresh_token: secrets.get("GMAIL_REFRESH_TOKEN")!, grant_type: "refresh_token",
    }),
  });
  if (!res.ok) throw new Error(`Google token ${res.status}`);
  return (await res.json()).access_token;
}

const b64url = (s: string) =>
  btoa(String.fromCharCode(...new TextEncoder().encode(s))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

// RFC 2822 message; non-ASCII subjects are RFC 2047 encoded.
export function buildRaw(from: string, to: string, subject: string, text: string): string {
  if (/[\r\n]/.test(to + subject)) throw new Error("header injection");
  const subj = /^[\x20-\x7e]*$/.test(subject) ? subject : `=?UTF-8?B?${btoa(String.fromCharCode(...new TextEncoder().encode(subject)))}?=`;
  return b64url([`From: ${from}`, `To: ${to}`, `Subject: ${subj}`, "MIME-Version: 1.0",
    'Content-Type: text/plain; charset="UTF-8"', "", text].join("\r\n"));
}

export default async function (req: Request): Promise<Response> {
  const base44 = createClientFromRequest(req);
  const user = await base44.auth.me().catch(() => null);
  if (!user) return new Response("Unauthorized", { status: 401 });

  const { to, subject, text, clientId = null } = await req.json();
  const raw = buildRaw(secrets.get("GMAIL_SENDER")!, to, subject, text);
  const res = await fetch("https://gmail.googleapis.com/gmail/v1/users/me/messages/send", {
    method: "POST",
    headers: { Authorization: `Bearer ${await accessToken()}`, "Content-Type": "application/json" },
    body: JSON.stringify({ raw }),
  });
  if (!res.ok) return Response.json({ error: `Gmail ${res.status}` }, { status: 502 });
  const { id } = await res.json();
  await base44.asServiceRole.entities.Message.create({ client_id: clientId, channel: "email", direction: "out",
    address: to, subject, body: text, provider_id: id, status: "sent" });
  return Response.json({ id });
}
