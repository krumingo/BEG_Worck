/**
 * RC90 WP-02 — the other portal screens: Днес / Табло, Часове, Проекти, Карта на обекта,
 * Проверка, Хора, Статистика, „още не е готово“ and „Моят ден“ without clock and money.
 */
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const mockNavigate = jest.fn();
let mockLocation = { pathname: "/portal", search: "", state: null };
jest.mock("react-router-dom", () => ({ __esModule: true,
  useNavigate: () => mockNavigate, useLocation: () => mockLocation, useParams: () => ({ projectId: "A" }),
  useSearchParams: () => [new URLSearchParams(mockLocation.search)] }), { virtual: true });
jest.mock("react-i18next", () => { const { tBg } = require("@/pages/portal/testKit"); return { useTranslation: () => ({ t: tBg, i18n: { language: "bg" } }) }; });
const mockGet = jest.fn(); const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) } }));
let mockUser;
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/components/media", () => ({ ProjectGallery: ({ projectId }) => <div data-testid="gallery">{projectId}</div> }));

import CheckPage from "@/pages/portal/CheckPage";
import HoursPage from "@/pages/portal/HoursPage";
import NotReadyPage from "@/pages/portal/NotReadyPage";
import PeoplePage from "@/pages/portal/PeoplePage";
import SelectSitePage from "@/pages/portal/SelectSitePage";
import SiteMapPage from "@/pages/portal/SiteMapPage";
import StatsPage from "@/pages/portal/StatsPage";
import TodayPage from "@/pages/portal/TodayPage";
import MyDayPage from "@/pages/MyDayPage";
import { refuse } from "@/pages/portal/testKit";

let answers;
const as = (role, id = "u1") => { mockUser = { id, role, first_name: "Име" }; };
const tap = async (id) => { await act(async () => { fireEvent.click(screen.getByTestId(id)); }); };
const page = (items, extra = {}) => ({ items, total: items.length, total_pages: 1, ...extra });
const text = () => document.body.textContent;

beforeEach(() => {
  jest.clearAllMocks();
  mockLocation = { pathname: "/portal", search: "", state: null };
  answers = { "/assets/custody/my-pending": { items: [] }, "/my-hours-summary": { total_hours: 6, days: [{ date: "2026-12-21", total_hours: 6, lines: [{ hours: 6, status: "pending" }] }] }, "/all-reports": page([]),
    "/labor/late-pending": { items: [] }, "/dashboard/personnel-today": { personnel: [] }, "/daily-reports/project-day-status/A": { employees: [] } };
  mockGet.mockImplementation((url, cfg) => {
    const a = typeof answers[url] === "function" ? answers[url](cfg?.params || {}) : answers[url];
    if (a instanceof Error) return Promise.reject(a);
    return a ? Promise.resolve({ data: a }) : Promise.reject(new Error(`unexpected GET ${url}`));
  });
});

describe("home", () => {
  test("the worker: his hours today and his tiles; a tap keeps where he came from", async () => {
    as("Worker");
    render(<TodayPage />);
    await waitFor(() => expect(screen.getByTestId("my-day-summary").textContent).toContain("6 ч"));
    const tiles = within(screen.getByTestId("portal-tiles"));
    fireEvent.click(tiles.getByText("Отчет"));
    expect(mockNavigate).toHaveBeenCalledWith("/portal/report", { state: { from: "/portal" } });
    expect(tiles.queryByText("Екип")).toBeNull();
    expect(text()).not.toMatch(/€|заплата|пари/i);
  });
  test("tools waiting to be accepted are shown on the home screen", async () => {
    as("Worker"); answers["/assets/custody/my-pending"] = { items: [{ id: 1 }, { id: 2 }] };
    render(<TodayPage />);
    fireEvent.click(await screen.findByText("Чака да приемеш инструменти: 2"));
    expect(mockNavigate).toHaveBeenCalledWith("/tech/tools", { state: { from: "/portal" } });
  });
  test("„Прието“ of a handover works on the home screen itself (WP-11)", async () => {
    as("Technician"); answers["/assets/custody/my-pending"] = { items: [{ id: "c1", unit_name: "Къртач", given_by_name: "Човек 1" }] };
    mockPost.mockResolvedValue({ data: {} });
    render(<TodayPage />);
    await screen.findByTestId("pending-c1");
    await tap("accept");
    expect(mockPost).toHaveBeenCalledWith("/assets/custody/c1/accept", {});
  });
  test("„Проблем“: a new alarm is counted and opens the alarms; without one the card reports a problem", async () => {
    as("SiteManager"); answers["/alarms/count"] = { total: 2 };
    const { unmount } = render(<TodayPage />);
    expect((await screen.findByTestId("tile-portal-problem-badge")).textContent).toBe("2");
    fireEvent.click(screen.getByTestId("tile-portal-problem"));
    expect(mockNavigate).toHaveBeenLastCalledWith("/alarms", { state: { from: "/portal" } });
    unmount(); answers["/alarms/count"] = { total: 0 };
    render(<TodayPage />);
    fireEvent.click(await screen.findByTestId("tile-portal-problem"));
    expect(mockNavigate).toHaveBeenLastCalledWith("/portal/problem", { state: { from: "/portal" } });
  });
  test("the manager has the board with „Проверка“", async () => {
    as("Owner");
    render(<TodayPage />);
    expect(await screen.findByText("Табло")).toBeTruthy();
    expect(within(screen.getByTestId("portal-tiles")).getByText("Проверка")).toBeTruthy();
  });
});

describe("object card (Р184)", () => {
  const card = { name: "Обект А", address_text: "ул. Тестова 1", access_notes: "вход отзад", location: { lat: 42.5, lng: 23.25 }, navigation_url: "https://maps.example/x" };
  test("the worker: address, coordinates and 📍, no contact and no team", async () => {
    as("Worker"); answers["/projects/A/site-card"] = { ...card, contact_hidden: true };
    render(<SiteMapPage />);
    expect((await screen.findByTestId("site-navigate")).getAttribute("href")).toBe("https://maps.example/x");
    expect(screen.getByTestId("site-coords").textContent).toBe("42.50000, 23.25000");
    expect(screen.getByTestId("site-access").textContent).toBe("вход отзад");
    expect(screen.queryByTestId("site-contact")).toBeNull();
    expect(screen.queryByTestId("site-team")).toBeNull();
    expect(mockGet.mock.calls.map((c) => c[0])).toEqual(["/projects/A/site-card"]);
    await tap("site-problem");
    expect(mockNavigate.mock.calls.pop()[0]).toBe("/portal/problem?project_id=A");
    await tap("site-report");
    expect(mockNavigate.mock.calls[0][0]).toBe("/portal/report?project_id=A");
  });
  test("the technician also has the contact with „Обади се“ and today's people", async () => {
    as("Technician"); answers["/projects/A/site-card"] = { ...card, contact_hidden: false, contact: { name: "Лице Т", phone: "000", tel_url: "tel:000", source: "contact" } };
    answers["/daily-reports/project-day-status/A"] = { employees: [{ employee_id: "w1", first_name: "Първи", last_name: "", hours_on_project: 8 }, { employee_id: "w2", first_name: "Втори", hours_on_project: 0 }] };
    render(<SiteMapPage />);
    expect((await screen.findByTestId("site-call")).getAttribute("href")).toBe("tel:000");
    expect(screen.getByTestId("site-people").textContent).toContain("Първи");
    expect(screen.getByTestId("site-people").textContent).not.toContain("Втори");
    expect(screen.getByTestId("site-team")).toBeTruthy();
  });
  test("„Проекти“: a tap opens the card; no objects is said plainly", async () => {
    as("Worker"); answers["/technician/my-sites"] = { sites: [{ project_id: "A", name: "Обект А" }] };
    const { unmount } = render(<SelectSitePage />);
    fireEvent.click(await screen.findByTestId("site-A"));
    expect(mockNavigate.mock.calls[0][0]).toBe("/portal/projects/A");
    unmount();
    answers["/technician/my-sites"] = { sites: [] };
    render(<SelectSitePage />);
    expect(await screen.findByTestId("no-sites")).toBeTruthy();
  });
});

describe("„Проверка“", () => {
  const line = (id, w, date, hours) => ({ id, worker_id: w, worker_name: `Човек ${w}`, date, hours, smr_type: "Мазилка", site_name: "Обект А", status: "SUBMITTED" });
  const queue = [line("n1", "1", "2026-12-20", 8), line("n2", "2", "2026-12-20", 6), line("o1", "3", "2026-12-20", 9)];
  test("over 8 h first; ✓ approves every line of the person", async () => {
    as("Owner"); answers["/all-reports"] = page(queue);
    render(<CheckPage />);
    const cards = (await screen.findAllByTestId(/^approve-3/));
    expect(document.querySelectorAll("[data-testid^='check-3'],[data-testid^='check-1']")[0].textContent).toContain("Човек 3");
    mockPost.mockResolvedValue({ data: {} });
    await act(async () => { fireEvent.click(cards[0]); });
    expect(mockPost.mock.calls).toEqual([["/daily-reports/o1/approve", {}]]);
  });
  test("„Одобри всички до 8 ч“ leaves the ones over 8 h", async () => {
    as("Admin"); answers["/all-reports"] = page(queue); mockPost.mockResolvedValue({ data: {} });
    render(<CheckPage />);
    fireEvent.click(await screen.findByTestId("approve-normal"));
    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(2));
    expect(mockPost.mock.calls.map((c) => c[0]).sort()).toEqual(["/daily-reports/n1/approve", "/daily-reports/n2/approve"]);
  });
  test("the reviewer sees risky work without a photo and why there was work on a paused object", async () => {
    as("Owner"); answers["/all-reports"] = page([{ ...queue[0], photo_missing: true, project_paused: true, pause_reason: "авария" }]);
    render(<CheckPage />);
    expect((await screen.findByTestId("no-photo-pill")).textContent).toBe("без снимка");
    expect(screen.getByTestId("paused-pill").textContent).toBe("временно спрян: авария");
  });
  test("↩ needs a reason and sends it", async () => {
    as("Owner"); answers["/all-reports"] = page([queue[0]]); mockPost.mockResolvedValue({ data: {} });
    render(<CheckPage />);
    fireEvent.click(await screen.findByTestId(/^return-/));
    expect((await screen.findByTestId("reason-confirm")).disabled).toBe(true);
    fireEvent.change(screen.getByTestId("reason-input"), { target: { value: "грешен обект" } });
    await tap("reason-confirm");
    expect(mockPost.mock.calls[0]).toEqual(["/daily-reports/n1/reject", { reason: "грешен обект" }]);
  });
  test("back names the manager's own home", async () => {
    as("Owner");
    render(<CheckPage />);
    await screen.findByTestId("check-empty");
    expect(screen.getByTestId("portal-back").textContent).toBe("Назад — към Табло");
  });
  test("own record: four eyes is explained with the person's name", async () => {
    as("Admin"); answers["/all-reports"] = page([queue[0]]);
    mockPost.mockRejectedValue(refuse(403, { error_code: "FOUR_EYES", message: "x" }));
    render(<CheckPage />);
    fireEvent.click(await screen.findByTestId(/^approve-1/));
    expect((await screen.findByTestId("check-failed")).textContent).toContain("Човек 1 · Мазилка: този отчет е въведен от теб");
  });
  test("the accountant sees only the late ones and accepts with a reason", async () => {
    as("Accountant"); mockPost.mockResolvedValue({ data: {} });
    answers["/labor/late-pending"] = { items: [{ id: "L1", worker_id: "1", worker_name: "Човек 1", date: "2026-12-19", hours: 8, status: "LatePending", late_reason: "нямаше обхват" }] };
    render(<CheckPage />);
    expect((await screen.findByTestId("check-late")).textContent).toContain("нямаше обхват");
    await tap("late-yes-L1");
    fireEvent.change(await screen.findByTestId("reason-input"), { target: { value: "потвърдено" } });
    await tap("reason-confirm");
    expect(mockPost.mock.calls[0]).toEqual(["/labor/lines/L1/confirm-late", { reason: "потвърдено" }]);
    expect(mockGet.mock.calls.filter((c) => c[0] === "/all-reports" && c[1].params.report_status === "Submitted")).toHaveLength(0);
  });
  test.each(["Worker", "Technician", "Driver"])("%s cannot open it", async (role) => {
    as(role);
    render(<CheckPage />);
    expect(await screen.findByTestId("portal-forbidden")).toBeTruthy();
    expect(screen.queryByTestId("check-empty")).toBeNull();
  });
  test("a failed load says so and offers another try", async () => {
    as("Owner"); answers["/all-reports"] = new Error("down");
    render(<CheckPage />);
    expect(await screen.findByTestId("load-error")).toBeTruthy();
    expect(screen.queryByTestId("check-empty")).toBeNull();
  });
});

test("„Хора“: from the reports, no location and no start time (Р189)", async () => {
  as("Owner");
  answers["/dashboard/personnel-today"] = { personnel: [
    { id: "1", name: "Човек 1", first_name: "Човек", last_name: "1", has_report: true, hours: 8, site_id: "A", site_name: "Обект А", day_status: "working" },
    { id: "2", first_name: "Човек", last_name: "2", has_report: false, day_status: "working" }] };
  render(<PeoplePage />);
  expect((await screen.findByTestId("people-site-A")).textContent).toContain("8 ч");
  expect(screen.getByTestId("people-noReport").textContent).toContain("Човек 2");
  expect(screen.getByTestId("count-reported").textContent).toContain("1");
});

test("„Статистика“: hours per object, no amounts even when the server sends them", async () => {
  as("Owner");
  answers["/all-reports"] = page([{ id: 1, worker_id: "1", project_id: "A", site_name: "Обект А", hours: 8, status: "APPROVED", labor_value: 777 }, { id: 2, worker_id: "2", project_id: "A", hours: 4, status: "SUBMITTED" }]);
  render(<StatsPage />);
  expect((await screen.findByTestId("stats-site-A")).textContent).toContain("12 ч");
  expect(screen.getByTestId("stat-waiting").textContent).toContain("4 ч");
  expect(text()).not.toMatch(/777|€/);
  await tap("stats-month");
  expect(mockGet.mock.calls.at(-1)[1].params.date_from).toMatch(/-01$/);
});

test("„Часове“: approved, waiting, per day — hours only", async () => {
  as("Worker");
  answers["/my-hours-summary"] = { total_hours: 14, approved_hours: 8, pending_hours: 6, rejected_hours: 0, days_worked: 2,
    days: [{ date: "2026-12-20", total_hours: 8, lines: [{ project_name: "Обект А", smr_type: "Мазилка", hours: 8, status: "approved", labor_cost: 555 }] }] };
  render(<HoursPage />);
  expect((await screen.findByTestId("hours-total")).textContent).toBe("14 ч");
  expect(text()).toContain("Проверени 8 ч"); expect(text()).toContain("Чакат 6 ч");
  expect(text()).not.toMatch(/555|€/);
});

test("„Часове“ from the notice of a refused report opens the week of that day (RC90 fix-14)", async () => {
  as("Worker"); mockLocation = { pathname: "/portal/hours", search: "?date=2026-11-11" };
  answers["/my-hours-summary"] = { total_hours: 8, days_worked: 1, days: [
    { date: "2026-11-11", total_hours: 8, lines: [{ project_name: "Обект А", smr_type: "Мазилка", hours: 8, status: "rejected" }] },
    { date: "2026-11-12", total_hours: 0, lines: [] }] };
  render(<HoursPage />);
  expect((await screen.findByTestId("day-2026-11-11")).className).toContain("border-primary");
  expect(screen.getByTestId("day-2026-11-12").className).not.toContain("border-primary");
  expect(mockGet.mock.calls.at(-1)[1].params).toMatchObject({ date_from: "2026-11-09", date_to: "2026-11-15" });
});

test("an address whose package is missing says so and leads back", () => {
  as("Worker"); mockLocation = { pathname: "/portal/problem", search: "", state: { from: "/portal" } };
  render(<NotReadyPage />);
  expect(screen.getByTestId("portal-not-ready").textContent).toContain("Още не е готово");
  expect(screen.getByTestId("portal-back").textContent).toContain("Назад — към Днес");
});

test("„Моят ден“: no clock, no work-session call, no amounts; the report opens the portal (Р101, BOT5-02)", async () => {
  as("Worker");
  answers["/attendance/my-today"] = { date: "2026-12-21", entry: null, projects: [] };
  render(<MyDayPage />);
  expect((await screen.findByTestId("clock-removed-note")).textContent).toBe("Трудът се въвежда в дневния отчет");
  expect(mockGet.mock.calls.map((c) => c[0]).filter((u) => /work-sessions|work-reports/.test(u))).toEqual([]);
  expect(text()).not.toMatch(/€|Чекиране|Начало на работа/);
  await tap("fill-report-button");
  expect(mockNavigate).toHaveBeenCalledWith("/portal/report");
});
