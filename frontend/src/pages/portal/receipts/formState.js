// RC90 WP-08 — the state of the receipt form ↔ the body of /api/receipts.
import { DEFAULT_VAT, EPS, GROSS, NET, kindOf, lineToApi, linesFromReading, linesFromReceipt, parseNum,
  priceModeOf, requestFor, splitEqually, totals } from "./receiptMath";

export const OFFICE = ["Owner", "Admin", "Accountant"];
export const isOffice = (role) => OFFICE.includes(role);
export const VEHICLE_SUBKINDS = ["repair", "consumables", "oil", "other"];

let seq = 0;
export const emptyLine = (projectId) => ({ key: `new-${++seq}`, description: "", unit: "", qty: 1, price: "",
  vat: DEFAULT_VAT, parts: projectId ? [{ ref_id: projectId, qty: 1 }] : [] });

/** Mockup §5.1: from a request → 🏦; money in hand → 💵; the office → 💳; otherwise → 👛. */
export function defaultPay({ role, requestId, balance }) {
  if (requestId && role !== "Worker") return "bank";
  if (balance > 0) return "accountable";
  return isOffice(role) ? "card" : "own";
}

export function newForm({ projectId = null, requestId = null, paidWith, buyerId = null, vehicles = [] }) {
  return { doc_kind: "goods", doc_subkind: requestId ? "request" : null, document_type: "cash_receipt",
    supplier_name: "", supplier_eik: "", receipt_no: "", receipt_date: "", currency: "EUR",
    paid_with: paidWith, project_id: projectId, vehicle_id: (vehicles.find((v) => v.mine) || {}).id || null,
    account_id: null, buyer_user_id: buyerId, request_id: requestId, note: "", mode: GROSS, lines: [], litres: "", amount: "", odometer_km: "" };
}

/** The AI reading into the form — a proposal; the person sees and confirms every line. */
export function withReading(form, reading, { requests = [], projects = [] } = {}) {
  const mode = priceModeOf(reading);
  const kind = kindOf(reading);
  const known = new Set(projects.map((p) => p.id));
  const lines = linesFromReading(reading).map((l) => {
    const hit = form.project_id ? null : requestFor(l.description, requests);
    const target = hit && known.has(hit.project_id) ? hit.project_id : form.project_id;
    return { ...l, request_id: form.request_id || (hit && known.has(hit.project_id) ? hit.request_id : null),
      suggested: hit && known.has(hit.project_id) ? hit.number || true : null,
      parts: target ? splitEqually(l.qty, [target]) : [] };
  });
  const fuel = lines.find((l) => /^(л|l|lt|литр)/i.test(l.unit)) || lines[0];
  return { ...form, mode, lines, doc_kind: kind,
    document_type: reading.document_type === "invoice" ? "invoice" : "cash_receipt",
    supplier_name: reading.supplier_name || "", supplier_eik: reading.supplier_eik || "",
    receipt_no: reading.invoice_number || "",
    receipt_date: /^\d{4}-\d{2}-\d{2}$/.test(reading.invoice_date || "") ? reading.invoice_date : "",
    // FIX-SEC-06: the reading never invents a currency — not on the document → the person picks
    currency: reading.currency || null,
    litres: kind === "fuel" && fuel ? fuel.qty : "", amount: kind === "fuel" ? reading.total_amount ?? "" : "",
    fuelVat: kind === "fuel" && fuel ? fuel.vat : DEFAULT_VAT };
}

export function formFromReceipt(doc, mode) {
  // Р197(2): the person cannot set the kind of a line, so a tool the AI recognised reaches
  // the office as a hint („фирмено имущество?“) on the material line; the office decides.
  const tools = new Set(((doc.ai_reading || {}).lines || []).filter((l) => l.kind === "company_asset").map((l) => l.description));
  const lines = linesFromReceipt(doc, mode).map((l) => ({ ...l, asset: tools.has(l.description) && !isAssetLine(l) }));
  const fuel = doc.doc_kind === "fuel" && lines.length === 1;
  const t = fuel ? totals(lines, mode) : null;
  return { doc_kind: doc.doc_kind || "goods", doc_subkind: doc.doc_subkind || null,
    document_type: doc.document_type || "cash_receipt", supplier_name: doc.supplier_name || "",
    supplier_eik: doc.supplier_eik || "", receipt_no: doc.receipt_no || "", receipt_date: doc.receipt_date || "",
    currency: doc.currency || null, paid_with: doc.paid_with || null, project_id: doc.project_id || null,
    vehicle_id: doc.vehicle_id || null, account_id: doc.account_id || null, note: doc.note || "",
    request_id: lines.find((l) => l.request_id)?.request_id || null, mode, lines,
    odometer_km: doc.odometer_km ?? "", litres: fuel ? lines[0].qty : "", amount: fuel ? t.inc : "", fuelVat: fuel ? lines[0].vat : DEFAULT_VAT };
}

/** The lines that are sent: fuel is one line „литри × цена“, the rest as typed. */
export function linesOf(form, text = (k) => k) {
  if (form.doc_kind !== "fuel") return form.lines;
  const litres = parseNum(form.litres);
  const amount = parseNum(form.amount);
  if (!litres || !amount) return [];
  const id = form.lines.length === 1 ? form.lines[0].id : undefined;
  return [{ key: "fuel", id, description: text("kind.fuel"), unit: "л", qty: litres, price: amount / litres,
    vat: form.fuelVat ?? DEFAULT_VAT, parts: form.project_id ? [{ ref_id: form.project_id, qty: litres }] : [] }];
}
/** Fuel is typed as the paid amount, so it is always „with VAT“. */
export const modeOf = (form) => (form.doc_kind === "fuel" ? GROSS : form.mode);
export const formTotals = (form) => totals(linesOf(form), modeOf(form));

const toVehicle = (form) => (form.doc_kind !== "goods" && form.vehicle_id ? form.vehicle_id : null);
/** The kilometres of the chosen car (Р193): a whole number, null = not given, NaN = not a number. */
export const kmOf = (form) => {
  if (!toVehicle(form) || String(form.odometer_km ?? "").trim() === "") return null;
  const n = parseNum(form.odometer_km);
  return Number.isInteger(n) ? n : NaN;
};
export const isAssetLine = (l) => l.line_kind === "tool" || l.line_kind === "machine";

/** The first thing that is missing, as a text key; null = may be sent. The server checks again. */
export function problemOf(form, { role, isOwnerBuyer = false, hasMedia = true } = {}) {
  const lines = linesOf(form);
  if (form.doc_kind === "fuel" && !lines.length) return "need.fuel";
  if (!lines.length) return "need.line";
  if (lines.some((l) => !(l.description || "").trim())) return "need.name";
  if (lines.some((l) => !(parseNum(l.qty) > 0))) return "need.qty";
  if (lines.some((l) => !(parseNum(l.price) > 0))) return "need.price";
  if (!toVehicle(form)) {
    const open = lines.some((l) => !isAssetLine(l) && !(l.other?.length)
      && Math.abs((l.parts || []).reduce((s, p) => s + p.qty, 0) - parseNum(l.qty)) > EPS);
    if (open) return form.doc_kind === "goods" ? "need.project" : "need.vehicle";
  }
  if (Number.isNaN(kmOf(form))) return "need.km";
  if (form.document_type === "invoice" && !form.supplier_name.trim()) return "need.supplier";
  if (form.document_type === "cash_receipt" && !hasMedia) return "need.photo";
  if (!form.currency) return "need.currency";
  if (!form.paid_with) return "need.pay";
  if (isOwnerBuyer && role === "Owner" && form.paid_with === "card" && !form.account_id) return "need.account";
  return null;
}

export function bodyOf(form, { role, mediaId, text } = {}) {
  const office = isOffice(role);
  const vehicleId = toVehicle(form);
  const out = { doc_kind: form.doc_kind, doc_subkind: form.doc_kind === "fuel" ? "fuel" : form.doc_subkind || null,
    document_type: form.document_type, paid_with: form.paid_with, supplier_name: form.supplier_name.trim() || null,
    supplier_eik: form.supplier_eik || null, receipt_no: form.receipt_no.trim() || null,
    receipt_date: form.receipt_date || null, currency: form.currency, project_id: form.project_id || null,
    vehicle_id: vehicleId, odometer_km: kmOf(form), note: form.note.trim() || null, unreadable: false,
    lines: linesOf(form, text).map((l) => lineToApi(l, { mode: modeOf(form), vehicleId, office })) };
  if (mediaId) out.media_id = mediaId;
  if (office && form.account_id) out.account_id = form.account_id;
  return out;
}

/** „Изпрати така — Крум ще я провери“ (Р194(2)): the photo, how it was paid, no lines. */
export function unreadableBody(form, mediaId) {
  return { media_id: mediaId, unreadable: true, paid_with: form.paid_with, project_id: form.project_id || null,
    doc_kind: form.doc_kind, vehicle_id: toVehicle(form), odometer_km: kmOf(form) || null, note: form.note.trim() || null, lines: [] };
}

/** One project for the whole document; property and car lines stay where they are (Р199(1)). */
export const setAllProjects = (form, id) => ({ ...form, project_id: id,
  lines: form.lines.map((l) => (isAssetLine(l) ? l : { ...l, parts: splitEqually(l.qty, [id]) })) });

export { GROSS, NET };
