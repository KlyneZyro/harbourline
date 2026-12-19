"use strict";
// Plain JS dashboard. All server text is inserted with textContent, never innerHTML.
const $ = (s, el = document) => el.querySelector(s);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
let state = null, selected = null, seen = new Set(), tz = "Australia/Sydney";

async function api(path, opts = {}) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, ...opts });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail || r.statusText);
  return body;
}
const fmtTime = iso => new Date(iso).toLocaleTimeString("en-AU", { timeZone: tz, hour: "numeric", minute: "2-digit" });
const fmtDay = iso => new Date(iso).toLocaleDateString("en-AU", { timeZone: tz, weekday: "short", day: "numeric", month: "short" });
const money = c => "A$" + (c / 100).toFixed(2);

async function load() {
  const r = await fetch("/api/state");
  state = await r.json();
  tz = state.tz;
  if (selected == null && state.clients.length) selected = state.clients[0].id;
  render();
}

function render() {
  $("#biz").textContent = state.business;
  $("#tz").textContent = state.tz.replace("_", " ");
  $("#mode").textContent = state.mode === "live" ? "Live providers" : "Demo mode · fake providers";
  $("#demo-note").hidden = state.mode === "live";
  renderSessions(); renderThread(); renderActivity(); renderShipments(); renderEmails(); renderPayments(); renderSelects();
}

function renderSessions() {
  const ol = $("#sessions"); ol.replaceChildren();
  const optout = new Set(state.clients.filter(c => c.sms_opt_out).map(c => c.id));
  for (const s of state.sessions) {
    const li = el("li", "s" + (s.client_id === selected ? " active" : ""));
    const [hm, ap] = fmtTime(s.starts_at).split(/\s/); const t = el("time");
    t.append(el("b", null, hm), `${ap || ""} · ${fmtDay(s.starts_at).replace(",", "")}`);
    const mid = el("div"); mid.append(el("div", "who", s.name), el("div", "what", `${s.service} · ${s.practitioner}`));
    const right = el("div", "right");
    right.append(el("span", "tag " + s.status, s.status.replace("_", " ")));
    if (s.paid) right.append(el("span", "tag paid", "paid"));
    else if (s.status !== "cancelled") {
      const b = el("button", "link", `Text pay link · ${money(s.price_cents)}`);
      b.addEventListener("click", async e => { e.stopPropagation(); await run(b, () => api(`/api/sessions/${s.id}/checkout`, { body: JSON.stringify({ text_link: true }) })); });
      right.append(b);
    }
    if (optout.has(s.client_id)) right.append(el("span", "tag optout", "SMS opted out"));
    li.append(t, mid, right);
    li.addEventListener("click", () => { selected = s.client_id; render(); });
    ol.append(li);
  }
}

function renderThread() {
  const c = state.clients.find(c => c.id === selected);
  $("#thread-name").textContent = c ? c.name : "Select a client";
  $("#thread-num").textContent = c ? c.phone_display : "";
  const box = $("#thread"), atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  box.replaceChildren();
  const msgs = state.messages.filter(m => m.client_id === selected && m.channel === "sms");
  if (!msgs.length) box.append(el("p", "empty", "No texts yet. Send the confirmations, or text the studio as this client."));
  for (const m of msgs) {
    const b = el("div", "bubble " + m.direction, m.body);
    const meta = m.direction === "in" ? `received · intent: ${m.intent}` : `${m.status} · ${fmtTime(m.created_at)}`;
    b.append(el("span", "meta", meta));
    box.append(b);
  }
  if (atBottom || msgs.length) box.scrollTop = box.scrollHeight;
}

function renderActivity() {
  const ul = $("#activity"); ul.replaceChildren();
  for (const a of state.activity) {
    const li = el("li", a.ok ? "" : "bad");
    const d = el("div"); d.append(el("span", "kind", a.kind), a.detail, el("time", null, fmtDay(a.created_at) + " " + new Date(a.created_at).toLocaleTimeString("en-AU", { timeZone: tz })));
    li.append(el("span", "prov " + a.provider, a.provider), d);
    if (seen.has(a.id)) li.style.animation = "none"; seen.add(a.id);
    ul.append(li);
  }
}

function renderShipments() {
  const box = $("#shipments"); box.replaceChildren();
  if (!state.shipments.length) box.append(el("p", "hint", "No parcels yet. Get a quote, then book a service to create one."));
  for (const s of state.shipments) {
    const card = el("article", "ship"), h = el("header");
    const left = el("div"); left.append(el("div", "who", `${s.item} → ${s.name}`), el("div", "tid", `${s.tracking_id} · ${s.service_code} · ${money(s.postage_cents)}`));
    h.append(left, el("span", "tag " + (s.status === "Delivered" ? "confirmed" : "booked"), s.status));
    const ol = el("ol", "track");
    const events = JSON.parse(s.events_json || "[]");
    if (!events.length) ol.append(el("li", null, "Waiting for first scan. Press Refresh tracking."));
    for (const e of events) { const li = el("li", null, e.description); li.append(el("small", null, `${e.location} · ${new Date(e.date).toLocaleString("en-AU", { timeZone: tz })}`)); ol.append(li); }
    card.append(h, ol); box.append(card);
  }
}

function renderEmails() {
  const box = $("#emails"); box.replaceChildren();
  const mails = state.messages.filter(m => m.channel === "email").slice().reverse();
  if (!mails.length) box.append(el("p", "hint", "Receipts, staff alerts and inbound mail appear here."));
  for (const m of mails) {
    const row = el("div", "mail");
    const who = el("div"); who.append(el("div", "subj", m.subject || "(no subject)"), el("div", "tid mono", m.address));
    row.append(el("span", "dir " + m.direction, m.direction === "in" ? "← in" : "→ out"), who, el("div", "body", m.body));
    box.append(row);
  }
}

function renderPayments() {
  const tb = $("#payments"); tb.replaceChildren();
  for (const p of state.payments) {
    const s = state.sessions.find(x => x.id === p.session_id);
    const tr = el("tr");
    tr.append(el("td", null, p.checkout_id), el("td", null, s ? `${s.name} · ${s.service}` : p.session_id), el("td", null, money(p.amount_cents)));
    const st = el("td"); const a = el("a", null, p.status); if (p.status === "open") { a.href = p.checkout_url; a.textContent = "open → pay"; } st.append(a); tr.append(st);
    tb.append(tr);
  }
}

function renderSelects() {
  for (const [id, key] of [["#q-client", "id"], ["#m-from", "email"]]) {
    const sel = $(id); if (sel.options.length === state.clients.length + (id === "#m-from" ? 1 : 0)) continue;
    sel.replaceChildren();
    for (const c of state.clients) { const o = el("option", null, c.name); o.value = c[key]; sel.append(o); }
    if (id === "#m-from") { const o = el("option", null, "Unknown sender"); o.value = "someone@unknown.example"; sel.append(o); }
  }
}

async function run(btn, fn) {
  btn.disabled = true;
  try { const r = await fn(); await load(); return r; }
  catch (e) { alertInline(e.message); }
  finally { btn.disabled = false; }
}
function alertInline(msg) {
  const li = el("li", "bad"); const d = el("div"); d.append(el("span", "kind", "error"), msg);
  li.append(el("span", "prov system", "ui"), d); $("#activity").prepend(li);
}

async function textAs(body) {
  const c = state.clients.find(c => c.id === selected); if (!c || !body.trim()) return;
  const r = await api("/demo/sms", { body: JSON.stringify({ from_phone: c.phone_display, body }) });
  $("#twiml").textContent = r.twiml.replace("<Response>", "\n<Response>\n  ").replace("</Response>", "\n</Response>");
  await load();
}

$("#compose").addEventListener("submit", async e => { e.preventDefault(); const i = $("#compose-text"); const v = i.value; i.value = ""; try { await textAs(v); } catch (err) { alertInline(err.message); } });
$("#chips").addEventListener("click", e => { const b = e.target.closest("button[data-say]"); if (b) textAs(b.dataset.say).catch(err => alertInline(err.message)); });
$("#btn-confirm").addEventListener("click", e => run(e.currentTarget, () => api("/api/tasks/send-confirmations?ignore_window=true")));
$("#btn-track").addEventListener("click", e => run(e.currentTarget, () => api("/api/tasks/refresh-tracking")));
$("#btn-reset").addEventListener("click", e => { seen.clear(); run(e.currentTarget, () => api("/demo/reset")); });
$("#btn-forged").addEventListener("click", e => run(e.currentTarget, () => api("/demo/sms/forged")));
$("#btn-replay").addEventListener("click", e => run(e.currentTarget, () => api("/demo/stripe/replay")));

$("#quote").addEventListener("submit", async e => {
  e.preventDefault();
  const [l, w, h] = $("#q-dims").value.split(/[x×*]/i).map(Number);
  const payload = { to_postcode: $("#q-pc").value, weight_kg: +$("#q-kg").value, length_cm: l || 30, width_cm: w || 20, height_cm: h || 8 };
  const box = $("#quotes"); box.replaceChildren();
  try {
    const quotes = await api("/api/shipping/quote", { body: JSON.stringify(payload) });
    for (const q of quotes) {
      const card = el("div", "q"); const info = el("div"); info.append(el("div", "who", q.name), el("div", "tid mono", q.code));
      const b = el("button", "btn small", "Book & track");
      b.addEventListener("click", () => run(b, () => api("/api/shipments", { body: JSON.stringify({ ...payload, client_id: +$("#q-client").value, item: $("#q-item").value, service_code: q.code }) })));
      card.append(info, el("b", null, money(q.price_cents)), b); box.append(card);
    }
  } catch (err) { box.append(el("p", "hint", err.message)); }
});
$("#mail").addEventListener("submit", e => { e.preventDefault(); run(e.submitter, () => api("/demo/email", { body: JSON.stringify({ from_addr: $("#m-from").value, subject: $("#m-subj").value, body: $("#m-body").value }) })); });

document.querySelectorAll(".tabs button").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll(".tabs button").forEach(x => x.setAttribute("aria-selected", x === b));
  document.querySelectorAll(".panel").forEach(p => p.hidden = p.id !== "tab-" + b.dataset.tab);
}));

setInterval(() => { $("#clock").textContent = new Date().toLocaleTimeString("en-AU", { timeZone: tz, hour: "numeric", minute: "2-digit" }); }, 1000);
if (new URLSearchParams(location.search).has("paid")) { history.replaceState(null, "", "/"); document.querySelector('[data-tab="payments"]').click(); }
load(); setInterval(load, 4000);
