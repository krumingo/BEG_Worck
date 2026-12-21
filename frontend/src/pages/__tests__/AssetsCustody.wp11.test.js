/**
 * RC90 WP-11 — the asset screens keep the server's rule (FLOW-011): giving is a proposal,
 * the receiver accepts or refuses with a reason, a guest needs a phone + company + date, an
 * edit never sends an unchanged place (SKLAD-10), and the car shows its km and oil state.
 */
import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";
import bg from "@/i18n/parts/wp-11.bg.json";
import en from "@/i18n/parts/wp-11.en.json";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
let mockUser = { id: "me", role: "Worker" };
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: (...a) => mockPut(...a) },
}));
jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn(), useParams: () => ({ qrId: "QR-1", unitId: "u1" }) }), { virtual: true });
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("react-i18next", () => {
  const t = (k, d) => (d && typeof d === "object" ? `${k} ${Object.values(d).join(" ")}` : k);
  return { useTranslation: () => ({ t, i18n: { language: "bg" } }) };
});
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/components/UnitQrBlock", () => () => null);

/* eslint-disable import/first */
import MyToolsPage from "@/pages/MyToolsPage";
import ScanLandingPage from "@/pages/ScanLandingPage";
import AssetsUnitsPage from "@/pages/AssetsUnitsPage";
import AssetsVehiclesPage from "@/pages/AssetsVehiclesPage";
import AssetsIntakeReviewPage from "@/pages/AssetsIntakeReviewPage";
import HandoverForm from "@/components/assets/HandoverForm";
/* eslint-enable import/first */

const TARGETS = { people: [{ id: "b", name: "Б Тестов" }], projects: [], warehouses: [{ id: "w", name: "Склад" }] };
const PENDING = { id: "h1", unit_id: "u1", unit_name: "Къртач", qr_id: "QR-1", recipient_type: "user", status: "given",
  custodian_user_id: "me", custodian_name: "Аз", given_by_user_id: "a", given_by_name: "А Тестов", from_name: "А Тестов" };
const CAR = { id: "c1", kind: "vehicle", name: "Бус", plate: "TE0001CT", km: 120450, km_date: "2026-12-18", km_readings: [],
  holder_name: "Б Тестов", oil: { state: "due_soon", remaining_km: 950, last_km: 111400, next_km: 121400, interval_km: 10000 } };

const answer = (map) => mockGet.mockImplementation((url) => {
  const hit = Object.keys(map).filter((k) => url.startsWith(k)).sort((x, y) => y.length - x.length)[0];
  return hit ? Promise.resolve({ data: map[hit] }) : Promise.reject({ response: { status: 403, data: { detail: "не" } } });
});

beforeEach(() => {
  mockGet.mockReset(); mockPut.mockReset().mockResolvedValue({ data: {} });
  mockPost.mockReset().mockResolvedValue({ data: { status: "given" } });
  mockUser = { id: "me", role: "Worker" };
});

test("the receiver sees who still answers, accepts, or refuses only with a reason", async () => {
  answer({ "/assets/custody/my": { items: [], incoming: [PENDING], outgoing: [] } });
  render(<MyToolsPage />);
  const card = await screen.findByTestId("pending-h1");
  expect(card).toHaveTextContent("wp11.pending.still А Тестов");
  fireEvent.click(screen.getByTestId("refuse"));
  expect(screen.getByTestId("pending-confirm")).toBeDisabled();
  fireEvent.click(screen.getByTestId("kind-problem"));
  fireEvent.change(screen.getByTestId("pending-text"), { target: { value: "липсва батерия" } });
  fireEvent.click(screen.getByTestId("pending-confirm"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/custody/h1/decline", { kind: "problem", reason: "липсва батерия" }));
  fireEvent.click(await screen.findByTestId("accept"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/custody/h1/accept", {}));
});

test("a tool I gave stays in my list and shows that it waits", async () => {
  const pending = { ...PENDING, custodian_user_id: "b", custodian_name: "Б Тестов", from_name: "Аз" };
  answer({ "/assets/custody/my": { items: [{ id: "u1", item_name: "Къртач", pending }], incoming: [], outgoing: [pending] } });
  render(<MyToolsPage />);
  const row = await screen.findByTestId("mine-u1");
  expect(row).toHaveTextContent("wp11.pending.still Аз");
  expect(screen.queryByTestId("accept")).toBeNull();          // the giver never accepts for him
  expect(screen.queryByTestId("give-u1")).toBeNull();
  fireEvent.click(screen.getByTestId("take-back"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/custody/h1/cancel", {}));
});

test("giving to a person sends a proposal; a failed list is said, not shown as empty", async () => {
  answer({ "/assets/custody/my": { items: [{ id: "u1", item_name: "Къртач", pending: null }], incoming: [] }, "/assets/custody/targets": TARGETS });
  const { unmount } = render(<MyToolsPage />);
  fireEvent.click(await screen.findByTestId("give-u1"));
  fireEvent.click(await screen.findByTestId("target-b"));
  fireEvent.click(screen.getByTestId("handover-send"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/custody/give",
    { unit_id: "u1", note: null, due_back_at: null, custodian_user_id: "b" }));
  unmount();
  answer({});
  render(<MyToolsPage />);
  expect(await screen.findByText("wp11.retry")).toBeInTheDocument();
  expect(screen.queryByText("wp11.my.none")).toBeNull();
});

test("a guest needs name, phone, company and a date", async () => {
  answer({ "/assets/custody/targets": TARGETS });
  render(<HandoverForm unitId="u1" />);
  fireEvent.click(screen.getByTestId("to-guest"));
  const send = screen.getByTestId("handover-send");
  const type = (id, v) => fireEvent.change(screen.getByTestId(id), { target: { value: v } });
  await screen.findByTestId("guest-name");
  type("guest-name", "Гост Тестов"); type("guest-company", "Измислена фирма"); type("due-back", "2027-01-15");
  expect(send).toBeDisabled();
  type("guest-phone", "000 000 111");
  expect(send).toBeEnabled();
  fireEvent.click(send);
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/custody/give", {
    unit_id: "u1", note: null, due_back_at: "2027-01-15",
    guest: { name: "Гост Тестов", phone: "000 000 111", company: "Измислена фирма" } }));
});

test("the scan names the responsible person; taking it is my own acceptance", async () => {
  answer({ "/assets/qr/resolve/QR-1": { entity_type: "asset_unit", entity_id: "u1" },
    "/assets/units/u1": { id: "u1", item_name: "Къртач", status: "in_use", qr_id: "QR-1" },
    "/assets/custody/unit/u1": { holder_user_id: "a", holder_name: "А Тестов", pending: null, can_give: false } });
  render(<ScanLandingPage />);
  expect(await screen.findByTestId("holder")).toHaveTextContent("А Тестов");
  expect(screen.queryByTestId("give")).toBeNull();
  fireEvent.click(screen.getByTestId("take"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/units/u1/move", { action: "take" }));
});

test("editing an asset never sends the place unless another store is chosen (SKLAD-10)", async () => {
  mockUser = { id: "me", role: "Admin" };
  answer({ "/employees": [], "/assets/items": { items: [] }, "/warehouses": { items: [{ id: "w", name: "Склад" }] },
    "/assets/units": { items: [{ id: "u1", item_name: "Къртач", status: "in_use", location_type: "employee", location_id: "a",
      location_name: "Обект 1", holder_name: "А Тестов", pending_handover: true }] } });
  render(<AssetsUnitsPage />);
  expect(await screen.findByTestId("holder-u1")).toHaveTextContent("А Тестов");
  expect(screen.getByTestId("waiting-u1")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("edit-u1"));
  fireEvent.click(await screen.findByText(/^Запази$/));
  await waitFor(() => expect(mockPut).toHaveBeenCalled());
  const [url, body] = mockPut.mock.calls[0];
  expect(url).toBe("/assets/units/u1");
  expect(body).not.toHaveProperty("location_id");
  expect(body).not.toHaveProperty("location_type");
});

test("the car shows its km and „due soon“; a worker without cost rights sees no costs", async () => {
  mockUser = { id: "me", role: "Admin" };
  answer({ "/assets/vehicles": { items: [CAR] }, "/assets/vehicles/c1": CAR });
  mockGet.mockImplementationOnce(() => Promise.resolve({ data: { items: [CAR] } }));
  render(<AssetsVehiclesPage />);
  expect(await screen.findByTestId("oil-due_soon")).toHaveTextContent("950");
  const inner = mockGet.getMockImplementation();
  mockGet.mockImplementation((u) => (u.includes("/stats") ? Promise.reject({ response: { status: 403 } }) : inner(u)));
  fireEvent.click(screen.getByText("Бус"));
  expect(await screen.findByTestId("vehicle-km")).toHaveTextContent(/120.?450/);
  await waitFor(() => expect(mockGet.mock.calls.some(([u]) => u.includes("/stats"))).toBe(true));
  expect(screen.queryByTestId("vehicle-stats")).toBeNull();
  mockPost.mockResolvedValue({ data: { ...CAR, km: 120500 } });
  fireEvent.change(screen.getByTestId("km-input"), { target: { value: "120500" } });
  fireEvent.click(screen.getByTestId("km-save"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/vehicles/c1/km", { km: 120500 }));
});

test("a tool from a receipt is marked in the approval queue; „Вземи от боновете“ asks the server", async () => {
  answer({ "/assets/intake/pending": { items: [{ id: "d1", source: "receipt", supplier_name: "Фирма", document_no: "7",
    location_type: "employee", location_name: "Б Тестов", suggestion: { name: "Лазер" }, submitted_by_name: "Б Тестов" }] } });
  render(<AssetsIntakeReviewPage />);
  expect(await screen.findByTestId("from-receipt-d1")).toBeInTheDocument();
  expect(screen.getByText("wp11.receipts.accepts Б Тестов")).toBeInTheDocument();
  mockPost.mockResolvedValue({ data: { created: 2 } });
  fireEvent.click(screen.getByTestId("from-receipts"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/intake/sync-receipts"));
});

test("the two languages have the same keys", () => {
  const keys = (o, p = "") => Object.entries(o).flatMap(([k, v]) => (typeof v === "object" ? keys(v, `${p}${k}.`) : [p + k]));
  expect(keys(bg).sort()).toEqual(keys(en).sort());
});
