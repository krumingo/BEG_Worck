/**
 * RC90 fix-04c (Р205, Krum 21.12.2026): several payments to one person in one day, together
 * above the firm's limit → the payment is made and the server's answer carries
 * ``payment_warnings`` (backend app/services/payment_core.py). Р206: also when the cash desk
 * is below zero after the payment; one payment may carry both. Each is shown once, for the
 * answer of a payment (POST) only — a list that contains old warnings shows nothing. A pay run
 * takes many payments from one desk: the desk has ONE toast, the last balance stays.
 */
import { toast } from "sonner";

export const PAYMENT_WARNING_MS = 12000;

export function showPaymentWarnings(res) {
  if ((res?.config?.method || "").toLowerCase() !== "post") return;
  const list = res?.data?.payment_warnings;
  if (!Array.isArray(list)) return;
  list.forEach((w) => {
    if (w?.message) toast.warning(w.message, { id: `payment-warning-${w.code}-${w.account_id || w.payment_id}`, duration: PAYMENT_WARNING_MS });
  });
}
