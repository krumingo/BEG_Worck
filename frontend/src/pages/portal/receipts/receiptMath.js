// RC90 WP-08 — the arithmetic of a receipt on the phone (Р194, Р197, Р198, Р199).
// The server (app/services/receipts.py: line_totals, draft_totals) decides; this file repeats
// its rounding, so the number the person sees before „Изпрати“ is the number that is saved.

export const GROSS = "gross";   // the price as on a cash receipt — with VAT
export const NET = "net";       // the price as on an invoice — without VAT
export const DEFAULT_VAT = 20;
export const EPS = 0.0001;

/** Python round(x, 2): half to even on an exact tie, otherwise the nearest cent. */
export function round2(x) {
  const v = Number(x) || 0;
  const eighths = v * 8;
  if (Number.isInteger(eighths) && eighths % 2 !== 0) {
    const low = Math.floor(v * 100);
    return (low % 2 === 0 ? low : low + 1) / 100;
  }
  return Number(v.toFixed(2));
}

const round6 = (x) => Math.round((Number(x) || 0) * 1e6) / 1e6;
const round8 = (x) => Math.round((Number(x) || 0) * 1e8) / 1e8;

/** A number typed on a Bulgarian phone („12,50“) or null. */
export function parseNum(value) {
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  const s = String(value ?? "").trim().replace(/\s/g, "").replace(",", ".");
  if (!/^\d*\.?\d+$|^\d+\.$/.test(s)) return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

const withVat = (ex, vat) => round2(ex + round2((ex * vat) / 100));

/**
 * The amounts of one form line {qty, price, vat} read in `mode`, and the `unit_price`
 * (without VAT) the server expects. A price with VAT is turned into the net amount whose
 * total is closest to what was paid; for some sums no net amount in cents gives the paid
 * sum exactly (9.99 at 20 %), then `inc` is 1 cent off — and that is also what is saved.
 */
export function lineAmounts(line, mode = NET) {
  const qty = parseNum(line.qty) || 0;
  const price = parseNum(line.price) || 0;
  const vat = Number(line.vat ?? DEFAULT_VAT);
  let ex;
  let unitPrice;
  if (line.savedUnitPrice != null && line.savedKey === lineKey(line, mode)) {
    unitPrice = line.savedUnitPrice;                 // untouched since it was read: no drift
    ex = round2(qty * unitPrice);
  } else if (mode === GROSS) {
    const paid = round2(qty * price);
    const base = round2(paid / (1 + vat / 100));
    ex = [base, round2(base - 0.01), round2(base + 0.01)]
      .reduce((best, c) => (Math.abs(withVat(c, vat) - paid) < Math.abs(withVat(best, vat) - paid) - 1e-9 ? c : best));
    if (paid <= 0) ex = 0;
    unitPrice = qty > 0 ? round8(ex / qty) : 0;
  } else {
    unitPrice = price;
    ex = round2(qty * price);
  }
  const inc = withVat(ex, vat);
  return { ex, vat: round2(inc - ex), inc, unit_price: unitPrice };
}

export const lineKey = (line, mode) => `${mode}|${parseNum(line.qty)}|${parseNum(line.price)}|${Number(line.vat ?? DEFAULT_VAT)}`;

export function totals(lines, mode = NET) {
  const rows = lines.map((l) => lineAmounts(l, mode));
  const ex = round2(rows.reduce((s, r) => s + r.ex, 0));
  const inc = round2(rows.reduce((s, r) => s + r.inc, 0));
  return { ex, vat: round2(inc - ex), inc };          // Р198: ДДС = общо − нето
}

// ── splitting a line between projects (Р194(3), Р199(2)) ───────────────────────

/** „поравно“: whole pieces when they divide, the rest stays on the last one (Σ = qty). */
export function splitEqually(qty, refs) {
  const q = parseNum(qty) || 0;
  if (!refs.length) return [];
  const whole = Number.isInteger(q) && q >= refs.length;
  const part = whole ? Math.floor(q / refs.length) : round6(q / refs.length);
  const out = refs.map((ref) => ({ ref_id: ref, qty: part }));
  out[out.length - 1].qty = round6(q - part * (refs.length - 1));
  return out;
}

/** The step of −/+: 1 piece for whole quantities ≥ 2, otherwise 10 % (Р199(2)). */
export function splitStep(qty) {
  const q = parseNum(qty) || 0;
  return Number.isInteger(q) && q >= 2 ? 1 : round6(q / 10);
}

/** Move `delta` to part `index`, taking it from / giving it to the next one; Σ stays. */
export function moveShare(parts, index, delta) {
  if (parts.length < 2) return parts;
  const other = index === parts.length - 1 ? 0 : index + 1;
  let d = delta;
  if (parts[index].qty + d < 0) d = -parts[index].qty;
  if (parts[other].qty - d < 0) d = parts[other].qty;
  return parts.map((p, i) => (i === index ? { ...p, qty: round6(p.qty + d) }
    : i === other ? { ...p, qty: round6(p.qty - d) } : p));
}

/** The split keeps its proportions when the quantity of the line changes. */
export function rescale(parts, qty) {
  const q = parseNum(qty) || 0;
  const sum = parts.reduce((s, p) => s + p.qty, 0);
  if (!parts.length) return parts;
  if (parts.length === 1 || sum <= 0) return splitEqually(q, parts.map((p) => p.ref_id));
  const out = parts.map((p) => ({ ...p, qty: round6((p.qty / sum) * q) }));
  out[out.length - 1].qty = round6(q - out.slice(0, -1).reduce((s, p) => s + p.qty, 0));
  return out;
}

// ── the AI reading (WP-09) → the form ──────────────────────────────────────────

/**
 * Are the prices on the document with or without VAT? From its own totals when they say so
 * (Σ lines = total → with; Σ lines = subtotal → without), otherwise by the kind of the
 * document. The person sees the mode and can switch it.
 */
export function priceModeOf(reading) {
  const lines = (reading && reading.lines) || [];
  const sum = round2(lines.reduce((s, l) => s + (l.total ?? (l.quantity ?? 1) * (l.unit_price ?? 0)), 0));
  const near = (v) => v != null && sum > 0 && Math.abs(sum - v) <= 0.011 * Math.max(lines.length, 1);
  if (near(reading?.total_amount)) return GROSS;
  if (near(reading?.subtotal_amount)) return NET;
  return reading?.document_type === "invoice" ? NET : GROSS;
}

/**
 * The lines of a reading as form lines. WP-09 names them `quantity` / `vat_rate`, the
 * receipt API `qty` / `vat_percent` — the names are translated here, in one place.
 */
export function linesFromReading(reading) {
  const noVat = reading?.vat_amount === 0;
  return ((reading && reading.lines) || []).map((l, i) => {
    const qty = l.quantity > 0 ? l.quantity : 1;
    const price = l.unit_price > 0 ? l.unit_price : (l.total > 0 ? round6(l.total / qty) : "");
    return { key: `ai-${i}`, description: l.description || "", unit: l.unit || "", qty, price,
      vat: l.vat_rate ?? (noVat ? 0 : DEFAULT_VAT), confidence: l.confidence ?? null,
      check: !!l.needs_check || price === "", asset: l.kind === "company_asset", parts: [] };
  });
}

/** goods | fuel | vehicle — the kind the AI suggests; the person only confirms (Р196(1)). */
export function kindOf(reading) {
  const k = reading && reading.suggested_kind;
  return k === "fuel" || k === "vehicle" ? k : "goods";
}

// ── a saved receipt ↔ the form ─────────────────────────────────────────────────

/** The VAT rate of a receipt whose lines came without it (the Worker, Р198). */
export function inferVat(doc) {
  const net = ((doc && doc.lines) || []).map((l) => round2((l.qty || 0) * (l.unit_price || 0)));
  const total = doc?.totals?.total;
  if (total == null || !net.length) return DEFAULT_VAT;
  const hit = [20, 9, 0].find((v) => Math.abs(round2(net.reduce((s, ex) => s + withVat(ex, v), 0)) - total) < 0.005);
  return hit ?? DEFAULT_VAT;
}

export function linesFromReceipt(doc, mode) {
  const fallback = inferVat(doc);
  return ((doc && doc.lines) || []).map((l) => {
    const vat = l.vat_percent ?? fallback;
    const row = { key: l.id, id: l.id, description: l.description || "", unit: l.unit || "", qty: l.qty,
      vat, confidence: l.confidence ?? null, check: false, line_kind: l.line_kind || "material",
      holder_user_id: l.holder_user_id || null, request_id: l.request_id || null,
      parts: (l.allocations || []).filter((a) => a.type === "project").map((a) => ({ ref_id: a.ref_id, qty: a.qty })),
      other: (l.allocations || []).filter((a) => a.type !== "project") };
    const ex = round2((l.qty || 0) * (l.unit_price || 0));
    row.price = l.unit_price == null ? "" : mode === GROSS && l.qty ? round2(withVat(ex, vat) / l.qty) : l.unit_price;
    if (l.unit_price != null) { row.savedUnitPrice = l.unit_price; row.savedKey = lineKey(row, mode); }
    return row;
  });
}

/** One form line as the API takes it. `office` may send the kind of the line (Р197(2)). */
export function lineToApi(line, { mode, vehicleId = null, office = false } = {}) {
  const qty = parseNum(line.qty);
  const out = { description: (line.description || "").trim(), unit: line.unit || null, qty,
    unit_price: lineAmounts(line, mode).unit_price, vat_percent: Number(line.vat ?? DEFAULT_VAT) };
  if (line.id) out.id = line.id;
  if (line.confidence != null) out.confidence = line.confidence;
  if (line.request_id) out.request_id = line.request_id;
  if (office && line.line_kind) out.line_kind = line.line_kind;
  if (office && line.holder_user_id) out.holder_user_id = line.holder_user_id;
  if (vehicleId) out.allocations = [{ type: "vehicle", ref_id: vehicleId, qty }];
  else if (line.parts?.length) {
    out.allocations = line.parts.filter((p) => p.qty > 0).map((p) => ({ type: "project", ref_id: p.ref_id, qty: p.qty }));
  } else if (line.other?.length) {
    out.allocations = line.other.map((a) => ({ type: a.type, ref_id: a.ref_id, qty: line.other.length === 1 ? qty : a.qty }));
  }
  return out;
}

// ── which project a line belongs to (Р194(3)) ──────────────────────────────────
const norm = (s) => String(s || "").toLowerCase().replace(/[^a-zа-я0-9]+/gi, " ").trim();

/** An open request of the person that asks for this item → {project_id, request_id}. */
export function requestFor(description, requests) {
  const name = norm(description);
  if (name.length < 4) return null;
  for (const r of requests || []) {
    if (["rejected", "cancelled"].includes(r.status)) continue;
    for (const ln of r.lines || []) {
      const asked = norm(ln.material_name || ln.description || ln.name);
      if (asked.length >= 4 && (asked === name || name.includes(asked) || asked.includes(name))) {
        return { project_id: r.project_id, request_id: r.id, number: r.request_number || r.number || null };
      }
    }
  }
  return null;
}
