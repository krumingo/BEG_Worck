/**
 * R169 PR-A (FLOW-021, FLOW-004) — the subcontractor chain is reachable from the screen:
 *   №5 a draft package gets lines: "Редове от оферта" (POST …/lines-from-offer/{offer})
 *      and lines typed by hand (POST …/lines);
 *   №4 "Акт" opens the act dialog: quantity per package line → POST /subcontractor-acts,
 *      then "Потвърди" → POST /subcontractor-acts/{id}/confirm;
 *   №14 "Актове" shows contracted / acted / remaining per offer line
 *      (GET /client-acts/remaining/{project}); a refusal hides only that table.
 * The request bodies follow backend/app/routes/subcontractors.py as it is on main.
 */
import React from "react";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";

// jest 27 cannot load react-router-dom 7 (see MasterDataRoute.test.js): the two hooks stand in.
jest.mock("react-router-dom", () => ({ __esModule: true,
  useParams: () => ({ projectId: "p1" }), useNavigate: () => jest.fn() }), { virtual: true });

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockDelete = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (...a) => mockGet(...a), post: (...a) => mockPost(...a),
    put: jest.fn(), delete: (...a) => mockDelete(...a),
  },
}));

// eslint-disable-next-line import/first
import ProjectOperationsPage, { subcontractorError } from "@/pages/ProjectOperationsPage";

const PROJECT = { id: "p1", code: "01406", name: "Тестов обект" };
const SUB = { id: "s1", name: "Бригада А" };
const OFFER = { id: "o1", project_id: "p1", offer_no: "OF-0001", status: "Accepted", total: 1000 };
const DRAFT_PKG = { id: "k1", package_no: "SP-0001", title: "WC офис", subcontractor_id: "s1",
                    status: "draft", contract_total: 0, certified_total: 0, paid_total: 0 };
const CONF_PKG = { id: "k2", package_no: "SP-0002", title: "Плочки", subcontractor_id: "s1",
                   status: "confirmed", contract_total: 600, certified_total: 0, paid_total: 0 };
const LINE = { id: "l1", activity_name: "Плочки 30/60", unit: "m2", assigned_qty: 26,
               certified_qty: 20, remaining_qty: 6, subcontract_unit_price: 10, subcontract_total: 260 };
const LINE2 = { id: "l2", activity_name: "Фугиране", unit: "m2", assigned_qty: 10,
                certified_qty: 0, remaining_qty: 10, subcontract_unit_price: 0, subcontract_total: 0 };
const REMAINING = {
  project_id: "p1", lines: [
    { offer_id: "o1", offer_no: "OF-0001", version: 1, offer_line_id: "ol1",
      activity_name: "Пожарни преминавания", unit: "бр", contracted_qty: 85, acted_qty: 72,
      remaining_qty: 13, remaining_value: 130, over_acted: false, acting_blocked: null },
  ],
  acted_on_superseded_versions: [],
};

function serve({ packages = [DRAFT_PKG], subActs = [], pkgLines = {}, remaining = REMAINING } = {}) {
  mockGet.mockImplementation((url) => {
    if (url === "/projects/p1") return Promise.resolve({ data: PROJECT });
    if (url === "/subcontractors") return Promise.resolve({ data: [SUB] });
    if (url.startsWith("/subcontractor-packages?")) return Promise.resolve({ data: packages });
    if (url.startsWith("/subcontractor-packages/")) {
      const id = url.split("/")[2];
      const pkg = packages.find(p => p.id === id);
      return Promise.resolve({ data: { ...pkg, lines: pkgLines[id] || [] } });
    }
    if (url.startsWith("/subcontractor-acts")) return Promise.resolve({ data: subActs });
    if (url.startsWith("/client-acts/remaining/")) {
      return remaining instanceof Error ? Promise.reject(remaining) : Promise.resolve({ data: remaining });
    }
    if (url === "/offers") return Promise.resolve({ data: [OFFER] });
    return Promise.resolve({ data: [] });
  });
}

function renderPage() {
  return render(<ProjectOperationsPage />);
}

beforeEach(() => {
  jest.clearAllMocks();
  window.alert = jest.fn();
});

// ── №5: lines of a draft package ────────────────────────────────────────────────
test("a draft package has 'Редове'; 'Редове от оферта' posts lines-from-offer of the accepted offer", async () => {
  serve();
  mockPost.mockResolvedValue({ data: { ok: true, count: 1 } });
  renderPage();
  fireEvent.click(await screen.findByTestId("pkg-lines-0"));
  const dialog = await screen.findByTestId("pkg-lines-dialog");
  await within(dialog).findByTestId("pkg-no-lines");
  expect(within(dialog).getByTestId("lines-offer-select").value).toBe("o1");
  fireEvent.click(within(dialog).getByTestId("lines-from-offer-btn"));
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  expect(mockPost.mock.calls[0][0]).toBe("/subcontractor-packages/k1/lines-from-offer/o1");
  // the dialog reloads the package after the write
  await waitFor(() => expect(
    mockGet.mock.calls.filter(c => c[0] === "/subcontractor-packages/k1").length).toBeGreaterThanOrEqual(2));
});

test("lines typed by hand are posted to …/lines with the backend's field names", async () => {
  serve();
  mockPost.mockResolvedValue({ data: { ok: true, count: 1 } });
  renderPage();
  fireEvent.click(await screen.findByTestId("pkg-lines-0"));
  const dialog = await screen.findByTestId("pkg-lines-dialog");
  await within(dialog).findByTestId("pkg-no-lines");
  expect(within(dialog).getByTestId("save-lines-btn")).toBeDisabled();
  fireEvent.change(within(dialog).getByTestId("new-line-name-0"), { target: { value: "Гипсокартон стена" } });
  fireEvent.change(within(dialog).getByTestId("new-line-qty-0"), { target: { value: "120" } });
  fireEvent.change(within(dialog).getByTestId("new-line-price-0"), { target: { value: "9" } });
  fireEvent.change(within(dialog).getByTestId("new-line-sale-0"), { target: { value: "14.5" } });
  fireEvent.click(within(dialog).getByTestId("save-lines-btn"));
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  expect(mockPost.mock.calls[0][0]).toBe("/subcontractor-packages/k1/lines");
  expect(mockPost.mock.calls[0][1]).toEqual({ lines: [{
    activity_name: "Гипсокартон стена", unit: "m2", assigned_qty: 120,
    subcontract_unit_price: 9, sale_unit_price: 14.5 }] });
});

test("a line with subcontract price 0 is flagged; 'Потвърди наряда' needs at least one line", async () => {
  serve({ pkgLines: { k1: [LINE2] } });
  renderPage();
  fireEvent.click(await screen.findByTestId("pkg-lines-0"));
  const dialog = await screen.findByTestId("pkg-lines-dialog");
  await within(dialog).findByTestId("pkg-line-0");
  expect(within(dialog).getByTestId("pkg-zero-price-warning")).toBeInTheDocument();
  expect(within(dialog).getByTestId("lines-confirm-pkg-btn")).toBeEnabled();
});

test("a draft line can be removed (DELETE /subcontractor-package-lines/{id})", async () => {
  serve({ pkgLines: { k1: [LINE2] } });
  mockDelete.mockResolvedValue({ data: { ok: true } });
  renderPage();
  fireEvent.click(await screen.findByTestId("pkg-lines-0"));
  const dialog = await screen.findByTestId("pkg-lines-dialog");
  fireEvent.click(await within(dialog).findByTestId("pkg-line-remove-0"));
  await waitFor(() => expect(mockDelete).toHaveBeenCalledWith("/subcontractor-package-lines/l2"));
});

test("the backend refusal is shown in Bulgarian", async () => {
  serve();
  mockPost.mockRejectedValue({ response: { data: { detail: "No lines provided" } } });
  renderPage();
  fireEvent.click(await screen.findByTestId("pkg-lines-0"));
  const dialog = await screen.findByTestId("pkg-lines-dialog");
  await within(dialog).findByTestId("pkg-no-lines");
  fireEvent.click(within(dialog).getByTestId("lines-from-offer-btn"));
  await waitFor(() => expect(window.alert).toHaveBeenCalled());
  expect(window.alert.mock.calls[0][0]).toMatch(/свободно количество/);
});

// ── №4: act of a subcontractor ──────────────────────────────────────────────────
test("'Акт' opens the act dialog; the act posts package_line_id + current_certified_qty", async () => {
  serve({ packages: [CONF_PKG], pkgLines: { k2: [LINE, LINE2] } });
  mockPost.mockResolvedValue({ data: { id: "a1", act_no: "SA-0001", status: "draft", certified_total: 60 } });
  renderPage();
  fireEvent.click(await screen.findByTestId("new-act-0"));
  const dialog = await screen.findByTestId("new-act-dialog");
  await within(dialog).findByTestId("act-line-0");
  expect(within(dialog).getByTestId("save-act-btn")).toBeDisabled();
  fireEvent.change(within(dialog).getByTestId("act-qty-0"), { target: { value: "6" } });
  expect(within(dialog).getByTestId("act-total")).toHaveTextContent("60.00 €");
  fireEvent.click(within(dialog).getByTestId("save-act-btn"));
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  expect(mockPost.mock.calls[0][0]).toBe("/subcontractor-acts");
  expect(mockPost.mock.calls[0][1]).toMatchObject({
    package_id: "k2", lines: [{ package_line_id: "l1", current_certified_qty: 6 }] });
  // the new draft act can be confirmed from the same dialog
  fireEvent.click(await within(dialog).findByTestId("created-act-confirm-btn"));
  fireEvent.click(await screen.findByTestId("confirm-action-btn"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(2));
  expect(mockPost.mock.calls[1][0]).toBe("/subcontractor-acts/a1/confirm");
});

test("a quantity over the remaining blocks 'Запиши акта'", async () => {
  serve({ packages: [CONF_PKG], pkgLines: { k2: [LINE] } });
  renderPage();
  fireEvent.click(await screen.findByTestId("new-act-0"));
  const dialog = await screen.findByTestId("new-act-dialog");
  await within(dialog).findByTestId("act-line-0");
  fireEvent.change(within(dialog).getByTestId("act-qty-0"), { target: { value: "7" } });
  expect(within(dialog).getByTestId("act-over-remaining")).toBeInTheDocument();
  expect(within(dialog).getByTestId("save-act-btn")).toBeDisabled();
});

test("a package with a draft act asks to confirm it before a new act", async () => {
  const draft = { id: "a9", package_id: "k2", act_no: "SA-0009", status: "draft", certified_total: 50, act_date: "2026-12-01" };
  serve({ packages: [CONF_PKG], subActs: [draft], pkgLines: { k2: [LINE] } });
  renderPage();
  fireEvent.click(await screen.findByTestId("new-act-0"));
  const dialog = await screen.findByTestId("new-act-dialog");
  expect(within(dialog).getByTestId("sub-act-draft-pending")).toBeInTheDocument();
  expect(within(dialog).queryByTestId("save-act-btn")).not.toBeInTheDocument();
});

test("the acts table confirms a draft subcontractor act", async () => {
  const draft = { id: "a9", package_id: "k2", act_no: "SA-0009", status: "draft", certified_total: 50, act_date: "2026-12-01" };
  serve({ packages: [CONF_PKG], subActs: [draft] });
  mockPost.mockResolvedValue({ data: { ...draft, status: "confirmed" } });
  renderPage();
  fireEvent.click(await screen.findByTestId("confirm-sub-act-0"));
  fireEvent.click(await screen.findByTestId("confirm-action-btn"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/subcontractor-acts/a9/confirm", {}));
});

// ── №14: contracted / acted / remaining per offer line ───────────────────────────
async function openClientActsTab() {
  const trigger = await screen.findByRole("tab", { name: /Актове/ });
  fireEvent.mouseDown(trigger, { button: 0, ctrlKey: false });
  fireEvent.click(trigger);
}

test("'Актове' shows contracted / acted / remaining per offer line", async () => {
  serve();
  renderPage();
  await openClientActsTab();
  const table = await screen.findByTestId("client-act-remaining");
  expect(within(table).getByText("Пожарни преминавания")).toBeInTheDocument();
  expect(within(table).getByTestId("remaining-qty-0")).toHaveTextContent("13");
  expect(mockGet).toHaveBeenCalledWith("/client-acts/remaining/p1");
});

test("a refused remaining read hides only that table", async () => {
  serve({ remaining: Object.assign(new Error("403"), { response: { status: 403 } }) });
  renderPage();
  await openClientActsTab();
  await screen.findByTestId("new-client-act-btn");
  await waitFor(() => expect(mockGet).toHaveBeenCalledWith("/client-acts/remaining/p1"));
  expect(screen.queryByTestId("client-act-remaining")).not.toBeInTheDocument();
});

test("several accepted versions: no remainder, a warning instead", async () => {
  serve({ remaining: { ...REMAINING, lines: [{ ...REMAINING.lines[0], acting_blocked: "OFFER_VERSION_LINEAGE_UNKNOWN", remaining_qty: null, remaining_value: null }] } });
  renderPage();
  await openClientActsTab();
  const table = await screen.findByTestId("client-act-remaining");
  expect(within(table).getByTestId("remaining-qty-0")).toHaveTextContent("няма");
  expect(within(table).getByTestId("remaining-blocked")).toBeInTheDocument();
});

test("subcontractorError keeps unknown texts and objects' message", () => {
  expect(subcontractorError({ message: "Нещо" })).toBe("Нещо");
  expect(subcontractorError("Some other")).toBe("Some other");
  expect(subcontractorError(undefined)).toBe("Грешка");
  expect(subcontractorError("Certification exceeds remaining: Плочки remaining=6, requested=7"))
    .toBe("Количеството надвишава остатъка: Плочки remaining=6, requested=7");
});
