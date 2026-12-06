/**
 * Р168 (Р167(2)) — invoice discounts, the same rule as the backend
 * (backend/app/services/invoice_discount.py); the server's figures are the official ones,
 * this is the live preview in the invoice editor.
 *
 *  line:    net = qty × unit_price − discount (% OR amount)
 *  invoice: discount (% OR amount) on the subtotal after the line discounts, spread over
 *           the lines in proportion to their net value, the last line taking the rounding
 *  VAT and total after both discounts. A document without a discount: the old formula.
 */

const r2 = (n) => Math.round((Number(n) || 0) * 100) / 100;
const num = (v) => {
  const n = parseFloat(v);
  return Number.isFinite(n) ? n : 0;
};

/** The discount of one level: {type: "percent" | "amount", value} → money, or an error. */
export function discountOf(base, type, value) {
  const v = num(value);
  if (!v) return { amount: 0, error: null };
  if (v < 0) return { amount: 0, error: "Отстъпката не може да е отрицателна" };
  if (type === "percent" && v > 100) return { amount: 0, error: "Отстъпката е над 100%" };
  const amount = type === "percent" ? r2((base * v) / 100) : r2(v);
  if (amount > Math.max(0, base) + 0.005) {
    return { amount: 0, error: "Отстъпката е по-голяма от сумата" };
  }
  return { amount, error: null };
}

/** Spread `amount` over `weights` in proportion; the last positive weight takes the rounding. */
export function allocate(amount, weights) {
  const out = weights.map(() => 0);
  const pos = weights.map((w, i) => (w > 0 ? i : -1)).filter((i) => i >= 0);
  const total = pos.reduce((s, i) => s + weights[i], 0);
  if (!amount || !pos.length || total <= 0) return out;
  const cents = Math.round(amount * 100);
  let given = 0;
  pos.slice(0, -1).forEach((i) => {
    const c = Math.round((cents * weights[i]) / total);
    out[i] = c / 100;
    given += c;
  });
  out[pos[pos.length - 1]] = (cents - given) / 100;
  return out;
}

/** A line's discount input as the API takes it: {discount_percent} | {discount_amount} | {}. */
export function lineDiscountPayload(line) {
  const v = num(line.discount_value);
  if (!v) return { discount_percent: null, discount_amount: null };
  return line.discount_type === "amount"
    ? { discount_percent: null, discount_amount: v }
    : { discount_percent: v, discount_amount: null };
}

/** The editor's line state from a stored line (discount_percent / discount_amount). */
export function lineDiscountState(line) {
  if (line.discount_amount) return { discount_type: "amount", discount_value: line.discount_amount };
  if (line.discount_percent) return { discount_type: "percent", discount_value: line.discount_percent };
  return { discount_type: "percent", discount_value: "" };
}

/**
 * Totals of the editor: lines [{qty, unit_price, discount_type, discount_value}],
 * invoice discount {type, value}, VAT %.
 */
export function computeInvoice(lines, invoiceDiscount, vatPercent) {
  const errors = [];
  const rows = lines.map((l, i) => {
    const qty = num(l.qty);
    const gross = r2(qty * num(l.unit_price));
    const d = discountOf(gross, l.discount_type || "percent", l.discount_value);
    if (d.error) errors.push(`Ред ${i + 1}: ${d.error}`);
    return { ...l, line_gross_amount: gross, line_discount: d.amount, line_net_amount: r2(gross - d.amount) };
  });
  const gross = r2(rows.reduce((s, l) => s + l.line_gross_amount, 0));
  const linesDiscount = r2(rows.reduce((s, l) => s + l.line_discount, 0));
  const afterLines = r2(rows.reduce((s, l) => s + l.line_net_amount, 0));
  const inv = discountOf(afterLines, (invoiceDiscount || {}).type || "percent", (invoiceDiscount || {}).value);
  if (inv.error) errors.push(`Фактура: ${inv.error}`);
  const shares = allocate(inv.amount, rows.map((l) => l.line_net_amount));
  const out = rows.map((l, i) => ({ ...l, invoice_discount_share: shares[i],
                                    line_total: r2(l.line_net_amount - shares[i]) }));
  const subtotal = r2(afterLines - inv.amount);
  const vat = r2((subtotal * (Number(vatPercent) || 0)) / 100);
  return {
    lines: out, gross, linesDiscount, afterLines, invoiceDiscount: inv.amount,
    subtotal, vat, total: r2(subtotal + vat), errors,
    hasDiscount: linesDiscount > 0 || inv.amount > 0,
  };
}
