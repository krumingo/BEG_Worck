/**
 * RC90 WP-06 — the screens of the three phones and the office: what they send to the WP-05 API
 * and what they show for its answers. The API itself is tested in backend/tests/test_wp05_*.
 */
import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const mockNavigate = jest.fn();
let mockParams = {};
let mockSearch = "";
jest.mock("react-router-dom", () => ({
  __esModule: true,
  useNavigate: () => mockNavigate,
  useLocation: () => ({ pathname: "/", state: null }),
  useParams: () => mockParams,
  useSearchParams: () => {
    const R = jest.requireActual("react");
    const [s, set] = R.useState(mockSearch);
    return [new URLSearchParams(s), (p) => set(p.toString())];
  },
}), { virtual: true });

jest.mock("react-i18next", () => {
  const { mergeDeep } = jest.requireActual("@/i18n/parts");
  const dict = mergeDeep(jest.requireActual("@/i18n/parts/wp-05.bg.json"), jest.requireActual("@/i18n/parts/wp-06.bg.json"));
  const t = (key, opt) => {
    const v = key.split(".").reduce((o, k) => (o == null ? undefined : o[k]), dict);
    const text = typeof v === "string" ? v : typeof opt === "string" ? opt : key;
    return typeof opt === "object" && opt ? text.replace(/{{(\w+)}}/g, (_, k) => String(opt[k] ?? "")) : text;
  };
  return { __esModule: true, useTranslation: () => ({ t }) };
});

let mockUser = null;
let mockPhotos = [];
let mockListed = [];
jest.mock("@/contexts/AuthContext", () => ({ __esModule: true, useAuth: () => ({ user: mockUser }) }));
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));
// The shared uploader (WP-10) has its own tests: here a press on it "uploads" one photo.
jest.mock("@/components/media", () => ({
  __esModule: true,
  getMedia: () => new Promise(() => {}),
  listMedia: (params) => { mockListed.push(params); return Promise.resolve(mockPhotos); },
  MediaThumb: ({ item }) => <i data-testid={`thumb-${item && item.id}`} />,
  MediaUploader: ({ onUploaded, testId, label, contextType, contextId }) => (
    <button type="button" data-testid={testId} data-context={`${contextType}:${contextId}`} onClick={() => onUploaded([{ id: "photo-1", file_id: "photo-1" }])}>{label}</button>
  ),
}));

import API from "@/lib/api";
import DriverTodayScreen from "../DriverTodayScreen";
import DriverPoolScreen from "../DriverPoolScreen";
import DriverTripScreen from "../DriverTripScreen";
import { DriverHistoryScreen, DriverHoursScreen, DriverInvoicesScreen } from "../DriverListScreens";
import DeliveriesScreen from "../../delivery/DeliveriesScreen";
import MyRequestsScreen from "../../requests/MyRequestsScreen";
import NewRequestScreen from "../../requests/NewRequestScreen";
import RequestScreen from "../../requests/RequestScreen";
import RequestsPage from "../../../RequestsPage";

const DRIVER = { id: "d1", role: "Driver", field_warehouse_rights: true };
const TECH = { id: "t1", role: "Technician", field_warehouse_rights: true };
const OWNER = { id: "o1", role: "Owner", field_warehouse_rights: false };

let routes;                         // GET answers by url; a function is called each time
const clone = (v) => (v === undefined ? v : JSON.parse(JSON.stringify(v)));
beforeEach(() => {
  mockNavigate.mockReset();
  mockParams = {};
  mockSearch = "";
  localStorage.clear();
  mockPhotos = [];
  mockListed = [];
  routes = { "/projects": [{ id: "p1", name: "Обект А" }, { id: "p2", name: "Обект Б", address_text: "ул. Пробна 1" }] };
  API.get.mockReset();
  API.post.mockReset();
  API.get.mockImplementation((url, cfg) => {
    const v = routes[url];
    if (v === undefined) return Promise.reject({ response: { status: 404, data: { detail: "x" } } });
    return Promise.resolve({ data: clone(typeof v === "function" ? v((cfg && cfg.params) || {}) : v) });
  });
});
const refuse = (status, detail) => API.post.mockRejectedValueOnce({ response: { status, data: { detail } } });
const posted = (i = API.post.mock.calls.length - 1) => ({ url: API.post.mock.calls[i][0], body: API.post.mock.calls[i][1],
  key: API.post.mock.calls[i][2].headers["Idempotency-Key"] });
const tap = async (id) => { await act(async () => { fireEvent.click(screen.getByTestId(id)); }); };
const slide = async (id, value) => { await act(async () => { fireEvent.change(screen.getByTestId(id), { target: { value: String(value) } }); }); };
async function open(el, user, waitId) {
  mockUser = user;
  let r;
  await act(async () => { r = render(el); });
  if (waitId) await screen.findByTestId(waitId);
  return r;
}

const wh = { type: "warehouse", warehouse_id: "w1", name: "Основен склад" };
const sup = { type: "supplier", supplier_id: "s1", supplier_name: "Доставчик Проба" };
const tl = (o) => ({ request_id: "r1", request_number: "MR-0001", leg: 1, project_id: "p1", unit: "бр", source: wh, qty_planned: 10, qty_loaded: null, load_status: null, stage: "load", file_ids: [], ...o });
const trip = (o) => ({ id: "tr1", trip_number: "TR-0001", status: "loading", lines: [tl({ line_id: "l1", material_name: "Гипсокартон" }), tl({ line_id: "l2", material_name: "Профил", project_id: "p2" })], stops: [], invoice_file_ids: [], ...o });
const my = (active, trips) => ({ active, trips: trips || (active ? [active] : []) });
const today = new Date().toISOString().slice(0, 10);

// ── the technician asks ───────────────────────────────────────────────────────────────
describe("Нова заявка (Р181)", () => {
  test("three articles, за утре → one POST; the number and 'Чака одобрение' at once", async () => {
    API.post.mockResolvedValueOnce({ data: { id: "r1", request_number: "MR-0042", status: "wait" } });
    await open(<NewRequestScreen />, TECH, "project-chips");
    await tap("project-p1");
    for (const [i, name, qty] of [[0, "Гипсокартон", "10"], [1, "Профил", "2,5"], [2, "Лепило", "3"]]) {
      if (i) await tap("add-row");
      fireEvent.change(screen.getByTestId(`name-${i}`), { target: { value: name } });
      fireEvent.change(screen.getByTestId(`qty-${i}`), { target: { value: qty } });
    }
    await tap("when-tomorrow");
    await tap("send-request");
    expect(posted().url).toBe("/material-requests");
    expect(posted().key).toBeTruthy();
    expect(posted().body.needed_when).toBe("tomorrow");
    expect(posted().body.lines.map((l) => [l.material_name, l.qty])).toEqual([["Гипсокартон", 10], ["Профил", 2.5], ["Лепило", 3]]);
    expect(screen.getByTestId("sent-number")).toHaveTextContent("MR-0042");
    expect(screen.getByTestId("request-sent")).toHaveTextContent("Чака одобрение");
  });

  test("no quantity → said on the row, nothing is sent; no connection → the form stays", async () => {
    await open(<NewRequestScreen />, TECH, "project-chips");
    await tap("project-p1");
    fireEvent.change(screen.getByTestId("name-0"), { target: { value: "Лепило" } });
    await tap("send-request");
    expect(screen.getByTestId("problem-0")).toHaveTextContent("количество");
    expect(API.post).not.toHaveBeenCalled();
    fireEvent.change(screen.getByTestId("qty-0"), { target: { value: "2" } });
    API.post.mockRejectedValueOnce(new Error("offline"));
    await tap("send-request");
    expect(screen.getByTestId("send-error")).toHaveTextContent("Няма връзка");
    expect(screen.getByTestId("name-0")).toHaveValue("Лепило");
    API.post.mockResolvedValueOnce({ data: { request_number: "MR-1", status: "wait" } });
    await tap("send-request");
    expect(posted(1).key).toBe(posted(0).key);       // the same request, not a second one
  });

  test("a link for a trip / waste request says that only materials are asked here; the driver cannot ask", async () => {
    mockSearch = "kind=waste&project_id=p2";
    await open(<NewRequestScreen />, TECH, "project-chips");
    expect(screen.getByTestId("kind-note")).toBeInTheDocument();
    expect(screen.getByTestId("project-p2")).toHaveAttribute("aria-pressed", "true");
    cleanup();
    await open(<NewRequestScreen />, DRIVER, "create-forbidden");
  });
});

test("Моите заявки: the owner's answer shows on the phone — waits, approved, refused with the reason (Р186)", async () => {
  const row = (o) => ({ project_id: "p1", project_name: "Обект А", needed_when: "today", lines: [{ id: "l1", material_name: "Лепило", qty_requested: 2, unit: "чувал", stage: "pick" }], ...o });
  routes["/material-requests"] = [
    row({ id: "r1", request_number: "MR-1", status: "wait" }),
    row({ id: "r2", request_number: "MR-2", status: "approved", source: wh, delivery_mode: "driver", summary: { untaken: 1 } }),
    row({ id: "r3", request_number: "MR-3", status: "rejected", rejected_reason: "има на склад в обекта" })];
  await open(<MyRequestsScreen />, TECH, "requests-active");
  expect(API.get).toHaveBeenCalledWith("/material-requests", { params: { mine: true } });
  expect(screen.getByTestId("answer-r1")).toHaveTextContent("Чака одобрение");
  expect(screen.getByTestId("answer-r2")).toHaveTextContent("Одобрена: Основен склад · шофьор");
  expect(screen.getByTestId("warnings-r2")).toHaveTextContent("Никой не е взел: 1");
  expect(screen.getByTestId("answer-r3")).toHaveTextContent("има на склад в обекта");
  expect(within(screen.getByTestId("requests-finished")).getByTestId("request-r3")).toBeInTheDocument();
});

test("one request: the lines, the rest that waits for the owner and the history", async () => {
  mockParams = { requestId: "r1" };
  routes["/material-requests/r1"] = { id: "r1", request_number: "MR-1", project_id: "p1", status: "part", source: wh, delivery_mode: "pool", summary: { open_rests: 1 },
    lines: [{ id: "l1", material_name: "Лепило", unit: "чувал", qty_requested: 5, qty_loaded: 5, qty_fulfilled: 3, stage: "rest", rest: { qty: 2, decision: null, reason: "недостиг" } }] };
  routes["/material-requests"] = [{ id: "r1", project_id: "p1", project_name: "Обект А" }];
  routes["/material-requests/r1/history"] = { history: [{ event_id: "e1", text: "Одобрена от Собственик Проба → от склада", at: "2026-12-21T08:00:00Z" }] };
  await open(<RequestScreen />, TECH, "request-lines");
  expect(screen.getByTestId("request-head")).toHaveTextContent("Обект А");
  expect(screen.getByTestId("rest-l1")).toHaveTextContent("Остатък 2 чувал");
  expect(screen.getByTestId("owner-decides")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByTestId("request-history")).toHaveTextContent("Одобрена от Собственик Проба"));
});

test("the photos of a request go through the shared uploader; the driver only looks at the request (BOT6-07)", async () => {
  mockParams = { requestId: "r1" };
  routes["/material-requests/r1"] = { id: "r1", request_number: "MR-1", project_id: "p1", status: "wait", summary: {}, lines: [{ id: "l1", material_name: "Лепило", unit: "чувал", qty_requested: 5, stage: "arrived" }] };
  routes["/material-requests"] = [];
  routes["/material-requests/r1/history"] = { history: [] };
  mockPhotos = [{ id: "ph1", mime_type: "image/jpeg" }];
  await open(<RequestScreen />, TECH, "request-photo-list");
  expect(mockListed[0]).toEqual({ context_type: "materialRequest", context_id: "r1" });
  expect(screen.getByTestId("request-photo")).toHaveAttribute("data-context", "materialRequest:r1");
  await tap("request-photo");
  expect(mockListed).toHaveLength(2);                                               // read again after the upload
  await tap("go-accept");
  expect(mockNavigate).toHaveBeenCalledWith("/portal/delivery?request=r1", expect.anything());
  cleanup();
  mockPhotos = [];
  await open(<RequestScreen />, DRIVER, "request-lines");
  expect(screen.queryByTestId("request-photos")).toBeNull();
});

// ── the office ────────────────────────────────────────────────────────────────────────
describe("Заявки в офиса (Р186, Р188)", () => {
  const waiting = { id: "r1", request_number: "MR-1", project_id: "p1", project_name: "Обект А", status: "wait", needed_when: "today", summary: {},
    lines: [{ id: "l1", material_name: "Винт 25", unit: "бр", qty_requested: 10 }, { id: "l2", material_name: "Лепило", unit: "чувал", qty_requested: 2 }] };
  const office = (req) => {
    Object.assign(routes, { "/material-requests": [req], "/material-requests/overview": { counts: { wait: 7, in_progress: 1, done: 0, rejected: 0 } },
      [`/material-requests/${req.id}`]: req, [`/material-requests/${req.id}/history`]: { history: [] },
      "/warehouses": [{ id: "w1", name: "Основен склад" }, { id: "w2", name: "Втори" }],
      "/users": [{ id: "d1", role: "Driver", first_name: "Шофьор", last_name: "Проба" }, { id: "t1", role: "Technician", first_name: "Не" }],
      "/counterparties": { items: [{ id: "s1", name: "Доставчик Проба" }] },
      "/material-requests/items": ({ q }) => ({ more: false, items: [{ id: "i1", name: "Винт 25", unit: "бр" }, { id: "i2", name: "Лепило C2", unit: "чувал" }]
        .filter((i) => i.name.toLowerCase().includes(q.toLowerCase())).map((i) => ({ ...i, exact: i.name === q })) }) });
  };

  test("чакат, by object → approve from the warehouse with a driver; the free text gets an article", async () => {
    office(waiting);
    await open(<RequestsPage />, OWNER, "object-p1");
    expect(screen.getByTestId("office-tab-wait")).toHaveTextContent("7");           // the server's counter, not the page's
    expect(screen.getByTestId("arrived-p1")).toHaveTextContent("0 от 2");
    await tap("request-r1");
    await screen.findByTestId("decide");
    await waitFor(() => expect(screen.getByTestId("item-l1")).toHaveAttribute("data-item", "i1"));   // one exact name → filled in
    expect(API.get).toHaveBeenCalledWith("/material-requests/items", { params: { q: "Винт 25" } });
    expect(screen.queryByTestId("item-code-l2")).toBeNull();                        // no internal code is ever typed
    await screen.findByTestId("item-option-l2-i2");
    expect(screen.getByTestId("approve")).toBeDisabled();                           // "Лепило" is not exact → a person chooses
    await tap("item-option-l2-i2");
    fireEvent.change(screen.getByTestId("decide-warehouse"), { target: { value: "w1" } });
    await tap("mode-driver");
    expect(screen.getByTestId("approve")).toBeDisabled();
    expect(within(screen.getByTestId("decide-driver")).getAllByRole("option")).toHaveLength(2);
    fireEvent.change(screen.getByTestId("decide-driver"), { target: { value: "d1" } });
    API.post.mockResolvedValueOnce({ data: {} });
    await tap("approve");
    expect(posted().url).toBe("/material-requests/r1/approve");
    expect(posted().body).toEqual({ source: { type: "warehouse", warehouse_id: "w1" }, delivery_mode: "driver", driver_id: "d1", items: { l1: "i1", l2: "i2" } });
  });

  test("the registers come in pages of the server: a supplier from page 2 is in the list", async () => {
    office(waiting);
    const get = API.get.getMockImplementation();
    API.get.mockImplementation((url, cfg) => (url !== "/counterparties" ? get(url) : Promise.resolve({ data: {
      items: [{ id: `s${cfg.params.page}`, name: `Доставчик ${cfg.params.page}` }], page: cfg.params.page, total_pages: 2 } })));
    mockSearch = "id=r1";
    await open(<RequestsPage />, OWNER, "decide");
    await tap("source-supplier");
    await waitFor(() => expect(within(screen.getByTestId("decide-supplier")).getAllByRole("option").map((o) => o.value)).toEqual(["", "s1", "s2"]));
  });

  test("refuse only with a reason; the server's refusal stays on the screen and names the row", async () => {
    office(waiting);
    mockSearch = "id=r1";
    await open(<RequestsPage />, OWNER, "decide");
    await tap("refuse");
    expect(screen.getByTestId("refuse-send")).toBeDisabled();
    fireEvent.change(screen.getByTestId("refuse-reason"), { target: { value: " няма нужда " } });
    API.post.mockResolvedValueOnce({ data: {} });
    await tap("refuse-send");
    expect(posted().body).toEqual({ reason: "няма нужда" });
    cleanup();
    await open(<RequestsPage />, OWNER, "decide");
    await screen.findByTestId("item-option-l2-i2");
    await tap("item-option-l2-i2");
    fireEvent.change(screen.getByTestId("decide-warehouse"), { target: { value: "w1" } });
    refuse(422, { error_code: "ITEM_ID_REQUIRED", line_ids: ["l2"] });
    await tap("approve");
    expect(screen.getByTestId("decide-error")).toBeInTheDocument();
    expect(screen.getByTestId("item-l2")).toHaveClass("border-red-500/60");
    expect(screen.getByTestId("item-l1")).not.toHaveClass("border-red-500/60");
  });

  test("a rest: next trip / other supplier / dropped; damaged: claim or scrap; an untaken line goes to a driver", async () => {
    const req = { ...waiting, status: "part", source: wh, delivery_mode: "pool", summary: { open_rests: 1, open_claims: 1, untaken: 1 }, lines: [
      { ...waiting.lines[0], stage: "rest", rest: { qty: 4, decision: null, reason: "липсва" }, claims: [{ id: "c1", qty: 1, decision: null }] },
      { ...waiting.lines[1], stage: "pick", assigned_driver_id: null }] };
    office(req);
    mockSearch = "tab=problem&id=r1";
    await open(<RequestsPage />, OWNER, "office-lines");
    await screen.findByTestId("rest-actions-l1");
    API.post.mockResolvedValue({ data: {} });
    await tap("rest-next-l1");
    expect([posted().url, posted().body]).toEqual(["/material-requests/r1/lines/l1/rest-decision", { decision: "next" }]);
    await tap("rest-other-l1");
    expect(screen.getByTestId("rest-other-go-l1")).toBeDisabled();
    await waitFor(() => expect(within(screen.getByTestId("rest-supplier-l1")).getAllByRole("option")).toHaveLength(2));
    fireEvent.change(screen.getByTestId("rest-supplier-l1"), { target: { value: "s1" } });
    await tap("rest-other-go-l1");
    expect(posted().body).toEqual({ decision: "other", source: { type: "supplier", supplier_id: "s1", supplier_name: "" } });
    await tap("rest-drop-l1");
    expect(posted().body).toEqual({ decision: "drop" });
    await tap("claim-scrap-c1");
    expect([posted().url, posted().body]).toEqual(["/material-requests/r1/lines/l1/claim-decision", { claim_id: "c1", decision: "scrap" }]);
    fireEvent.change(screen.getByTestId("driver-l2"), { target: { value: "d1" } });
    await tap("assign-l2");
    expect([posted().url, posted().body]).toEqual(["/material-requests/r1/lines/l2/assign", { driver_id: "d1" }]);
  });

  test("„Смени“ drops the article: nothing is approved with the old one", async () => {
    office(waiting);
    mockSearch = "id=r1";
    await open(<RequestsPage />, OWNER, "decide");
    await screen.findByTestId("item-option-l2-i2");
    await tap("item-option-l2-i2");
    fireEvent.change(screen.getByTestId("decide-warehouse"), { target: { value: "w1" } });
    expect(screen.getByTestId("approve")).toBeEnabled();
    await tap("item-change-l2");
    expect(screen.getByTestId("item-l2")).toHaveAttribute("data-item", "");
    expect(screen.getByTestId("approve")).toBeDisabled();
  });

  test("the site manager reads it without the decisions and without the owner's lists", async () => {
    office(waiting);
    mockSearch = "id=r1";
    await open(<RequestsPage />, { id: "m1", role: "SiteManager" }, "owner-only");
    expect(screen.queryByTestId("decide")).toBeNull();
    const asked = API.get.mock.calls.map((c) => c[0]);
    expect(asked).not.toContain("/material-requests/overview");
    expect(asked).not.toContain("/users");
    expect(screen.getByTestId("office-tab-wait")).toHaveTextContent("1");           // counted from the list
  });
});

// ── the driver ────────────────────────────────────────────────────────────────────────
describe("Шофьор: Днес и Свободни (Р189, Р190, Р192)", () => {
  const pool = [{ id: "r1", request_number: "MR-1", project_id: "p1", project_name: "Обект А", needed_when: "today", source: wh, lines: [
    { id: "l1", material_name: "Гипсокартон", unit: "бр", qty_open: 10, stage: "pick", assigned_driver_id: null },
    { id: "l2", material_name: "Профил", unit: "бр", qty_open: 5, stage: "load", assigned_driver_id: "d2", delivery_id: "x" },
    { id: "l3", material_name: "Лепило", unit: "чувал", qty_open: 2, stage: "load", assigned_driver_id: "d1", delivery_id: null }] }];

  test("only the big cards; no 'Започвам работа'; the cards of the other packages open their screens", async () => {
    routes["/deliveries/my"] = my(trip());
    routes["/deliveries/pool"] = pool;
    await open(<DriverTodayScreen />, DRIVER, "tile-trip");
    for (const id of ["trip", "pool", "invoices", "hours", "history", "problem", "car", "day-close"]) expect(screen.getByTestId(`tile-${id}`)).toBeInTheDocument();
    expect(screen.getByTestId("tile-pool")).toHaveTextContent("2");             // one free + one the owner gave him
    expect(document.body.textContent).not.toMatch(/Започвам|€/);
    await tap("tile-problem");
    expect(screen.queryByTestId("soon-problem")).toBeNull();                    // WP-16 is in the build
    expect(mockNavigate).toHaveBeenCalledWith("/portal/problem", { state: { from: "/portal/driver" } });
    await tap("tile-car");                                                      // WP-11 (FIX-11) is in the build
    expect(mockNavigate).toHaveBeenCalledWith("/portal/car", { state: { from: "/portal/driver" } });
    await tap("tile-trip");
    expect(mockNavigate).toHaveBeenCalledWith("/portal/trip");
    // glue-02: this is the driver's home — tools, receipts, own money, absence and projects are cards too
    for (const id of ["tech-tools", "my-day", "portal-receipts", "portal-money", "portal-projects"]) expect(screen.getByTestId(`tile-more-${id}`)).toBeInTheDocument();
    expect(screen.queryByTestId("tile-more-portal-hours")).toBeNull();          // one card for the hours
    await tap("tile-more-tech-tools");
    expect(mockNavigate).toHaveBeenLastCalledWith("/tech/tools", { state: { from: "/portal/driver" } });
  });

  test("a tool handed to the driver waits on his home screen (WP-11)", async () => {
    routes["/deliveries/my"] = my(null);
    routes["/deliveries/pool"] = pool;
    routes["/assets/custody/my-pending"] = { items: [{ id: "c1", unit_name: "Къртач", given_by_name: "Човек 1" }] };
    await open(<DriverTodayScreen />, DRIVER, "tile-trip");
    expect(screen.getByTestId("pending-c1")).toBeInTheDocument();
  });

  test("✋ one article, the whole request, and a line somebody took meanwhile", async () => {
    routes["/deliveries/my"] = my(null);
    routes["/deliveries/pool"] = pool;
    await open(<DriverPoolScreen />, DRIVER, "pool-r1");
    expect(screen.getByTestId("other-l2")).toHaveTextContent("Взето от друг");
    expect(screen.queryByTestId("take-l2")).toBeNull();
    expect(screen.getByTestId("take-l3")).toBeInTheDocument();      // the owner gave it to him
    expect(screen.getByTestId("given-l3")).toHaveTextContent("Дадено на теб");
    expect(screen.queryByTestId("given-l1")).toBeNull();
    refuse(409, { error_code: "LINE_TAKEN" });
    await tap("take-l1");
    expect(posted().url).toBe("/deliveries/take");
    expect(posted().body).toEqual({ request_id: "r1", line_ids: ["l1"] });
    expect(screen.getByTestId("pool-error")).toHaveTextContent("Друг шофьор");
    API.post.mockResolvedValueOnce({ data: { trip: trip() } });
    await tap("take-all-r1");
    expect(posted().body).toEqual({ request_id: "r1", all: true });
  });

  test("another role gets one line, not a row of refusals", async () => {
    await open(<DriverTripScreen />, TECH, "driver-only");
    expect(API.get).not.toHaveBeenCalled();
  });
});

describe("Шофьор: Моят курс (Р187, Р188)", () => {
  test("Товари with the slider: 7 of 10 → the rest is for the owner; then all must be marked", async () => {
    routes["/deliveries/my"] = my(trip());
    routes["/deliveries/pool"] = [];
    await open(<DriverTripScreen />, DRIVER, "trip-loading");
    expect(screen.getByTestId("depart")).toBeDisabled();
    expect(screen.getByTestId("depart")).toHaveTextContent("Остава да отбележиш: 2");
    await tap("load-btn-l1");
    expect(screen.getByTestId("load-asked")).toHaveTextContent("10 бр · Обект А");
    await slide("qty-loaded-slider", 7);
    expect(screen.getByTestId("rest-note")).toHaveTextContent("3 бр");
    API.post.mockResolvedValueOnce({ data: { trip: trip() } });
    await tap("save-load");
    expect(posted().url).toBe("/deliveries/tr1/load");
    expect(posted().body).toEqual({ request_id: "r1", line_id: "l1", status: "ok", qty: 7, file_ids: [] });
    expect(screen.queryByTestId("load-sheet")).toBeNull();
    API.post.mockResolvedValueOnce({ data: { trip: trip() } });
    await tap("load-all");
    expect(posted().url).toBe("/deliveries/tr1/load-all");
  });

  test("damaged: not saved without a photo, then with it", async () => {
    routes["/deliveries/my"] = my(trip());
    await open(<DriverTripScreen />, DRIVER, "trip-loading");
    await tap("load-btn-l1");
    await tap("status-dmg");
    await tap("save-load");
    expect(screen.getByTestId("load-problem")).toHaveTextContent("Снимай повредата");
    expect(API.post).not.toHaveBeenCalled();
    expect(screen.getByTestId("load-photo")).toHaveAttribute("data-context", "delivery:tr1");
    await tap("load-photo");
    await slide("qty-bad-slider", 2);
    API.post.mockResolvedValueOnce({ data: { trip: trip() } });
    await tap("save-load");
    expect(posted().body).toEqual({ request_id: "r1", line_id: "l1", status: "dmg", qty_bad: 2, qty_loaded: 8, file_ids: ["photo-1"] });
  });

  const marked = (o) => trip({ lines: [tl({ line_id: "l1", material_name: "Гипсокартон", load_status: "ok", qty_loaded: 10, ...o }), tl({ line_id: "l2", material_name: "Профил", load_status: "miss", qty_loaded: 0 })] });

  test("field_warehouse_rights false: warehouse goods do not leave and the screen says why", async () => {
    routes["/deliveries/my"] = my(marked());
    await open(<DriverTripScreen />, { ...DRIVER, field_warehouse_rights: false }, "rights-off");
    expect(screen.getByTestId("depart")).toBeDisabled();
    expect(screen.getByTestId("rights-off")).toHaveTextContent("нямаш право да изкарваш стока");
  });

  test("the flag is not in the session yet (just logged in) → /auth/me is asked, the button waits for it", async () => {
    routes["/deliveries/my"] = my(marked());
    let answer;
    const get = API.get.getMockImplementation();
    API.get.mockImplementation((url) => (url === "/auth/me" ? new Promise((ok) => { answer = ok; }) : get(url)));
    await open(<DriverTripScreen />, { id: "d1", role: "Driver" }, "trip-loading");
    expect(screen.getByTestId("depart")).toBeDisabled();
    expect(screen.queryByTestId("rights-off")).toBeNull();
    await act(async () => { answer({ data: { field_warehouse_rights: true } }); });
    expect(screen.getByTestId("depart")).toBeEnabled();
  });

  test("a 403 of the server (the right was taken away) is a sentence, the trip stays", async () => {
    routes["/deliveries/my"] = my(marked());
    await open(<DriverTripScreen />, DRIVER, "trip-loading");
    refuse(403, { error_code: "PERMISSION_DENIED", message: "warehouse.dispatch_to_project" });
    await tap("depart");
    expect(screen.getByTestId("trip-error")).toHaveTextContent("Нямаш право на това складово действие");
    expect(screen.getByTestId("trip-loading")).toBeInTheDocument();
  });

  test("supplier goods without an invoice photo: snap now, or leave without it with a warning (Р188(3))", async () => {
    routes["/deliveries/my"] = my(marked({ source: sup }));
    await open(<DriverTripScreen />, { ...DRIVER, field_warehouse_rights: false }, "trip-loading");   // supplier goods need no right
    await tap("depart");
    expect(API.post).not.toHaveBeenCalled();
    API.post.mockResolvedValueOnce({ data: { trip: { ...marked({ source: sup }), status: "on_road" } } });
    await tap("depart-without");
    expect([posted().url, posted().body]).toEqual(["/deliveries/tr1/depart", { without_invoice: true }]);
    cleanup();
    await open(<DriverTripScreen />, DRIVER, "trip-loading");
    await tap("depart");
    API.post.mockResolvedValueOnce({ data: { trip: { ...marked({ source: sup }), invoice_file_ids: ["photo-1"] } } })
      .mockResolvedValueOnce({ data: { trip: { ...marked({ source: sup }), status: "on_road" } } });
    await tap("snap-now");
    await waitFor(() => expect(posted().url).toBe("/deliveries/tr1/depart"));
    expect(posted(1)).toMatchObject({ url: "/deliveries/tr1/invoice", body: { file_ids: ["photo-1"] } });
    expect(posted().body).toEqual({});
  });

  test("on the road: unload per object; the last one ends the trip with the 50/50 split", async () => {
    const road = trip({ status: "on_road", departed_at: "2026-12-21T07:00:00Z", stops: [{ project_id: "p1", unloaded_at: "2026-12-21T07:30:00Z" }, { project_id: "p2" }],
      lines: [tl({ line_id: "l1", material_name: "Гипсокартон", stage: "arrived", qty_loaded: 10, load_status: "ok" }), tl({ line_id: "l2", material_name: "Профил", project_id: "p2", stage: "road", qty_loaded: 5, load_status: "ok" })] });
    routes["/deliveries/my"] = my(road);
    await open(<DriverTripScreen />, DRIVER, "trip-on-road");
    expect(screen.getByTestId("unloaded-p1")).toBeInTheDocument();
    expect(screen.getByTestId("nav-p2")).toHaveAttribute("href", expect.stringContaining("destination="));
    expect(screen.getByTestId("waiting-acceptance")).toHaveTextContent("не можеш да приемеш вместо обекта");
    expect(screen.queryByText("Приех")).toBeNull();
    API.post.mockResolvedValueOnce({ data: { trip: { ...road, status: "done", minutes: 60, allocation: [{ project_id: "p1", minutes: 30 }, { project_id: "p2", minutes: 30 }] } } });
    await tap("unload-p2");
    expect(posted().url).toBe("/deliveries/tr1/stops/p2/unload");
    expect(screen.getByTestId("trip-ended")).toHaveTextContent("1 ч 00 мин");
    expect(screen.getAllByText("0 ч 30 мин")).toHaveLength(2);
  });
});

describe("Километри на курса — по желание (WP-11, Р193)", () => {
  const cars = { items: [{ id: "c1", plate: "ТЕСТ 1", name: "Бус", km: 1000 }, { id: "c2", plate: "ТЕСТ 2", name: "Камион", km: 500 }] };
  const loaded = (o) => trip({ lines: [tl({ line_id: "l1", material_name: "Гипсокартон", qty_loaded: 10, load_status: "ok" })], ...o });
  const type = async (id, v) => { await act(async () => { fireEvent.change(screen.getByTestId(id), { target: { value: v } }); }); };
  const leave = async (id) => { await act(async () => { fireEvent.blur(screen.getByTestId(id)); }); };
  beforeEach(() => { Object.assign(routes, { "/deliveries/pool": [], "/assets/vehicles": cars, "/assets/vehicles/my": { items: [cars.items[0]] } }); });

  test("my car is chosen; the number is saved on its own call; the trip leaves without waiting for it", async () => {
    routes["/deliveries/my"] = my(loaded());
    await open(<DriverTripScreen />, DRIVER, "km-start");
    expect(screen.getByTestId("km-start-car")).toHaveValue("c1");
    expect(screen.getByTestId("depart")).toBeEnabled();                              // empty kilometres hold nothing
    await type("km-start-input", "1 050");
    API.post.mockResolvedValueOnce({ data: { id: "c1", km: 1050 } });
    await leave("km-start-input");
    expect([posted().url, posted().body]).toEqual(["/assets/vehicles/c1/km", { km: 1050, trip_id: "tr1", moment: "start" }]);
    expect(screen.getByTestId("km-start-value")).toHaveTextContent("050 км");
    expect(screen.queryByTestId("km-start-low")).toBeNull();
    expect(API.post).toHaveBeenCalledTimes(1);
  });

  test("less than the last reading: a clear warning, it is kept, the trip still leaves", async () => {
    routes["/deliveries/my"] = my(loaded());
    await open(<DriverTripScreen />, DRIVER, "km-start");
    await type("km-start-input", "900");
    expect(screen.getByTestId("km-start-low")).toHaveTextContent("По-малко са от последните");
    expect(screen.getByTestId("km-start-low")).toHaveTextContent("Курсът продължава");
    API.post.mockResolvedValueOnce({ data: {} });
    await tap("km-start-save");
    expect(posted().body.km).toBe(900);
    expect(screen.getByTestId("km-start-low")).toHaveTextContent("Записани са");
    API.post.mockResolvedValueOnce({ data: { trip: loaded({ status: "on_road" }) } });
    await tap("depart");
    expect(posted().url).toBe("/deliveries/tr1/depart");
  });

  test("the server refuses the kilometres or there is no list of cars → the trip goes on", async () => {
    routes["/deliveries/my"] = my(loaded());
    await open(<DriverTripScreen />, DRIVER, "km-start");
    await type("km-start-input", "1100");
    refuse(409, "Курсът е с друга кола");
    await tap("km-start-save");
    expect(screen.getByTestId("km-start-error")).toHaveTextContent("Курсът е с друга кола Километрите не са записани. Курсът продължава.");
    expect(screen.getByTestId("depart")).toBeEnabled();
    cleanup();
    delete routes["/assets/vehicles"]; delete routes["/assets/vehicles/my"];
    await open(<DriverTripScreen />, DRIVER, "depart");
    expect(screen.queryByTestId("km-start")).toBeNull();
    expect(screen.getByTestId("depart")).toBeEnabled();
  });

  test("the end: under the last unloading and, when it was skipped, under „Моят курс“; less than the start is not sent", async () => {
    const road = loaded({ status: "on_road", departed_at: "2026-12-21T07:00:00Z", vehicle_unit_id: "c1", km_start: 1050, stops: [{ project_id: "p1" }] });
    const done = { ...road, status: "done", work_date: today, ended_at: "2026-12-21T08:00:00Z", minutes: 60, allocation: [{ project_id: "p1", minutes: 60 }] };
    routes["/deliveries/my"] = my(road);
    await open(<DriverTripScreen />, DRIVER, "trip-on-road");
    expect(screen.getByTestId("km-start-value")).toBeInTheDocument();
    expect(screen.queryByTestId("km-end")).toBeNull();
    routes["/deliveries/my"] = my(null, [done]);
    API.post.mockResolvedValueOnce({ data: { trip: done } });
    await tap("unload-p1");
    const calls = API.post.mock.calls.length;
    await type("km-end-input", "1040");
    expect(screen.getByTestId("km-end-order")).toHaveTextContent("при тръгване");
    await leave("km-end-input");
    expect(API.post).toHaveBeenCalledTimes(calls);
    cleanup();
    await open(<DriverTripScreen />, DRIVER, "no-trip");
    await screen.findByTestId("km-end");
    expect(screen.queryByTestId("km-end-car")).toBeNull();                           // the car of the trip is known
    await type("km-end-input", "1100");
    API.post.mockResolvedValueOnce({ data: {} });
    await tap("km-end-save");
    expect(posted().body).toEqual({ km: 1100, trip_id: "tr1", moment: "end" });
  });
});

describe("🏁 Приключвам за днес (Р188(5), Р189, WP-03)", () => {
  const done = trip({ status: "done", work_date: today, minutes: 120, departed_at: `${today}T07:00:00Z`, ended_at: `${today}T09:00:00Z`, allocation: [{ project_id: "p1", minutes: 60 }, { project_id: "p2", minutes: 60 }] });
  beforeEach(() => { routes["/deliveries/my"] = my(null, [done]); routes["/deliveries/pool"] = []; });

  test("no presence → which objects and what to do; after it is marked the same button works", async () => {
    await open(<DriverTodayScreen />, DRIVER, "tile-day-close");
    await tap("tile-day-close");
    expect(screen.getByTestId("day-total")).toHaveTextContent("2 ч 00 мин");
    refuse(400, { error_code: "PRESENCE_REQUIRED_ON_OBJECT", message: "x" });
    await tap("confirm-day-close");
    expect(posted().url).toBe("/deliveries/day-close");
    const note = screen.getByTestId("no-presence");
    expect(note).toHaveTextContent("Обект А");
    expect(note).toHaveTextContent("Обект Б");
    expect(note).toHaveTextContent("Кажи на техника или на управителя");
    API.post.mockResolvedValueOnce({ data: { report: { total_hours: 2, split: { p1: 1, p2: 1 } } } });
    await tap("confirm-day-close");
    expect(screen.getByTestId("day-closed")).toHaveTextContent("2 ч");
    expect(screen.getByTestId("day-closed")).toHaveTextContent("за преглед");
  });

  test("over 8 hours → asked once more, sent with the confirmation; an unfinished trip → first finish it", async () => {
    await open(<DriverTodayScreen />, DRIVER, "tile-day-close");
    await tap("tile-day-close");
    refuse(400, { error_code: "OVER_8_CONFIRM_REQUIRED", message: "x" });
    await tap("confirm-day-close");
    API.post.mockResolvedValueOnce({ data: { report: { total_hours: 9 } } });
    await tap("confirm-over-8");
    expect(posted().body).toEqual({ over_8_confirmed: true });
    cleanup();
    routes["/deliveries/my"] = my(trip({ status: "on_road" }), [trip({ status: "on_road" }), done]);
    await open(<DriverTodayScreen />, DRIVER, "tile-day-close");
    await tap("tile-day-close");
    expect(screen.getByTestId("day-unfinished")).toBeInTheDocument();
    expect(screen.queryByTestId("confirm-day-close")).toBeNull();
  });

  test("more hours on a paused object → the reason is asked, kept with „над 8 ч.“ (Р203)", async () => {
    await open(<DriverTodayScreen />, DRIVER, "tile-day-close");
    await tap("tile-day-close");
    refuse(422, { error_code: "PROJECT_PAUSED_REASON_REQUIRED", project_id: "p1", message: "Обектът е временно спрян от 21.12.2026." });
    await tap("confirm-day-close");
    expect(screen.getByTestId("day-paused")).toHaveTextContent("Обект А");
    expect(screen.getByTestId("day-paused")).toHaveTextContent("временно спрян от 21.12.2026");
    expect(screen.getByTestId("confirm-day-close")).toBeDisabled();
    fireEvent.change(screen.getByTestId("pause-reason"), { target: { value: " взех материала обратно " } });
    refuse(400, { error_code: "OVER_8_CONFIRM_REQUIRED", message: "x" });
    await tap("confirm-day-close");
    expect(posted().body).toEqual({ pause_reason: "взех материала обратно" });
    API.post.mockResolvedValueOnce({ data: { report: { total_hours: 9 } } });
    await tap("confirm-over-8");
    expect(posted().body).toEqual({ pause_reason: "взех материала обратно", over_8_confirmed: true });
    expect(screen.getByTestId("day-closed")).toBeInTheDocument();
  });

  test("two paused objects at the first close → one question names both (fix-03e)", async () => {
    await open(<DriverTodayScreen />, DRIVER, "tile-day-close");
    await tap("tile-day-close");
    refuse(422, { error_code: "PROJECT_PAUSED_REASON_REQUIRED", project_id: "p1", message: "Обектът е временно спрян от 21.12.2026.",
      paused_projects: [{ project_id: "p1", message: "Обектът е временно спрян от 21.12.2026." }, { project_id: "p2", message: "Обектът е временно спрян от 18.12.2026." }] });
    await tap("confirm-day-close");
    const box = screen.getByTestId("day-paused");
    expect(box).toHaveTextContent("Обект А");
    expect(box).toHaveTextContent("от 21.12.2026");
    expect(box).toHaveTextContent("от 18.12.2026");
    expect(screen.getAllByTestId("pause-reason")).toHaveLength(1);
    fireEvent.change(screen.getByTestId("pause-reason"), { target: { value: "прибрах скелето" } });
    API.post.mockResolvedValueOnce({ data: { report: { total_hours: 3 } } });
    await tap("confirm-day-close");
    expect(posted().body).toEqual({ pause_reason: "прибрах скелето" });
    expect(screen.getByTestId("day-closed")).toBeInTheDocument();
  });

  test("Часове, Минали доставки, Фактури", async () => {
    const late = { ...done, id: "tr2", trip_number: "TR-2", lines: [tl({ line_id: "l9", source: sup, material_name: "Лепило", qty_loaded: 3, load_status: "ok", stage: "arrived" })] };
    const shot = { ...done, id: "tr3", trip_number: "TR-3", invoice_file_ids: ["f1"], lines: [tl({ line_id: "l8", source: sup, material_name: "Грунд", qty_loaded: 1, load_status: "ok", stage: "accepted", qty_accepted: 1 })] };
    routes["/deliveries/my"] = my(null, [late, shot]);
    await open(<DriverHoursScreen />, DRIVER, "hours-today");
    expect(screen.getByTestId("hours-total")).toHaveTextContent("4 ч 00 мин");
    await open(<DriverHistoryScreen />, DRIVER, "past-tr2");
    expect(screen.getByTestId("past-tr2")).toHaveTextContent("Чака приемане");
    expect(screen.getByTestId("past-tr3")).toHaveTextContent("прието 1 бр");
    await open(<DriverInvoicesScreen />, DRIVER, "invoice-trip-tr3");
    expect(screen.getByTestId("missing-tr2")).toHaveTextContent("без снимка на фактурата");
    API.post.mockResolvedValueOnce({ data: { trip: late } });
    await tap("missing-photo-tr2");
    expect(posted()).toMatchObject({ url: "/deliveries/tr2/invoice", body: { file_ids: ["photo-1"] } });
  });
});

// ── the technician accepts ────────────────────────────────────────────────────────────
describe("Приемане (Р180, Р186)", () => {
  const card = { trip_id: "tr1", trip_number: "TR-1", driver_name: "Шофьор Проба", project_id: "p1", unloaded_at: "x", lines: [
    tl({ line_id: "l1", material_name: "Гипсокартон", stage: "arrived", qty_loaded: 10, dispatch_movement_id: "m1" }),
    tl({ line_id: "l2", material_name: "Профил", stage: "arrived", qty_loaded: 4, dispatch_movement_id: "m2" })] };
  beforeEach(() => { routes["/deliveries/to-accept"] = [card]; routes["/material-requests"] = []; });

  test("✓ Има го with fewer, ✗ Няма го → what was counted is sent; nothing is accepted by itself", async () => {
    await open(<DeliveriesScreen />, TECH, "accept-tr1-p1");
    expect(screen.getByTestId("accept-tr1-p1")).toHaveTextContent("Обект А");
    await tap("open-tr1-p1");
    expect(screen.getByTestId("accept-btn")).toBeDisabled();
    await tap("has-l1");
    await slide("counted-l1-slider", 8);
    expect(screen.getByTestId("accept-btn")).toBeDisabled();
    await tap("hasnt-l2");
    expect(screen.getByTestId("short-note")).toHaveTextContent("собственика");
    expect(screen.getByTestId("accept-photo")).toHaveAttribute("data-context", "materialRequest:r1");
    API.post.mockResolvedValueOnce({ data: {} });
    await tap("accept-btn");
    expect(posted().url).toBe("/deliveries/tr1/stops/p1/accept");
    expect(posted().body).toEqual({ lines: [{ request_id: "r1", line_id: "l1", qty: 8 }, { request_id: "r1", line_id: "l2", qty: 0 }] });
    expect(screen.getByTestId("accepted-note")).toHaveTextContent("Разликата чака решение");
  });

  test("a notice opens its own delivery; an old notice says it no longer waits", async () => {
    const other = { ...card, project_id: "p2", lines: [tl({ line_id: "l9", request_id: "r9", project_id: "p2", material_name: "Лепило", stage: "arrived", qty_loaded: 1, dispatch_movement_id: "m9" })] };
    routes["/deliveries/to-accept"] = [card, other];
    mockSearch = "trip=tr1&project=p2";
    await open(<DeliveriesScreen />, TECH, "accept-sheet");
    expect(screen.getByTestId("count-l9")).toBeInTheDocument();
    expect(screen.queryByTestId("count-l1")).toBeNull();
    routes["/deliveries/to-accept"] = [card];                                        // accepted → does not open again
    await tap("has-l9");
    API.post.mockResolvedValueOnce({ data: {} });
    await tap("accept-btn");
    expect(screen.queryByTestId("accept-sheet")).toBeNull();
    expect(screen.getByTestId("accepted-note")).toBeInTheDocument();
    cleanup();
    await open(<DeliveriesScreen />, TECH, "delivery-gone");
    expect(screen.getByTestId("delivery-gone")).toHaveTextContent("вече не чака приемане");
    cleanup();
    routes["/deliveries/to-accept"] = [card, other];                                 // only the trip: two objects → the person picks
    mockSearch = "trip=tr1";
    await open(<DeliveriesScreen />, TECH, "accept-tr1-p2");
    expect(screen.queryByTestId("accept-sheet")).toBeNull();
    cleanup();
    mockSearch = "request=r9";
    await open(<DeliveriesScreen />, TECH, "count-l9");
  });

  test("field_warehouse_rights false: said before the press; the owner may still accept", async () => {
    await open(<DeliveriesScreen />, { ...TECH, field_warehouse_rights: false }, "accept-tr1-p1");
    await tap("open-tr1-p1");
    await tap("all-here");
    expect(screen.getByTestId("rights-off")).toHaveTextContent("нямаш право да приемаш");
    expect(screen.getByTestId("accept-btn")).toBeDisabled();
    cleanup();
    await open(<DeliveriesScreen />, OWNER, "accept-tr1-p1");
    await tap("open-tr1-p1");
    await tap("all-here");
    expect(screen.getByTestId("accept-btn")).toBeEnabled();
  });

  test("the driver opens the address by hand → one sentence, no list, no button", async () => {
    await open(<DeliveriesScreen />, DRIVER, "deliveries-forbidden");
    expect(screen.getByTestId("deliveries-forbidden")).toHaveTextContent("Приема техникът");
    expect(API.get).not.toHaveBeenCalled();
  });

  test("goods the technician took himself go to the request, not to a trip", async () => {
    routes["/deliveries/to-accept"] = [{ trip_id: null, request_id: "r5", request_number: "MR-5", project_id: "p1", lines: [{ id: "l1", material_name: "Лепило", unit: "чувал", qty_loaded: 2, stage: "arrived" }] }];
    routes["/material-requests"] = [{ id: "r5", project_id: "p1", project_name: "Обект А", source: sup, lines: [] }];
    await open(<DeliveriesScreen />, TECH, "accept-r5");
    await tap("open-r5");
    await tap("has-l1");
    API.post.mockResolvedValueOnce({ data: {} });
    await tap("accept-btn");
    expect([posted().url, posted().body]).toEqual(["/material-requests/r5/accept", { lines: [{ line_id: "l1", qty: 2 }] }]);
  });
});
