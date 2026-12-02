/**
 * PR 4 / Р151 (FLOW-019) — „Престой“: the approver marks an approved labor line as downtime
 * (reason + responsible party) with an Idempotency-Key, and returns it to labor with a reason;
 * a batched / paid line is locked; the cost is shown only to finance roles.
 */
import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";

const mockGet = jest.fn();
const mockPost = jest.fn();
let mockRole = "SiteManager";
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: jest.fn() },
}));
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { id: "sm", role: mockRole } }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

// eslint-disable-next-line import/first
import LaborQuantitiesPage from "@/pages/LaborQuantitiesPage";

const line = (over = {}) => ({
  line_id: "ln-1", date: "2026-12-01", worker_id: "w0", worker_name: "Иван", smr_type: "Шпакловка",
  hours: 8, state: "approved_unpaid", cost_type: "LABOR", downtime: null, downtime_void: null, history: [], ...over,
});

function api(downtime) {
  mockGet.mockImplementation((url) => {
    if (url === "/projects") return Promise.resolve({ data: [{ id: "p1", name: "Обект" }] });
    if (url === "/labor-quantities") return Promise.resolve({ data: { items: [], packages: [], waiting: 0, can_approve: true } });
    if (url === "/labor-quantities/downtime") return Promise.resolve({ data: downtime });
    if (url === "/labor-terms") return Promise.resolve({ data: { items: [] } });
    return Promise.reject(new Error(url));
  });
}

beforeEach(() => { mockGet.mockReset(); mockPost.mockReset(); mockRole = "SiteManager"; });

test("an approver marks an approved line as downtime with a reason, party and key", async () => {
  api({ items: [line()], can_classify: true, show_cost: false, downtime_hours: 0 });
  mockPost.mockResolvedValueOnce({ data: { id: "c1", status: "active" } });
  render(<LaborQuantitiesPage />);
  await waitFor(() => expect(screen.getByTestId("tab-downtime")).toBeInTheDocument());
  fireEvent.click(screen.getByTestId("tab-downtime"));
  await waitFor(() => expect(screen.getByTestId("downtime-line-ln-1")).toBeInTheDocument());
  expect(screen.queryByText(/€/)).not.toBeInTheDocument();             // no cost for SiteManager
  fireEvent.click(screen.getByTestId("downtime-classify"));
  expect(mockPost).not.toHaveBeenCalled();                            // no reason → nothing sent
  fireEvent.change(screen.getByTestId("downtime-reason"), { target: { value: "Липса на фронт" } });
  fireEvent.change(screen.getByTestId("downtime-party"), { target: { value: "client" } });
  fireEvent.click(screen.getByTestId("downtime-classify"));
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  const [url, body, cfg] = mockPost.mock.calls[0];
  expect(url).toBe("/labor-quantities/classify");
  expect(body).toEqual({ line_id: "ln-1", cost_type: "DOWNTIME", reason: "Липса на фронт", responsible_party: "client" });
  expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
});

test("an active downtime is returned to labor with a reason (void)", async () => {
  api({ items: [line({ cost_type: "DOWNTIME", downtime: { reason: "Липса на фронт", responsible_party: "client" },
                       history: [{ id: "c1", status: "active", reason: "Липса на фронт", classified_by: "sm" }] })],
        can_classify: true, show_cost: true, downtime_hours: 8 });
  mockPost.mockResolvedValueOnce({ data: { id: "c1", status: "void" } });
  render(<LaborQuantitiesPage />);
  await waitFor(() => expect(screen.getByTestId("tab-downtime")).toHaveTextContent("8 ч"));
  fireEvent.click(screen.getByTestId("tab-downtime"));
  await waitFor(() => expect(screen.getByTestId("downtime-void")).toBeInTheDocument());
  fireEvent.change(screen.getByTestId("downtime-reason"), { target: { value: "Грешно" } });
  fireEvent.click(screen.getByTestId("downtime-void"));
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  const [url, body, cfg] = mockPost.mock.calls[0];
  expect(url).toBe("/labor-quantities/classifications/c1/void");
  expect(body).toEqual({ reason: "Грешно" });
  expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
});

test("a paid line is locked; a role that cannot classify sees no buttons", async () => {
  api({ items: [line({ line_id: "ln-p", state: "paid" }), line({ line_id: "ln-2" })], can_classify: false,
        show_cost: false, downtime_hours: 0 });
  mockRole = "Technician";
  render(<LaborQuantitiesPage />);
  await waitFor(() => expect(screen.getByTestId("tab-downtime")).toBeInTheDocument());
  fireEvent.click(screen.getByTestId("tab-downtime"));
  await waitFor(() => expect(screen.getByTestId("downtime-line-ln-p")).toBeInTheDocument());
  expect(screen.getByText(/платен/)).toBeInTheDocument();
  expect(screen.queryByTestId("downtime-classify")).not.toBeInTheDocument();
});
