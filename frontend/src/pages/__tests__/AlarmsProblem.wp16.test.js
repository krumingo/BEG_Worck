/**
 * RC90 WP-16 screens (FLOW-026): alarms (ignore needs a reason), the rules, the bell and the
 * notifications open the record, the briefing, „⚠️ Проблем“ from the phone and what stays on it.
 * The server decides (backend/tests/test_wp16_01_alarms_notifications.py).
 */
import React from "react";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";

const mockNavigate = jest.fn();
let mockSearch = "";
let mockRole = "Owner";
jest.mock("react-router-dom", () => ({ __esModule: true, useNavigate: () => mockNavigate,
  useLocation: () => ({ pathname: "/portal/problem", search: "", state: null }),
  useSearchParams: () => [new URLSearchParams(mockSearch), jest.fn()] }), { virtual: true });
jest.mock("react-i18next", () => {
  const { tBg } = require("@/pages/portal/testKit");
  const t = (key, opts) => {
    const out = tBg(key, opts);
    return out === key && opts && typeof opts === "object" && opts.defaultValue ? opts.defaultValue : out;
  };
  const value = { t, i18n: { language: "bg" } };
  return { __esModule: true, useTranslation: () => value };
});
const mockApi = { get: jest.fn(), post: jest.fn(), put: jest.fn() };
jest.mock("@/lib/api", () => ({ __esModule: true, default: {
  get: (...a) => mockApi.get(...a), post: (...a) => mockApi.post(...a), put: (...a) => mockApi.put(...a) } }));
jest.mock("@/contexts/AuthContext", () => ({ __esModule: true, useAuth: () => ({ user: { id: "u-1", role: mockRole } }) }));
let mockQueueOn = false;
const mockSendOrQueue = jest.fn();
jest.mock("@/lib/offline", () => ({ __esModule: true,
  sendOrQueue: (...a) => mockSendOrQueue(...a), isConnectivityError: (e) => !!e && !e.response,
  offlineQueue: { isEnabled: () => mockQueueOn } }));

/* eslint-disable import/first */
import AlarmsDashboardPage from "@/pages/AlarmsDashboardPage";
import AlarmRulesPage, { ruleBody } from "@/pages/AlarmRulesPage";
import NotificationsPage from "@/pages/NotificationsPage";
import NotificationBell from "@/components/NotificationBell";
import MorningBriefingPanel from "@/components/MorningBriefingPanel";
import ProblemPage from "@/pages/portal/problem/ProblemPage";
import { LEVELS, notificationTarget } from "@/lib/alarms";
import { tilesFor } from "@/lib/portal/registry";
import { refuse } from "@/pages/portal/testKit";
import bg from "@/i18n/parts/wp-16.bg.json";
import en from "@/i18n/parts/wp-16.en.json";
/* eslint-enable import/first */

let answers;
beforeEach(() => {
  mockSearch = "";
  mockRole = "Owner";
  mockQueueOn = false;
  mockNavigate.mockReset();
  localStorage.clear();
  answers = {};
  mockApi.get.mockReset().mockImplementation((url) => {
    const hit = Object.keys(answers).sort((a, b) => b.length - a.length).find((k) => url.startsWith(k));
    if (!hit) return Promise.reject(refuse(404, "Alarm not found"));
    return answers[hit] instanceof Error ? Promise.reject(answers[hit]) : Promise.resolve({ data: answers[hit] });
  });
  mockApi.post.mockReset().mockResolvedValue({ data: {} });
  mockApi.put.mockReset().mockResolvedValue({ data: {} });
  mockSendOrQueue.mockReset().mockImplementation(async ({ send }) => ({ queued: false, response: await send() }));
  global.URL.createObjectURL = jest.fn(() => "blob:x");
  global.URL.revokeObjectURL = jest.fn();
  window.scrollTo = jest.fn();
});

const alarm = (over = {}) => ({ id: "a1", type: "delivery_unaccepted", rule_name: "Доставка неприета", severity: "problem",
  status: "active", message: "Обект Едно: доставка К-1 чака приемане", site_id: "p1", site_name: "Обект Едно",
  triggered_at: "2026-12-20T08:00:00+00:00", link: "/portal/delivery", can_act: true, can_ignore: true, can_reopen: true,
  assignee_id: "u-2", assignee_name: "Мария Тест", due_at: "2026-12-21T08:00:00+00:00", ...over });
const offline = () => new Error("Network Error");

test("both languages have the same keys and every key of the screens exists", () => {
  const keys = (o, p = "") => Object.entries(o).flatMap(([k, v]) => (typeof v === "object" ? keys(v, `${p}${k}.`) : [p + k]));
  expect(keys(en)).toEqual(keys(bg));
  const fs = require("fs");
  const path = require("path");
  const src = (f) => fs.readFileSync(path.join(__dirname, "../..", f), "utf8");
  const used = ["pages/AlarmsDashboardPage.js", "pages/AlarmRulesPage.js", "pages/NotificationsPage.js", "components/NotificationBell.js",
    "components/MorningBriefingPanel.js", "components/alarms/AlarmCard.js", "pages/portal/problem/ProblemPage.js"]
    .flatMap((f) => [...src(f).matchAll(/["'](wp16\.[A-Za-z0-9_.]+[A-Za-z0-9])["']/g)].map((m) => m[1]));
  expect(used.length).toBeGreaterThan(40);
  expect(used.filter((k) => !keys(bg).includes(k))).toEqual([]);
});

describe("/alarms", () => {
  const list = (items) => { answers["/alarms"] = { items, total: items.length }; answers["/alarms/count"] = { problem: 1, blocking: 2, total: 3 }; };

  test("five levels, and ignoring is impossible without a reason", async () => {
    list([alarm()]);
    render(<AlarmsDashboardPage />);
    await screen.findByTestId("alarm-row-a1");
    for (const l of LEVELS) expect(screen.getByTestId(`count-${l}`)).toBeInTheDocument();
    expect(screen.getByTestId("count-blocking")).toHaveTextContent("2");
    expect(mockApi.get).toHaveBeenCalledWith("/alarms", { params: { status: "open", page_size: 50 } });
    fireEvent.click(screen.getByTestId("ignore-a1"));
    expect(screen.getByTestId("step-send")).toBeDisabled();
    fireEvent.change(screen.getByTestId("step-text"), { target: { value: "  а " } });
    expect(screen.getByTestId("step-send")).toBeDisabled();
    fireEvent.change(screen.getByTestId("step-text"), { target: { value: " Броим утре " } });
    fireEvent.click(screen.getByTestId("step-send"));
    await waitFor(() => expect(mockApi.put).toHaveBeenCalledWith("/alarms/a1/ignore", { reason: "Броим утре" }));
    expect(await screen.findByTestId("alarms-message")).toHaveTextContent("игнорирана");
  });

  test("who answers, the term and the overdue sign; the two filters", async () => {
    list([alarm({ overdue: true }), alarm({ id: "a2", assignee_id: null, assignee_name: null, due_at: null })]);
    answers["/alarms/count"].overdue = 1;
    render(<AlarmsDashboardPage />);
    expect(await screen.findByTestId("answers-a1")).toHaveTextContent(/Отговаря: Мария Тест · срок 21\.12/);
    expect(screen.getByTestId("overdue-a1")).toHaveTextContent("Просрочена");
    expect(screen.getByTestId("answers-a2")).toHaveTextContent("Няма отговорник");   // an old alarm
    expect(screen.queryByTestId("overdue-a2")).toBeNull();
    expect(screen.getByTestId("only-overdue")).toHaveTextContent("Просрочени: 1");
    fireEvent.click(screen.getByTestId("only-overdue"));
    await waitFor(() => expect(mockApi.get).toHaveBeenCalledWith("/alarms", { params: { status: "open", page_size: 50, overdue: true } }));
    fireEvent.click(screen.getByTestId("only-me"));
    await waitFor(() => expect(mockApi.get).toHaveBeenCalledWith("/alarms", { params: { status: "open", page_size: 50, assigned: "me" } }));
    fireEvent.click(screen.getByTestId("only-overdue"));
    fireEvent.click(screen.getByTestId("status-resolved"));                          // a solved one is not overdue
    await waitFor(() => expect(mockApi.get).toHaveBeenCalledWith("/alarms", { params: { status: "resolved", page_size: 50 } }));
  });

  test("the answerable person solves but does not ignore; a blocking alarm says why", async () => {
    list([alarm({ can_ignore: false, can_reopen: false }), alarm({ id: "a2", severity: "blocking", can_ignore: false })]);
    render(<AlarmsDashboardPage />);
    expect(await screen.findByTestId("resolve-a1")).toBeInTheDocument();
    for (const id of ["ignore-a1", "assign-a1", "ignore-a2", "blocking-a1"]) expect(screen.queryByTestId(id)).toBeNull();
    expect(screen.getByTestId("blocking-a2")).toHaveTextContent("не се игнорира");
  });

  test("another answerable person is chosen from the active people", async () => {
    list([alarm({ can_assign: true })]);
    answers["/users"] = [{ id: "u-2", first_name: "Мария", last_name: "Тест", role: "SiteManager" },
      { id: "u-3", first_name: "Боян", last_name: "Тест", role: "Technician" }, { id: "u-4", first_name: "Бивш", role: "Worker", is_active: false }];
    render(<AlarmsDashboardPage />);
    fireEvent.click(await screen.findByTestId("assign-a1"));
    const pick = await screen.findByTestId("assign-who");
    await waitFor(() => expect(within(pick).getAllByRole("option").map((o) => o.value)).toEqual(["", "u-3", "u-2"]));
    expect(screen.getByTestId("assign-send")).toBeDisabled();                        // the same person
    fireEvent.change(pick, { target: { value: "u-3" } });
    mockApi.put.mockRejectedValueOnce(refuse(422, { error_code: "ALARM_ASSIGNEE_MONEY", message: "Само на офиса." }));
    fireEvent.click(screen.getByTestId("assign-send"));
    expect(await screen.findByTestId("assign-error")).toHaveTextContent("Само на офиса.");
    fireEvent.click(screen.getByTestId("assign-send"));
    await waitFor(() => expect(mockApi.put).toHaveBeenLastCalledWith("/alarms/a1/assignee", { user_id: "u-3" }));
    expect(await screen.findByTestId("alarms-message")).toHaveTextContent("Отговорникът е сменен");
  });

  test("a refused step stays open with the server's words", async () => {
    list([alarm()]);
    mockApi.put.mockRejectedValue(refuse(409, { error_code: "ALARM_CHANGED", message: "Променена от друг." }));
    render(<AlarmsDashboardPage />);
    fireEvent.click(await screen.findByTestId("resolve-a1"));
    fireEvent.click(screen.getByTestId("step-send"));
    expect(await screen.findByTestId("step-error")).toHaveTextContent("Променена от друг.");
  });

  test("no buttons without the right, reopen on a closed one, the record opens", async () => {
    list([alarm({ can_act: false, can_ignore: false, can_reopen: false }), alarm({ id: "a2", status: "ignored", ignore_reason: "Няма нужда" })]);
    render(<AlarmsDashboardPage />);
    const row = await screen.findByTestId("alarm-row-a1");
    expect(within(row).queryByTestId("ack-a1")).toBeNull();
    expect(within(row).queryByTestId("ignore-a1")).toBeNull();
    fireEvent.click(within(row).getByTestId("open-a1"));
    expect(mockNavigate).toHaveBeenCalledWith("/portal/delivery");
    expect(screen.getByTestId("alarm-row-a2")).toHaveTextContent("Няма нужда");
    expect(screen.getByTestId("reopen-a2")).toBeInTheDocument();
  });

  test("?alarm= shows that one, or says it is not there; a failed load is not „няма аларми“", async () => {
    mockSearch = "alarm=a9";
    answers["/alarms"] = offline();
    answers["/alarms/a9"] = alarm({ id: "a9", message: "Точно тази" });
    const { unmount } = render(<AlarmsDashboardPage />);
    expect(await screen.findByTestId("alarm-wanted")).toHaveTextContent("Точно тази");
    expect(await screen.findByTestId("alarms-error")).toHaveTextContent("Няма връзка");
    expect(screen.queryByTestId("alarms-empty")).toBeNull();
    unmount();
    list([]);
    answers["/alarms/a9"] = refuse(404, "Alarm not found");
    render(<AlarmsDashboardPage />);
    expect(await screen.findByTestId("alarm-missing")).toBeInTheDocument();
  });

  test("the rules button is only for Owner and Admin", async () => {
    list([]);
    mockRole = "SiteManager";
    render(<AlarmsDashboardPage />);
    await screen.findByTestId("alarms-empty");
    expect(screen.queryByTestId("rules-btn")).toBeNull();
    expect(screen.queryByTestId("evaluate-btn")).toBeNull();
  });
});

describe("/alarms/rules", () => {
  const rule = (over = {}) => ({ id: "r-oil", type: "oil", name: "Смяна на масло", severity: "warning", is_active: true,
    notify_roles: ["Owner"], assign_to: "Owner", due_hours: null, condition: { metric: "km_to_oil", operator: "<", threshold: 1000 }, ...over });
  beforeEach(() => {
    answers["/alarm-rules"] = { items: [rule(), rule({ id: "r-p", type: "field_problem", name: "Проблем от обекта", condition: {} }),
      rule({ id: "r-c", type: "cash_negative", name: "Каса на минус", condition: {} })],
      levels: [], roles: ["Owner", "Admin", "SiteManager"], assign_roles: ["SiteManager", "Owner", "Admin"],
      due_by_level: { info: 168, warning: 72, problem: 24, critical: 8, blocking: 4 }, limits: { oil: [0, 1000], field_problem: null } };
  });

  test("threshold, level and who gets it are saved; out of range is told before sending", async () => {
    mockApi.put.mockResolvedValue({ data: rule({ severity: "problem", condition: { metric: "km_to_oil", threshold: 800 } }) });
    render(<AlarmRulesPage />);
    fireEvent.click(await screen.findByTestId("rule-edit-oil"));
    fireEvent.change(screen.getByTestId("rule-threshold"), { target: { value: "5000" } });
    fireEvent.click(screen.getByTestId("rule-save"));
    expect(screen.getByTestId("rule-error")).toHaveTextContent("от 0 до 1000");
    expect(mockApi.put).not.toHaveBeenCalled();
    fireEvent.change(screen.getByTestId("rule-threshold"), { target: { value: "800" } });
    fireEvent.click(screen.getByTestId("rule-level-problem"));
    fireEvent.click(screen.getByTestId("rule-role-Admin"));
    expect(screen.getByTestId("rule-due")).toHaveAttribute("placeholder", "24");       // by the chosen level
    fireEvent.change(screen.getByTestId("rule-due"), { target: { value: "2 дни" } });
    fireEvent.click(screen.getByTestId("rule-save"));
    expect(screen.getByTestId("rule-error")).toHaveTextContent("цяло число");
    fireEvent.change(screen.getByTestId("rule-due"), { target: { value: "48" } });
    fireEvent.change(screen.getByTestId("rule-assign"), { target: { value: "Admin" } });
    fireEvent.click(screen.getByTestId("rule-save"));
    await waitFor(() => expect(mockApi.put).toHaveBeenCalledWith("/alarm-rules/r-oil",
      { severity: "problem", notify_roles: ["Owner", "Admin"], assign_to: "Admin", due_hours: 48, condition: { threshold: 800 } }));
    expect(await screen.findByTestId("rules-message")).toHaveTextContent("запазено");
    expect(screen.getByTestId("rule-oil")).toHaveTextContent("под 800 км");
  });

  test("a rule is switched off; the field problem has no switch", async () => {
    mockApi.put.mockResolvedValue({ data: rule({ is_active: false }) });
    render(<AlarmRulesPage />);
    expect(await screen.findByTestId("rule-answers-oil")).toHaveTextContent("Отговаря: Собственик, срок 72 ч.");
    fireEvent.click(await screen.findByTestId("rule-toggle-oil"));
    await waitFor(() => expect(mockApi.put).toHaveBeenCalledWith("/alarm-rules/r-oil/toggle"));
    expect(await screen.findByTestId("rules-message")).toHaveTextContent("изключено");
    expect(screen.queryByTestId("rule-toggle-field_problem")).toBeNull();
    expect(screen.getByTestId("rule-always")).toBeInTheDocument();
    // Р206: „каса на минус“ has no threshold, only level, who gets it, who answers and the term
    expect(screen.getByTestId("rule-cash_negative")).toHaveTextContent("Салдото на каса е под нула");
    fireEvent.click(screen.getByTestId("rule-edit-cash_negative"));
    expect(screen.queryByTestId("rule-threshold")).toBeNull();
  });

  test("ruleBody", () => {
    const f = { severity: "info", roles: [], assign: "Owner", due: "", threshold: "1,5" };
    expect(ruleBody(f, [0, 2]).body.condition).toEqual({ threshold: 1.5 });
    expect(ruleBody({ ...f, threshold: "" }, [0, 2])).toEqual({ problem: "number" });
    expect(ruleBody({ ...f, threshold: null }, null)).toEqual({ body: { severity: "info", notify_roles: [], assign_to: "Owner", due_hours: 0 } });
    expect(ruleBody({ ...f, due: "2.5" }, null)).toEqual({ problem: "dueNumber" });
    expect(ruleBody({ ...f, due: "2161" }, null)).toEqual({ problem: "dueRange" });
  });
});

describe("notifications", () => {
  test("where each kind leads", () => {
    const to = (type, data, role = "Owner") => notificationTarget({ type, data }, role);
    expect(to("alarm", { link: "/assets/vehicles" })).toBe("/assets/vehicles");
    expect(to("alarm", { alarm_id: "a 1" })).toBe("/alarms?alarm=a%201");
    expect(to("alarm", { alarm_id: "a1" }, "Worker")).toBe("/portal/problem?alarm=a1");
    expect(to("alarm", { link: "//evil.example", alarm_id: "a1" })).toBe("/alarms?alarm=a1");
    expect(to("alarm", { link: "https://evil.example", alarm_id: "a1" })).toBe("/alarms?alarm=a1");
    expect(to("delivery_to_accept", { link: "/deliveries/t1" }, "Technician")).toBe("/portal/delivery");
    expect(to("delivery_to_accept", { link: "/deliveries/t1", trip_id: "t 1", project_id: "p1" }, "Technician")).toBe("/portal/delivery?trip=t%201&project=p1");
    expect(to("dq_issue_assigned", { link: "/data-quality" })).toBe("/data-quality");
    expect(to("material_receipt_needs_invoice", {})).toBe("/material-matching");
    expect(to("MissingAttendance", {})).toBe("/my-day");
    expect(to("MissingWorkReport", { project_id: "p1" })).toBe("/work-reports/new?projectId=p1");
    expect(to("MissingWorkReport", { project_id: "p1" }, "Worker")).toBe("/portal/report?project_id=p1");
    expect(to("project_reopen_request", { project_id: "p1" })).toBe("/projects/p1");
    expect(to("something", {}, "Worker")).toBeNull();
  });

  const note = (over = {}) => ({ id: "n1", type: "alarm", title: "Доставка неприета", message: "К-1", is_read: false,
    data: { link: "/portal/delivery", severity: "problem" }, created_at: "2026-12-20T08:00:00+00:00", ...over });

  test("the bell opens the record and marks it read; the office also sees the alarms by level", async () => {
    answers["/notifications/my"] = { notifications: [note(), note({ id: "n2", is_read: true })], unread_count: 1 };
    answers["/alarms/count"] = { critical: 1, warning: 2, total: 3 };
    render(<NotificationBell />);
    expect(await screen.findByTestId("notification-badge")).toHaveTextContent("1");
    fireEvent.click(screen.getByTestId("notification-bell"));
    expect(await screen.findByTestId("bell-count-critical")).toHaveTextContent("1");
    expect(screen.queryByTestId("bell-note-n2")).toBeNull();
    fireEvent.click(screen.getByTestId("bell-note-n1"));
    expect(mockApi.post).toHaveBeenCalledWith("/notifications/n1/read");
    expect(mockNavigate).toHaveBeenCalledWith("/portal/delivery");
  });

  test("a field role has no alarm entry in the bell and asks nothing about alarms", async () => {
    mockRole = "Worker";
    answers["/notifications/my"] = { notifications: [], unread_count: 0 };
    render(<NotificationBell />);
    fireEvent.click(screen.getByTestId("notification-bell"));
    await waitFor(() => expect(screen.getByTestId("alarm-dropdown")).toHaveTextContent("Няма непрочетени"));
    expect(screen.queryByTestId("bell-alarms")).toBeNull();
    expect(mockApi.get.mock.calls.every(([u]) => u.startsWith("/notifications"))).toBe(true);
  });

  test("the page opens the record; a failed load says so", async () => {
    answers["/notifications/my"] = { notifications: [note()], unread_count: 1 };
    const { unmount } = render(<NotificationsPage />);
    fireEvent.click(await screen.findByTestId("open-n1"));
    expect(mockApi.post).toHaveBeenCalledWith("/notifications/n1/read");
    expect(mockNavigate).toHaveBeenCalledWith("/portal/delivery");
    unmount();
    answers["/notifications/my"] = offline();
    render(<NotificationsPage />);
    expect(await screen.findByTestId("notifications-error")).toHaveTextContent("Няма връзка");
  });
});

test("the morning briefing lists the open alarms and opens each", async () => {
  answers["/morning-briefing"] = { headline: "1 отворен проблем", summary: {}, top_risks: [], payments: [], missing_reports: [],
    open_alarms: { open_count: 1, new_count: 1, overdue_count: 1, by_level: { problem: 1 }, items: [alarm({ overdue: true })] } };
  render(<MorningBriefingPanel />);
  expect(await screen.findByTestId("briefing-levels")).toHaveTextContent("1 Проблем");
  expect(screen.getByTestId("briefing-overdue")).toHaveTextContent("Просрочени: 1");
  expect(screen.getByTestId("overdue-a1")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("briefing-alarm-a1"));
  expect(mockNavigate).toHaveBeenCalledWith("/alarms?alarm=a1");
});

describe("„⚠️ Проблем“", () => {
  const SITES = [{ id: "p1", name: "Обект Едно", code: "P-1" }, { id: "p2", name: "Обект Две", code: "P-2" }];
  const photo = () => new File([new Uint8Array([1, 2, 3])], "a.jpg", { type: "image/jpeg" });
  beforeEach(() => {
    mockRole = "Worker";
    answers["/field-problems/sites"] = { items: SITES };
    answers["/alarms"] = { items: [], total: 0 };
    mockApi.post.mockImplementation((url) => Promise.resolve({ data: url === "/media/upload" ? { id: "f1", url: "/api/media/file/f1" } : { id: "a1" } }));
  });
  const write = (text) => fireEvent.change(screen.getByTestId("problem-text"), { target: { value: text } });
  const problems = () => mockApi.post.mock.calls.filter(([u]) => u === "/field-problems");

  test("the tile is there for the field and the manager, not for the office and the viewer", () => {
    for (const r of ["Worker", "Technician", "Driver", "SiteManager", "Admin", "Owner"]) expect(tilesFor(r).map((x) => x.to)).toContain("/portal/problem");
    for (const r of ["Accountant", "Viewer"]) expect(tilesFor(r).map((x) => x.to)).not.toContain("/portal/problem");
  });

  test("object, photo and text go with a key; the draft is gone after that", async () => {
    render(<ProblemPage />);
    await screen.findByTestId("problem-form");
    fireEvent.click(screen.getByTestId("problem-send"));
    expect(screen.getByTestId("problem-notice")).toHaveTextContent("Избери обект");
    fireEvent.click(screen.getByTestId("problem-site"));
    fireEvent.click(screen.getByTestId("problem-site-p2"));
    fireEvent.click(screen.getByTestId("problem-send"));
    expect(screen.getByTestId("problem-notice")).toHaveTextContent("Напиши");
    write(" Тече вода ");
    fireEvent.change(screen.getByTestId("problem-file"), { target: { files: [photo()] } });
    fireEvent.click(screen.getByTestId("problem-send"));
    expect(await screen.findByTestId("problem-sent")).toBeInTheDocument();
    const [, body, cfg] = problems()[0];
    expect(body).toEqual({ project_id: "p2", text: "Тече вода", file_ids: ["f1"] });
    expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
    expect(localStorage.length).toBe(0);
  });

  test("a lost answer keeps the text, the photo and the key through a reload", async () => {
    answers["/field-problems/sites"] = { items: [SITES[0]] };
    let lost = true;
    mockApi.post.mockImplementation((url) => {
      if (url === "/media/upload") return Promise.resolve({ data: { id: "f1" } });
      return lost ? Promise.reject(offline()) : Promise.resolve({ data: { id: "a1" } });
    });
    const { unmount } = render(<ProblemPage />);
    await screen.findByTestId("problem-form");
    write("Паднала ограда");
    fireEvent.change(screen.getByTestId("problem-file"), { target: { files: [photo()] } });
    fireEvent.click(screen.getByTestId("problem-send"));
    expect(await screen.findByTestId("problem-notice")).toHaveTextContent("Написаното е запазено");
    unmount();
    lost = false;
    render(<ProblemPage />);
    expect(await screen.findByTestId("problem-text")).toHaveValue("Паднала ограда");
    expect(screen.getAllByTestId("problem-photo")).toHaveLength(1);
    fireEvent.click(screen.getByTestId("problem-send"));
    await screen.findByTestId("problem-sent");
    const [a, b] = problems();
    expect(b[1]).toEqual(a[1]);
    expect(b[2].headers["Idempotency-Key"]).toBe(a[2].headers["Idempotency-Key"]);
    expect(mockApi.post.mock.calls.filter(([u]) => u === "/media/upload")).toHaveLength(1);
  });

  test("offline with a photo: nothing is queued silently; without it the text waits in the queue", async () => {
    answers["/field-problems/sites"] = { items: [SITES[0]] };
    mockQueueOn = true;
    mockApi.post.mockRejectedValue(offline());
    mockSendOrQueue.mockResolvedValue({ queued: true, localId: "l1" });
    render(<ProblemPage />);
    await screen.findByTestId("problem-form");
    write("Паднала ограда");
    fireEvent.change(screen.getByTestId("problem-file"), { target: { files: [photo()] } });
    fireEvent.click(screen.getByTestId("problem-send"));
    expect(await screen.findByTestId("problem-notice")).toHaveTextContent("снимката не е качена");
    expect(mockSendOrQueue).not.toHaveBeenCalled();
    expect(screen.getByTestId("problem-text")).toHaveValue("Паднала ограда");
    fireEvent.click(screen.getByTestId("problem-no-photo"));
    expect(await screen.findByTestId("problem-queued")).toBeInTheDocument();
    expect(mockSendOrQueue.mock.calls[0][0]).toMatchObject({ opType: "field.problem", projectId: "p1",
      payload: { project_id: "p1", text: "Паднала ограда" } });
  });

  test("an alarm given to a field role is there with its term, and is solved from the phone", async () => {
    answers["/alarms"] = { items: [alarm({ can_ignore: false, can_reopen: false, note: "Счупена врата", overdue: true })], total: 1 };
    render(<ProblemPage />);
    const box = await screen.findByTestId("problem-given");
    expect(mockApi.get).toHaveBeenCalledWith("/alarms", { params: { assigned: "me", status: "open", page_size: 20 } });
    expect(within(box).getByTestId("overdue-a1")).toBeInTheDocument();
    expect(within(box).queryByTestId("ignore-a1")).toBeNull();
    expect(screen.queryByTestId("problem-mine")).toBeNull();                         // the same one is not listed twice
    fireEvent.click(within(box).getByTestId("resolve-a1"));
    fireEvent.click(screen.getByTestId("step-send"));
    await waitFor(() => expect(mockApi.put).toHaveBeenCalledWith("/alarms/a1/resolve", { notes: null }));
  });

  test("the server's refusal is shown and nothing is lost", async () => {
    answers["/field-problems/sites"] = { items: [SITES[0]] };
    mockApi.post.mockRejectedValue(refuse(404, { error_code: "PROBLEM_SITE_NOT_FOUND", message: "Обектът не е сред твоите обекти." }));
    render(<ProblemPage />);
    await screen.findByTestId("problem-form");
    write("Паднала ограда");
    fireEvent.click(screen.getByTestId("problem-send"));
    expect(await screen.findByTestId("problem-notice")).toHaveTextContent("не е сред твоите");
    expect(screen.getByTestId("problem-text")).toHaveValue("Паднала ограда");
  });

  test("the answer from a notification and my signals are below; a role that does not report has no form", async () => {
    mockSearch = "alarm=a7";
    answers["/alarms/a7"] = alarm({ id: "a7", type: "field_problem", status: "resolved", resolve_notes: "Спряна вода", can_act: false, link: "/alarms?alarm=a7" });
    const signals = mockApi.get.getMockImplementation();
    mockApi.get.mockImplementation((url, cfg) => (url === "/alarms" ? Promise.resolve({ data: { items: cfg.params.mine
      ? [alarm({ id: "a8", can_act: false, link: "/alarms?alarm=a8" })] : [] } }) : signals(url)));
    const { unmount } = render(<ProblemPage />);
    await waitFor(() => expect(screen.getByTestId("problem-wanted")).toHaveTextContent("Спряна вода"));
    expect(await screen.findByTestId("problem-mine")).toBeInTheDocument();
    expect(screen.queryByTestId("open-a7")).toBeNull();
    unmount();
    mockSearch = "";
    mockRole = "Viewer";
    render(<ProblemPage />);
    expect(await screen.findByTestId("problem-not-reporter")).toBeInTheDocument();
    expect(screen.queryByTestId("problem-form")).toBeNull();
  });
});
