/** RC90 WP-08 — the sums on the phone are the sums the server saves (Р194, Р198, Р199). */
import { GROSS, NET, inferVat, kindOf, lineAmounts, lineToApi, linesFromReading, linesFromReceipt, moveShare, parseNum, priceModeOf, requestFor, rescale, round2, splitEqually, splitStep, totals } from "../receiptMath";

const sum = (parts) => Math.round(parts.reduce((s, p) => s + p.qty, 0) * 1e6) / 1e6;

test("round2 rounds like Python round(x, 2)", () => {
  expect([0.125, 0.375, 2.675, 1.005, 0.135].map(round2)).toEqual([0.12, 0.38, 2.67, 1, 0.14]);
});

test("numbers typed on a Bulgarian phone", () => {
  expect(parseNum("12,50")).toBe(12.5);
  expect(parseNum(" 1 200,5 ")).toBe(1200.5);
  expect([parseNum("abc"), parseNum(""), parseNum("-3"), parseNum("1.2.3")]).toEqual([null, null, null, null]);
});

test("a price with VAT comes back as the paid sum; the server gets the net unit price", () => {
  const a = lineAmounts({ qty: 2, price: "60", vat: 20 }, GROSS);
  expect(a).toEqual({ ex: 100, vat: 20, inc: 120, unit_price: 50 });
  expect(lineAmounts({ qty: 2, price: 50, vat: 20 }, NET).inc).toBe(120);
  // some sums have no net amount in cents: at most 1 cent off, and never silently more
  for (let c = 1; c < 3000; c += 7) {
    const paid = c / 100;
    expect(Math.abs(lineAmounts({ qty: 1, price: paid, vat: 20 }, GROSS).inc - paid)).toBeLessThanOrEqual(0.0101);
  }
});

test("VAT of the document = total − net (Р198)", () => {
  const s = totals([{ qty: 1, price: 10.33, vat: 20 }, { qty: 3, price: 1.11, vat: 9 }], NET);
  expect(s.vat).toBe(round2(s.inc - s.ex));
});

test("splitting keeps the quantity", () => {
  expect(splitEqually(10, ["a", "b", "c"]).map((p) => p.qty)).toEqual([3, 3, 4]);
  expect(sum(splitEqually(1, ["a", "b", "c"]))).toBe(1);
  expect([splitStep(10), splitStep(1), splitStep(2.5)]).toEqual([1, 0.1, 0.25]);
  let parts = splitEqually(10, ["a", "b"]);
  parts = moveShare(parts, 0, 1);
  expect(parts.map((p) => p.qty)).toEqual([6, 4]);
  expect(moveShare(parts, 0, 100).map((p) => p.qty)).toEqual([10, 0]);
  expect(moveShare(parts, 0, -100).map((p) => p.qty)).toEqual([0, 10]);
  expect(sum(rescale(parts, 7))).toBe(7);
});

test("the AI reading: names are translated, the price mode comes from the totals", () => {
  const reading = { document_type: "cash_receipt", total_amount: 24, subtotal_amount: 20, suggested_kind: "company_asset",
    lines: [{ description: "Лепило", quantity: 2, unit: "бр", unit_price: 10, total: 20, vat_rate: 9, needs_check: true }] };
  expect(priceModeOf(reading)).toBe(NET);
  expect(priceModeOf({ ...reading, total_amount: 20, subtotal_amount: null })).toBe(GROSS);
  expect(linesFromReading(reading)[0]).toMatchObject({ qty: 2, price: 10, vat: 9, check: true });
  expect(kindOf(reading)).toBe("goods");
});

test("a saved line opened and saved again does not drift; the worker's line has its VAT back", () => {
  const doc = { totals: { total: 9.98 }, lines: [{ id: "l1", description: "Х", qty: 3, unit_price: 2.77333333, allocations: [{ type: "project", ref_id: "p", qty: 3 }] }] };
  expect(inferVat(doc)).toBe(20);
  const [row] = linesFromReceipt(doc, GROSS);
  expect(lineToApi(row, { mode: GROSS })).toMatchObject({ id: "l1", unit_price: 2.77333333, vat_percent: 20, qty: 3 });
});

test("only the office sends the kind of a line", () => {
  const line = { description: "Флекс", qty: 1, price: 100, vat: 20, line_kind: "tool", parts: [{ ref_id: "p", qty: 1 }] };
  expect(lineToApi(line, { mode: NET })).not.toHaveProperty("line_kind");
  expect(lineToApi(line, { mode: NET, office: true }).line_kind).toBe("tool");
});

test("an open request gives the project of its item", () => {
  const requests = [{ id: "r1", project_id: "p1", request_number: "МЗ-1", status: "approved", lines: [{ material_name: "Лепило за плочки" }] }];
  expect(requestFor("ЛЕПИЛО ЗА ПЛОЧКИ 25 кг", requests)).toEqual({ project_id: "p1", request_id: "r1", number: "МЗ-1" });
  expect(requestFor("Боя", requests)).toBeNull();
});
