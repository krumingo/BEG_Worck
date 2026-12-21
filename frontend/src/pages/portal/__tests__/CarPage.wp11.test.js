/** RC90 FIX-11 — „Колата“ (/portal/car, Р193): who opens it, what it sends, whose money it shows. */
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom";

const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({ __esModule: true, useNavigate: () => mockNavigate,
  useLocation: () => ({ pathname: "/portal/car", search: "", state: null }) }), { virtual: true });
jest.mock("react-i18next", () => {
  const { tBg } = require("@/pages/portal/testKit");
  const own = require("@/i18n/parts/wp-11.bg.json");
  // the real Bulgarian labels; a missing key stays a key and the test does not find its text
  const t = (key, opts) => {
    const v = key.split(".").reduce((o, k) => (o ? o[k] : undefined), own);
    return typeof v === "string" ? v.replace(/\{\{(\w+)\}\}/g, (_, k) => opts?.[k] ?? "") : tBg(key, opts);
  };
  return { useTranslation: () => ({ t, i18n: { language: "bg" } }) };
});
const mockGet = jest.fn(); const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) } }));
let mockUser;
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

// jest.mock is hoisted above these imports
import { toast } from "sonner";
import CarPage from "@/pages/portal/CarPage";
import { routeExists } from "@/lib/portal/registry";
import { driverLink } from "@/pages/portal/driver/common";

const car = (id, over = {}) => ({ id, kind: "vehicle", name: `Бус ${id}`, plate: "TE0001CT", km: 120450, km_date: "2026-12-18",
  km_readings: [], holder_user_id: "me", holder_name: "Аз Тестов", oil: { state: "due_soon", remaining_km: 950, last_km: 111400, next_km: 121400 }, ...over });
const STATS = { scope: "own", month: "2026-12", km: 800, by_kind: { fuel: 72 }, total: 72, litres_per_100km: 12.5, cost_per_km: null,
  documents: [{ invoice_id: "i1", date: "2026-12-18", kind: "fuel", supplier: "Бензиностанция", inc_vat: 72 }] };
let data;
const no = (status) => Promise.reject({ response: { status, data: { detail: "не" } } });

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "me", role: "Technician" };
  data = { "/assets/vehicles/my": { items: [car("c1")] }, "/assets/custody/my-pending": { items: [] },
    "/assets/vehicles/c1": car("c1"), "/assets/vehicles/c1/stats": STATS,
    "/assets/custody/unit/c1": { holder_user_id: "me", holder_name: "Аз Тестов", can_give: true, pending: null,
      custody: { due_back_at: "2027-03-01", overdue: false } } };
  mockGet.mockImplementation((url) => { const hit = data[url.split("?")[0]]; return hit ? Promise.resolve({ data: hit }) : no(403); });
  mockPost.mockResolvedValue({ data: car("c1", { km: 120500 }) });
});
const urls = () => mockGet.mock.calls.map(([u]) => u.split("?")[0]);

test("the worker has no access and nothing is asked of the server", () => {
  mockUser = { id: "w", role: "Worker" };
  render(<CarPage />);
  expect(screen.getByTestId("portal-forbidden")).toBeInTheDocument();
  expect(mockGet).not.toHaveBeenCalled();
});

test.each(["Technician", "Driver"])("%s sees his car: km, oil, date, own receipts — and no list of the firm", async (role) => {
  mockUser = { id: "me", role };
  render(<CarPage />);
  expect(await screen.findByTestId("vehicle-km")).toHaveTextContent(/120.?450 км/);
  expect(screen.getByTestId("oil-due_soon")).toHaveTextContent("остават 950 км");
  expect(await screen.findByTestId("dates-c1")).toHaveTextContent("връща се до 2027-03-01");
  const stats = await screen.findByTestId("vehicle-stats");
  expect(stats).toHaveTextContent("Моите бонове за месеца");
  expect(within(stats).getByTestId("doc-i1")).toHaveTextContent("2026-12-18 · Гориво · Бензиностанция");
  expect(screen.getByTestId("holder-c1")).toHaveTextContent("ти");
  expect(screen.queryByTestId("all-cars")).toBeNull();
  expect(urls()).not.toContain("/assets/vehicles");
});

test("km and oil change go to the existing routes; oil without km is said, not sent", async () => {
  render(<CarPage />);
  fireEvent.click(await screen.findByTestId("oil-save"));
  expect(toast.error).toHaveBeenCalledWith("При смяна на масло впиши и километрите");
  expect(mockPost).not.toHaveBeenCalled();
  fireEvent.change(screen.getByTestId("km-input"), { target: { value: "120500" } });
  await act(async () => { fireEvent.click(screen.getByTestId("oil-save")); });
  expect(mockPost).toHaveBeenCalledWith("/assets/vehicles/c1/oil-change", { km: 120500 });
  fireEvent.change(screen.getByTestId("km-input"), { target: { value: "120600" } });
  await act(async () => { fireEvent.click(screen.getByTestId("km-save")); });
  expect(mockPost).toHaveBeenCalledWith("/assets/vehicles/c1/km", { km: 120600 });
});

test("„Бон за колата“ opens the receipt screen of WP-08 — no upload here", async () => {
  const { container } = render(<CarPage />);
  fireEvent.click(await screen.findByTestId("car-receipt"));
  expect(mockNavigate).toHaveBeenCalledWith("/portal/receipts/new", { state: { from: "/portal/car" } });
  expect(container.querySelector("input[type=file]")).toBeNull();
});

test("without a car: a waiting car (not a waiting tool) is accepted, then the screen reloads", async () => {
  data["/assets/vehicles/my"] = { items: [] };
  const rec = { unit_id: "c1", unit_name: "Бус", recipient_type: "user", custodian_name: "Аз", given_by_name: "Офис", from_name: null };
  data["/assets/custody/my-pending"] = { items: [{ ...rec, id: "h1", unit_kind: "vehicle" }, { ...rec, id: "h2", unit_id: "d1", unit_name: "Къртач", unit_kind: null }] };
  render(<CarPage />);
  expect(await screen.findByTestId("no-car")).toBeInTheDocument();
  expect(screen.queryByTestId("pending-h2")).toBeNull();
  data["/assets/vehicles/my"] = { items: [car("c1")] };
  data["/assets/custody/my-pending"] = { items: [] };
  fireEvent.click(within(screen.getByTestId("pending-h1")).getByTestId("accept"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/custody/h1/accept", {}));
  expect(await screen.findByTestId("my-car-c1")).toBeInTheDocument();
});

test("handing over sends a proposal; while it waits there is no second one", async () => {
  data["/assets/custody/targets"] = { people: [{ id: "b", name: "Б Тестов" }], warehouses: [], projects: [] };
  render(<CarPage />);
  fireEvent.click(await screen.findByTestId("give-c1"));
  expect(screen.queryByTestId("to-guest")).toBeNull();
  fireEvent.click(await screen.findByTestId("target-b"));
  mockPost.mockResolvedValue({ data: { status: "given" } });
  data["/assets/custody/unit/c1"] = { ...data["/assets/custody/unit/c1"],
    pending: { id: "h9", recipient_type: "user", custodian_name: "Б Тестов", given_by_user_id: "me", from_name: "Аз Тестов" } };
  fireEvent.click(screen.getByTestId("handover-send"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/custody/give",
    { unit_id: "c1", note: null, due_back_at: null, custodian_user_id: "b" }));
  expect(await screen.findByTestId("pending-h9")).toHaveTextContent("Дотогава отговаря: Аз Тестов");
  expect(screen.queryByTestId("give-c1")).toBeNull();
  expect(screen.queryByTestId("accept")).toBeNull();
});

test("the manager also has „Коли“; a car opens in place", async () => {
  mockUser = { id: "me", role: "SiteManager" };
  data["/assets/vehicles"] = { items: [car("c1"), car("c2", { holder_user_id: "b", holder_name: "Б Тестов", oil: { state: "overdue", remaining_km: -40 } })] };
  data["/assets/vehicles/c2"] = car("c2");
  data["/assets/custody/unit/c2"] = { holder_user_id: "b", holder_name: "Б Тестов", can_give: true, pending: null, custody: {} };
  render(<CarPage />);
  const list = await screen.findByTestId("all-cars");
  expect(list).toHaveTextContent("Коли (2)");
  expect(within(list).queryByTestId("car-c1")).toBeNull();       // his own is above
  expect(within(list).getByTestId("oil-overdue")).toHaveTextContent("просрочено с 40 км");
  fireEvent.click(screen.getByTestId("open-c2"));
  expect(await screen.findByTestId("holder-c2")).toHaveTextContent("Б Тестов");
});

test("a failed load says so and can be tried again", async () => {
  mockGet.mockImplementation(() => no(500));
  render(<CarPage />);
  expect(await screen.findByTestId("load-error")).toBeInTheDocument();
  expect(screen.queryByTestId("no-car")).toBeNull();
});

test("the address is registered, so the driver's card leads here", () => {
  expect(routeExists("/portal/car")).toBe(true);
  expect(driverLink("car")).toBe("/portal/car");
});
