// Base44 backend function: domestic parcel postage quote (Australia Post PAC API).
// Keeps the PAC key server-side. Called from the UI:
//   const { data } = await base44.functions.invoke("auspostQuote", { toPostcode: "3121", weightKg: 1.2, lengthCm: 30, widthCm: 20, heightCm: 8 });
// Secrets: AUSPOST_PAC_KEY, ORIGIN_POSTCODE
import { secrets } from "base44:runtime";

const PAC = "https://digitalapi.auspost.com.au/postage/parcel/domestic";

export function validate(p: any): string | null {
  if (!/^\d{4}$/.test(p.toPostcode ?? "")) return "toPostcode must be a 4-digit Australian postcode";
  if (!(p.weightKg > 0 && p.weightKg <= 22)) return "weightKg must be between 0 and 22";
  if ([p.lengthCm, p.widthCm, p.heightCm].some((d) => !(d > 0 && d <= 105))) return "each side must be 1-105 cm";
  return null;
}

export default async function (req: Request): Promise<Response> {
  const p = await req.json();
  const problem = validate(p);
  if (problem) return Response.json({ error: problem }, { status: 422 });

  const qs = new URLSearchParams({
    from_postcode: secrets.get("ORIGIN_POSTCODE") ?? "2000", to_postcode: p.toPostcode,
    length: String(p.lengthCm), width: String(p.widthCm), height: String(p.heightCm), weight: String(p.weightKg),
  });
  const res = await fetch(`${PAC}/service.json?${qs}`, { headers: { "AUTH-KEY": secrets.get("AUSPOST_PAC_KEY")! } });
  if (!res.ok) return Response.json({ error: `Australia Post ${res.status}` }, { status: 502 });

  let services = (await res.json()).services?.service ?? [];
  if (!Array.isArray(services)) services = [services]; // PAC returns an object when there's only one
  return Response.json(services.filter((s: any) => s.price).map((s: any) => ({
    code: s.code, name: s.name, priceCents: Math.round(Number(s.price) * 100),
  })));
}
