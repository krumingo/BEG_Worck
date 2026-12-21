/**
 * BOT3-06 (Р118) — an advance above the firm's limit: 202 = it is NOT given; the screen says that
 * it waits for the second person and lists it; once approved, "Дай (одобрено)" sends the exact
 * approved request with its approval_id.
 */
import React from "react";
import { render, screen, waitFor, fireEvent, act } from "@testing-library/react";
import "@testing-library/jest-dom";
import part from "@/i18n/parts/wp-04.bg.json";
import partEn from "@/i18n/parts/wp-04.en.json";

jest.mock("react-i18next", () => {
  const dict = require("@/i18n/parts/wp-04.bg.json");
  const t = (key) => key.split(".").reduce((o, k) => (o ? o[k] : undefined), dict) ?? key;
  return { useTranslation: () => ({ t }) };
});
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { role: "Admin" } }) }));
const mockGet = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
}));
jest.mock("@/components/ui/select", () => {
  const React = require("react");
  const Ctx = React.createContext(null);
  return {
    Select: ({ value, onValueChange, children }) => <Ctx.Provider value={{ value, onValueChange }}>{children}</Ctx.Provider>,
    SelectTrigger: ({ children, ...p }) => <div data-testid={p["data-testid"]}>{children}</div>,
    SelectValue: () => null,
    SelectContent: ({ children }) => <div>{children}</div>,
    SelectItem: ({ value, children }) => {
      const ctx = React.useContext(Ctx);
      return <button type="button" data-testid={`opt-${value}`} onClick={() => ctx.onValueChange(value)}>{children}</button>;
    },
  };
});

// eslint-disable-next-line import/first
import AdvancesPage from "@/pages/AdvancesPage";

const REQUEST = { user_id: "w1", type: "Advance", amount: 2000, account_id: "cash", currency: "EUR" };
const APPR = { id: "ap1", action: "hr.advance.create", amount: 2000, request: REQUEST,
               subject: { recipient_name: "Иван Тест" } };

function serve({ pending = [], approved = [] } = {}) {
  mockGet.mockImplementation((url, cfg) => {
    if (url === "/payment-approvals") return Promise.resolve({ data: cfg.params.status === "approved" ? approved : pending });
    if (url === "/employees") return Promise.resolve({ data: [{ id: "w1", name: "Иван Тест" }] });
    if (url === "/finance/accounts") return Promise.resolve({ data: [{ id: "cash", name: "Каса" }] });
    return Promise.resolve({ data: [] });
  });
}

beforeEach(() => { jest.clearAllMocks(); window.alert = jest.fn(); });

test("202: the form closes, the person is told it waits, the waiting advance is listed", async () => {
  serve();
  render(<AdvancesPage />);
  await screen.findByTestId("advances-table");
  expect(screen.queryByTestId("advance-approvals")).toBeNull();
  await waitFor(() => expect(screen.getAllByTestId("opt-w1").length).toBeGreaterThan(0));
  fireEvent.click(screen.getByTestId("create-advance-btn"));
  const dialog = await screen.findByTestId("advance-dialog");
  fireEvent.click(dialog.querySelector('[data-testid="opt-w1"]'));
  fireEvent.change(screen.getByTestId("form-amount-input"), { target: { value: "2000" } });
  serve({ pending: [{ ...APPR, status: "pending" }] });
  mockPost.mockResolvedValue({ status: 202, data: { approval_required: true, message: "чака одобрение" } });
  await act(async () => { fireEvent.click(screen.getByTestId("form-save-btn")); });
  expect(window.alert).toHaveBeenCalledWith("чака одобрение");
  expect(screen.queryByTestId("advance-dialog")).toBeNull();
  expect(await screen.findByTestId("advance-approval-ap1")).toHaveTextContent(part.wp04.pay.waitingApproval);
  expect(screen.queryByTestId("advance-give-ap1")).toBeNull();          // cannot be given yet
  expect(screen.queryByTestId("advance-row-ap1")).toBeNull();           // and is not an advance
});

test("approved: 'Дай (одобрено)' sends the exact approved request once", async () => {
  serve({ approved: [{ ...APPR, status: "approved" }, { ...APPR, id: "other", action: "pay_run.mark_paid", status: "approved" }] });
  render(<AdvancesPage />);
  const btn = await screen.findByTestId("advance-give-ap1");
  expect(btn).toHaveTextContent(part.wp04.advance.giveApproved);
  expect(screen.queryByTestId("advance-give-other")).toBeNull();
  mockPost.mockResolvedValue({ status: 201, data: { id: "adv" } });
  serve();
  await act(async () => { fireEvent.click(btn); });
  const [url, body, cfg] = mockPost.mock.calls[0];
  expect(url).toBe("/advances");
  expect(body).toEqual({ ...REQUEST, approval_id: "ap1" });
  expect(cfg.headers["Idempotency-Key"]).toBe("advance-approved-ap1");
  await waitFor(() => expect(screen.queryByTestId("advance-approvals")).toBeNull());
});

test("bg and en have the same advance keys", () => {
  expect(Object.keys(partEn.wp04.advance)).toEqual(Object.keys(part.wp04.advance));
});
