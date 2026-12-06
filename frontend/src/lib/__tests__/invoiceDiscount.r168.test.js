/**
 * Р168 (Р167(2)) — the invoice editor's discount preview: the same rule as the backend
 * (line discount, invoice discount on the rest spread over the lines, VAT after both).
 */
import { allocate, computeInvoice, discountOf, lineDiscountPayload, lineDiscountState }
  from "@/lib/invoiceDiscount";

const line = (unit_price, extra = {}) => ({ qty: 1, unit_price, ...extra });

test("invoice 0000025355: 1 655,76 with 25 % → 1 241,82, the shares add up exactly", () => {
  const c = computeInvoice([line(1000), line(455.76), line(200)], { type: "percent", value: 25 }, 20);
  expect(c.gross).toBe(1655.76);
  expect(c.invoiceDiscount).toBe(413.94);
  expect(c.subtotal).toBe(1241.82);
  expect(c.vat).toBe(248.36);
  expect(c.total).toBe(1490.18);
  expect(c.lines.map((l) => l.invoice_discount_share)).toEqual([250, 113.94, 50]);
  expect(c.errors).toEqual([]);
});

test("line % and amount, then an invoice amount; VAT after both", () => {
  const c = computeInvoice(
    [line(100, { qty: 3, discount_type: "percent", discount_value: "10" }),
     line(50, { discount_type: "amount", discount_value: 5 }), line(85)],
    { type: "amount", value: 40 }, 20);
  expect(c.lines.map((l) => l.line_net_amount)).toEqual([270, 45, 85]);
  expect(c.linesDiscount).toBe(35);
  expect(c.lines.map((l) => l.invoice_discount_share)).toEqual([27, 4.5, 8.5]);
  expect([c.subtotal, c.vat, c.total]).toEqual([360, 72, 432]);
});

test("no discount → the old formula (qty × price, VAT on the sum)", () => {
  const c = computeInvoice([line(123.45, { qty: 3 }), line(0.1), line(99.99)], { value: "" }, 20);
  expect(c.hasDiscount).toBe(false);
  expect(c.subtotal).toBe(470.44);
  expect(c.vat).toBe(94.09);
  expect(c.total).toBe(564.53);
});

test("invalid discounts are reported, not applied", () => {
  expect(discountOf(100, "amount", 100.01).error).toBeTruthy();
  expect(discountOf(100, "percent", 101).error).toBeTruthy();
  expect(discountOf(100, "percent", -1).error).toBeTruthy();
  const c = computeInvoice([line(100, { discount_type: "amount", discount_value: 150 })], {}, 20);
  expect(c.errors).toHaveLength(1);
  expect(c.subtotal).toBe(100);
});

test("allocation always adds up to the discount", () => {
  for (let k = 0; k < 300; k += 1) {
    const w = Array.from({ length: 1 + (k % 7) }, (_, i) => Math.round(((i + 1) * 977.31 * (k + 3)) % 3000) / 100);
    const amount = Math.round(w.reduce((s, x) => s + x, 0) * 37) / 100;
    const parts = allocate(amount, w);
    expect(Math.round(parts.reduce((s, x) => s + x, 0) * 100) / 100).toBe(amount);
  }
});

test("the API shape of a line discount round-trips", () => {
  expect(lineDiscountPayload({ discount_type: "amount", discount_value: "5" }))
    .toEqual({ discount_percent: null, discount_amount: 5 });
  expect(lineDiscountPayload({ discount_type: "percent", discount_value: "" }))
    .toEqual({ discount_percent: null, discount_amount: null });
  expect(lineDiscountState({ discount_percent: 10 })).toEqual({ discount_type: "percent", discount_value: 10 });
  expect(lineDiscountState({ discount_amount: 3 })).toEqual({ discount_type: "amount", discount_value: 3 });
});
