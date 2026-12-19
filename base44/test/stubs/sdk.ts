// Test stand-in for `npm:@base44/sdk`: an in-memory entity store with the same method names the
// functions use (filter, get, list, create, update).
type Row = Record<string, any> & { id: string };

export class Entity {
  rows: Row[] = [];
  private seq = 0;
  constructor(public name: string) {}
  async filter(q: Record<string, any>, sort?: string, limit = 50) {
    let out = this.rows.filter((r) => Object.entries(q).every(([k, v]) => r[k] === v));
    if (sort) {
      const key = sort.replace(/^-/, ""), dir = sort.startsWith("-") ? -1 : 1;
      out = [...out].sort((a, b) => (a[key] > b[key] ? dir : a[key] < b[key] ? -dir : 0));
    }
    return out.slice(0, limit).map((r) => ({ ...r }));
  }
  async list(sort?: string, limit = 50) { return this.filter({}, sort, limit); }
  async get(id: string) { const r = this.rows.find((r) => r.id === id); return r ? { ...r } : null; }
  async create(data: Record<string, any>) {
    const row = { id: `${this.name.toLowerCase()}_${++this.seq}`, created_date: new Date().toISOString(), ...data };
    this.rows.push(row); return { ...row };
  }
  async update(id: string, data: Record<string, any>) {
    const r = this.rows.find((r) => r.id === id); if (!r) throw new Error("not found"); Object.assign(r, data); return { ...r };
  }
}

export function makeStore() {
  const names = ["Client", "Session", "Message", "Payment", "Shipment", "WebhookEvent", "Setting"];
  return Object.fromEntries(names.map((n) => [n, new Entity(n)])) as Record<string, Entity>;
}

export const harness: { store: Record<string, Entity>; user: any } = { store: makeStore(), user: null };

export function createClientFromRequest(_req: Request) {
  return {
    auth: { me: async () => { if (!harness.user) throw new Error("401"); return harness.user; } },
    entities: harness.store,
    asServiceRole: { entities: harness.store },
  };
}
