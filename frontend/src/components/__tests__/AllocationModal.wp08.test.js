/**
 * RC90 WP-08 — a line written to 🏢 property or 🚐 a car (WP-07) keeps its destination when the
 * office opens and saves it here, and a refusal with an object as detail is shown as text.
 */
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";

jest.mock("react-i18next", () => ({ useTranslation: () => ({ t: (k) => k }) }));
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "Accountant" } }) }));
const mockApi = { get: jest.fn(), post: jest.fn() };
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockApi.get(...a), post: (...a) => mockApi.post(...a) } }));

// eslint-disable-next-line import/first
import AllocationModal from "@/components/AllocationModal";

const LINE = { id: "l1", description: "Флекс", qty: 3, unit: "бр", allocations: [{ type: "company_asset", ref_id: "company", qty: 1 }, { type: "vehicle", ref_id: "car1", qty: 2 }] };

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.get.mockImplementation((url) => {
    if (url === "/assets/units") return Promise.resolve({ data: { items: [{ id: "car1", item_type: "vehicle", item_name: "Бус 1" }] } });
    if (url === "/assets/vehicles") return Promise.reject({ response: { status: 404 } });   // a server before WP-11
    if (url === "/users") return Promise.reject(new Error("403"));
    return Promise.resolve({ data: [] });
  });
});

test("both destinations are shown and saved unchanged; an object detail is readable", async () => {
  mockApi.post.mockRejectedValue({ response: { data: { detail: { error_code: "X", message: "Фактурата е заключена" } } } });
  render(<AllocationModal open onOpenChange={() => {}} line={LINE} onSave={() => {}} />);
  expect(await screen.findByText("Бус 1")).toBeInTheDocument();
  expect(screen.getByText("Фирмата")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Запази"));
  await waitFor(() => expect(mockApi.post).toHaveBeenCalled());
  expect(mockApi.post.mock.calls[0][1].allocations.map((a) => [a.type, a.ref_id, a.qty])).toEqual([["company_asset", "company", 1], ["vehicle", "car1", 2]]);
  expect(await screen.findByText("Фактурата е заключена")).toBeInTheDocument();
});
