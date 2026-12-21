/**
 * RC90 fix-04c (Р205, Krum 21.12.2026): several payments to one person in one day, together
 * above the firm's limit → the payment is made and the server's answer carries
 * ``payment_warnings`` (backend app/services/payment_core.py). Shown once per payment, for
 * the answer of a payment (POST) only — a list that contains old warnings shows nothing.
 */
import { toast } from "sonner";

export const PAYMENT_WARNING_MS = 12000;

export function showPaymentWarnings(res) {
  if ((res?.config?.method || "").toLowerCase() !== "post") return;
  const list = res?.data?.payment_warnings;
  if (!Array.isArray(list)) return;
  list.forEach((w) => {
    if (w?.message) toast.warning(w.message, { id: `payment-warning-${w.payment_id}`, duration: PAYMENT_WARNING_MS });
  });
}
