/** RC90 fix-04c (Р205): the warning of a payment is shown once, from the answer of a POST only. */
import { readFileSync } from "fs";
import { join } from "path";
import { toast } from "sonner";
import { showPaymentWarnings } from "@/lib/paymentWarnings";

jest.mock("sonner", () => ({ toast: { warning: jest.fn() } }));

const W = { code: "DAY", payment_id: "p1", message: "Иван Тест: 2 плащания днес, общо 1200.00 EUR" };
beforeEach(() => toast.warning.mockClear());

test("a payment with a warning shows it, keyed by the payment", () => {
  showPaymentWarnings({ config: { method: "post" }, data: { id: "a1", payment_warnings: [W, { code: "DAY", payment_id: "p2", message: "Втори" }] } });
  expect(toast.warning.mock.calls.map(([m, o]) => [m, o.id])).toEqual([
    [W.message, "payment-warning-DAY-p1"], ["Втори", "payment-warning-DAY-p2"]]);
});

test("Р206: a payment may warn about the day and about the desk; one toast per desk", () => {
  const cash = (payment_id, message) => ({ code: "CASH", payment_id, account_id: "acc-1", message });
  showPaymentWarnings({ config: { method: "post" }, data: { payment_warnings: [W, cash("p1", "-10"), cash("p2", "-20")] } });
  expect(toast.warning.mock.calls.map(([, o]) => o.id)).toEqual([
    "payment-warning-DAY-p1", "payment-warning-CASH-acc-1", "payment-warning-CASH-acc-1"]);
});

test.each([
  ["a list or a record read later", { config: { method: "get" }, data: { payment_warnings: [W] } }],
  ["a payment without a warning", { config: { method: "post" }, data: { id: "a1" } }],
  ["an empty answer", { config: { method: "post" }, data: "" }],
  ["no answer", undefined],
])("%s shows nothing", (_name, res) => {
  showPaymentWarnings(res);
  expect(toast.warning).not.toHaveBeenCalled();
});

test("the API client shows it for every screen", () => {
  const src = readFileSync(join(__dirname, "..", "api.js"), "utf8");
  expect(src).toMatch(/showPaymentWarnings\(res\)/);
});
