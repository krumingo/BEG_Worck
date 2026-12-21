/**
 * RC90 WP-06 — lib/portal/deliveries.js: the rules the screens share, the refusals, the
 * Idempotency-Key, and the texts (every key used by the screens exists in bg and en).
 */
import fs from "fs";
import path from "path";

jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));

import API from "@/lib/api";
import * as D from "@/lib/portal/deliveries";
import wh from "@/lib/warehouseCanonicalAccess.json";
import bgBase from "@/i18n/bg.json";
import enBase from "@/i18n/en.json";
import bg from "@/i18n/parts/wp-06.bg.json";
import en from "@/i18n/parts/wp-06.en.json";
import wp05bg from "@/i18n/parts/wp-05.bg.json";
import { mergeDeep } from "@/i18n/parts";

const t = (k) => k;
const refusal = (status, detail) => ({ response: { status, data: { detail } } });
beforeEach(() => { API.get.mockReset(); API.post.mockReset(); localStorage.clear(); });

describe("requests", () => {
  test("the four office groups; a legacy submitted request waits", () => {
    expect(["draft", "submitted", "wait", "approved", "part", "done", "rejected", "cancelled"].map((status) => D.bucketOf({ status })))
      .toEqual(["wait", "wait", "wait", "progress", "progress", "done", "refused", "refused"]);
  });

  test("the step bar shows the slowest line", () => {
    const req = (stages) => ({ status: "in_progress", lines: stages.map((stage) => ({ stage })) });
    expect(D.requestStep({ status: "wait" })).toBe(0);
    expect(D.requestStep(req(["recv", "road"]))).toBe(2);
    expect(D.requestStep(req(["arrived", "recv"]))).toBe(3);
    expect(D.requestStep({ status: "done", lines: [] })).toBe(4);
  });

  test("by object: arrived LINES of all lines, a refused request does not count", () => {
    const g = D.groupByProject([
      { project_id: "p1", project_name: "А", status: "in_progress", lines: [{ qty_requested: 3, qty_fulfilled: 3 }, { qty_requested: 200, qty_fulfilled: 199 }] },
      { project_id: "p1", project_name: "А", status: "rejected", lines: [{ qty_requested: 1 }] }]);
    expect(g).toHaveLength(1);
    expect([g[0].arrived, g[0].lines, g[0].progress, g[0].refused]).toEqual([1, 2, 1, 1]);
  });

  test("a typed quantity: comma, dot, rubbish", () => {
    expect(["2,5", "2.5", " 12 ", "0", "-1", "", "abc", "1e3"].map(D.parseQty)).toEqual([2.5, 2.5, 12, null, null, null, null, null]);
  });

  test("the body of a new request: an empty extra row is dropped, a half-filled one is named", () => {
    const lines = [{ name: "Гипсокартон", qty: "12", unit: "бр" }, { name: "", qty: "", unit: "бр" }, { name: "Лепило", qty: "2,5", unit: "чувал" }];
    expect(D.buildRequest({ projectId: "p1", neededWhen: "tomorrow", lines }).body).toEqual({
      project_id: "p1", needed_when: "tomorrow", source_channel: "portal", lines: [
        { material_name: "Гипсокартон", qty: 12, unit: "бр" }, { material_name: "Лепило", qty: 2.5, unit: "чувал" }] });
    expect(D.buildRequest({ projectId: "", lines }).problem).toBe("project");
    expect(D.buildRequest({ projectId: "p1", lines: [lines[0], { name: "X", qty: "" }] })).toEqual({ problem: "qty", line: 1 });
    expect(D.buildRequest({ projectId: "p1", lines: [{ name: "", qty: "" }] })).toEqual({ problem: "name", line: 0 });
  });
});

describe("kilometres and links (fix-06)", () => {
  test("kilometres: whole numbers only; the trip's own reading is not „the last one“", () => {
    expect([D.parseKm("120 300"), D.parseKm("12.5"), D.parseKm(""), D.parseKm("-3"), D.parseKm("9999999")]).toEqual([120300, null, null, null, null]);
    expect(D.lastKm({ km: 500 }, { km_start: 500 })).toBeNull();
    expect(D.lastKm({ km: 500 }, {})).toBe(500);
    expect(D.lastKm({}, {})).toBeNull();
    expect(D.kmProblem({ km_start: 100 }, "end", 99, null)).toBe("order");
    expect(D.kmProblem({ km_end: 100 }, "start", 101, null)).toBe("order");
    expect(D.kmProblem({}, "start", 99, 100)).toBe("low");
    expect(D.kmProblem({}, "start", 100, 100)).toBeNull();
  });

  test("the address of one delivery and what it finds", () => {
    expect(D.deliveryLink({ trip: "t1", project: "p1" })).toBe("/portal/delivery?trip=t1&project=p1");
    const cards = [{ trip_id: "t1", project_id: "p1", lines: [{ request_id: "r1" }] }, { trip_id: "t1", project_id: "p2", lines: [{ request_id: "r2" }] }, { request_id: "r3", lines: [] }];
    expect(D.wantedCards(cards, { trip: "t1" })).toHaveLength(2);
    expect(D.wantedCards(cards, { trip: "t1", project: "p2" })).toEqual([cards[1]]);
    expect(D.wantedCards(cards, { request: "r3" })).toEqual([cards[2]]);
    expect(D.wantedCards(cards, { trip: "x" })).toEqual([]);
  });
});

describe("loading (Р187)", () => {
  const line = { request_id: "r1", line_id: "l1", qty_planned: 10 };
  test("loaded / partly / missing", () => {
    expect(D.buildLoad(line, { status: "ok", qty: 7 }).body).toEqual({ request_id: "r1", line_id: "l1", status: "ok", qty: 7, file_ids: [] });
    expect(D.buildLoad(line, { status: "ok", qty: 99 }).body.qty).toBe(10);
    expect(D.buildLoad(line, { status: "ok", qty: 0 }).problem).toBe("loaded_zero");
    expect(D.buildLoad(line, { status: "miss" }).body.status).toBe("miss");
  });
  test("damaged needs a photo; the good ones never exceed the rest", () => {
    expect(D.buildLoad(line, { status: "dmg", qtyBad: 2, qty: 8 }).problem).toBe("photo");
    expect(D.buildLoad(line, { status: "dmg", qtyBad: 2, qty: 10, fileIds: ["f1"] }).body)
      .toEqual({ request_id: "r1", line_id: "l1", status: "dmg", qty_bad: 2, qty_loaded: 8, file_ids: ["f1"] });
    expect(D.buildLoad(line, { status: "wrong", qtyBad: 0, qty: 1 }).problem).toBe("bad_zero");
    expect(D.buildLoad(line, { status: "wrong", qtyBad: 1, qty: 9 }).body.qty_bad).toBe(1);
  });
  test("the invoice photo is asked only for loaded supplier goods", () => {
    const sup = (qty_loaded, ids) => ({ invoice_file_ids: ids, lines: [{ source: { type: "supplier" }, qty_loaded }] });
    expect(D.invoiceMissing(sup(3))).toBe(true);
    expect(D.invoiceMissing(sup(0))).toBe(false);
    expect(D.invoiceMissing(sup(3, ["f"]))).toBe(false);
    expect(D.invoiceMissing({ lines: [{ source: { type: "warehouse" }, qty_loaded: 5 }] })).toBe(false);
  });
  test("grouped by where it is loaded", () => {
    const g = D.groupBySource([{ source: { type: "warehouse", warehouse_id: "w" } }, { source: { type: "supplier", supplier_id: "s" } }, { source: { type: "warehouse", warehouse_id: "w" } }]);
    expect(g.map((x) => [x.key, x.lines.length])).toEqual([["w:w", 2], ["s:s", 1]]);
  });
});

test("the driver's day: only today's finished trips, minutes per object", () => {
  const trips = [
    { work_date: "2026-12-21", status: "done", minutes: 90, day_closed_at: "x", day_report: { total_hours: 1.5 }, allocation: [{ project_id: "a", minutes: 45 }, { project_id: "b", minutes: 45 }] },
    { work_date: "2026-12-21", status: "on_road", minutes: 0 },
    { work_date: "2026-12-20", status: "done", minutes: 500, allocation: [{ project_id: "a", minutes: 500 }] }];
  const d = D.driverDay(trips, "2026-12-21");
  expect(d.minutes).toBe(90);
  expect(d.perProject).toEqual([{ project_id: "a", minutes: 45 }, { project_id: "b", minutes: 45 }]);
  expect(d.closed).toBe(true);
  expect(D.driverDay([], "2026-12-21").closed).toBe(false);
});

describe("acceptance (Р180)", () => {
  const card = { trip_id: "t1", project_id: "p1", lines: [{ request_id: "r1", line_id: "l1", qty_loaded: 5 }, { request_id: "r2", line_id: "l1", qty_loaded: 3 }] };
  test("nothing is accepted by itself; every line is said; 'Няма го' = 0", () => {
    expect(D.buildAcceptance(card, {}).problem).toBe("undecided");
    expect(D.buildAcceptance(card, { "r1:l1": { has: true } }).problem).toBe("undecided");
    expect(D.buildAcceptance(card, { "r1:l1": { has: true, qty: 4 }, "r2:l1": { has: false } }, { note: " ок ", fileIds: ["f"] }).body)
      .toEqual({ lines: [{ request_id: "r1", line_id: "l1", qty: 4 }, { request_id: "r2", line_id: "l1", qty: 0 }], note: "ок", file_ids: ["f"] });
    expect(D.buildAcceptance(card, { "r1:l1": { has: true, qty: 0 }, "r2:l1": { has: false } }).problem).toBe("zero");
  });
  test("goods the technician took: the line id only", () => {
    expect(D.buildAcceptance({ request_id: "r1", lines: [{ id: "l1", qty_loaded: 5 }] }, { "r1:l1": { has: true } }).body)
      .toEqual({ lines: [{ line_id: "l1", qty: 5 }] });
  });
});

describe("field warehouse rights (/auth/me field_warehouse_rights)", () => {
  const driver = (on) => ({ id: "d", role: "Driver", field_warehouse_rights: on });
  const tech = (on) => ({ id: "t", role: "Technician", field_warehouse_rights: on });
  const w = { lines: [{ source: { type: "warehouse" }, qty_loaded: 2 }] };
  test("the mirror file still names the actions this module asks for", () => {
    const text = JSON.stringify(wh);
    for (const a of ["warehouse.dispatch_to_project", "warehouse.accept_delivery", "warehouse.receive_from_supplier_to_project"]) expect(text).toContain(a);
  });
  test("the driver: warehouse goods need the right, supplier goods and an all-missing trip do not", () => {
    expect(D.canDepart(driver(false), w)).toBe(false);
    expect(D.canDepart(driver(true), w)).toBe(true);
    expect(D.canDepart(driver(false), { lines: [{ source: { type: "supplier" }, qty_loaded: 2 }] })).toBe(true);
    expect(D.canDepart(driver(false), { lines: [{ source: { type: "warehouse" }, qty_loaded: 0 }] })).toBe(true);
  });
  test("the technician: the right is needed, except to say that nothing came", () => {
    const line = { source: { type: "warehouse" }, dispatch_movement_id: "m", counted: 2 };
    expect(D.canAccept(tech(false), [line])).toBe(false);
    expect(D.canAccept(tech(true), [line])).toBe(true);
    expect(D.canAccept(tech(false), [{ ...line, counted: 0 }])).toBe(true);
    expect(D.canAccept({ id: "o", role: "Owner" }, [line])).toBe(true);
  });
  test("the driver never accepts, with or without the right (Р186)", () => {
    expect(D.canAccept(driver(true), [{ counted: 0 }])).toBe(false);
    expect(D.canAcceptRole("Driver")).toBe(false);
  });
});

describe("refusals", () => {
  test("a known code → our text; a Bulgarian server text → as it is; English → a general one", () => {
    expect(D.refusalText({}, t)).toBe("wp06.err.offline");
    expect(D.refusalText(refusal(403, { error_code: "PERMISSION_DENIED", message: "no" }), t)).toBe("wp06.err.PERMISSION_DENIED");
    expect(D.refusalText(refusal(409, { error_code: "LINE_TAKEN" }), t)).toBe("wp06.err.LINE_TAKEN");
    expect(D.refusalText(refusal(400, "Няма часове за деня."), t)).toBe("Няма часове за деня.");
    expect(D.refusalText(refusal(409, { error_code: "LEG_IN_FLIGHT", message: "Още пътува" }), t)).toBe("Още пътува");
    expect(D.refusalText(refusal(403, "Forbidden"), t)).toBe("wp06.err.forbidden");
    expect(D.refusalText(refusal(500, "Internal"), t)).toBe("wp06.err.generic");
  });
  test("the lines a refusal names", () => {
    expect(D.refusalLines(refusal(422, { error_code: "ITEM_ID_REQUIRED", line_ids: ["l1"] }))).toEqual(["l1"]);
    expect(D.refusalLines({})).toEqual([]);
  });
});

test("the same tap after a lost connection carries the same key; after an answer — a new one", async () => {
  const send = D.createWriter();
  const key = (i) => API.post.mock.calls[i][2].headers["Idempotency-Key"];
  API.post.mockRejectedValueOnce(new Error("offline")).mockRejectedValueOnce(refusal(503, "x"))
    .mockResolvedValueOnce({ data: { ok: 1 } }).mockRejectedValueOnce(refusal(409, { error_code: "LINE_TAKEN" })).mockResolvedValueOnce({ data: {} });
  await expect(send("/u", { a: 1 })).rejects.toThrow();
  await expect(send("/u", { a: 1 })).rejects.toBeTruthy();
  await expect(send("/u", { a: 1 })).resolves.toEqual({ ok: 1 });
  await expect(send("/u", { a: 1 })).rejects.toBeTruthy();
  await send("/u", { a: 1 });
  expect(key(0)).toBeTruthy();
  expect(key(1)).toBe(key(0));
  expect(key(2)).toBe(key(0));
  expect(key(3)).not.toBe(key(0));
  expect(key(4)).not.toBe(key(3));
});

test("the phone remembers the object names it has seen; the server's name wins", () => {
  D.rememberProjects([{ project_id: "p1", project_name: "Обект А" }, { id: "p2", name: "Обект Б", address_text: "ул. 1" }, { id: "r", project_id: "p3" }]);
  const names = D.knownProjects();
  expect(D.projectLabel("p1", names, t)).toBe("Обект А");
  expect(names.p2.address).toBe("ул. 1");
  expect(names.p3).toBeUndefined();
  expect(D.projectLabel("p1", names, t, { project_name: "Ново" })).toBe("Ново");
  localStorage.setItem("wp06.project_names", "[broken");
  expect(D.knownProjects()).toEqual({});
});

describe("texts", () => {
  const walk = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((f) => (f.name === "__tests__" ? []
    : f.isDirectory() ? walk(path.join(dir, f.name)) : f.name.endsWith(".js") ? [path.join(dir, f.name)] : []));
  const src = path.join(__dirname, "..", "..", "..");
  // only this package's folders: pages/portal also holds other packages' screens
  const files = [...["requests", "driver", "delivery"].flatMap((d) => walk(path.join(src, "pages", "portal", d))),
    path.join(src, "pages", "RequestsPage.js"), path.join(src, "lib", "portal", "deliveries.js")];
  const code = files.map((f) => fs.readFileSync(f, "utf8")).join("\n");
  const get = (dict, key) => key.split(".").reduce((o, k) => (o == null ? undefined : o[k]), dict);
  const all = { bg: mergeDeep(mergeDeep(bgBase, wp05bg), bg), en: mergeDeep(enBase, en) };

  test("every plain key exists in bg and en", () => {
    const keys = [...new Set([...code.matchAll(/"((?:wp06|nav)\.[A-Za-z0-9_.]+)"/g)].map((m) => m[1]))].filter((k) => k !== "wp06.project_names");
    expect(keys.length).toBeGreaterThan(150);
    for (const [lang, dict] of Object.entries(all)) expect([lang, keys.filter((k) => typeof get(dict, k) !== "string")]).toEqual([lang, []]);
  });

  test("every built key exists for every value it can get", () => {
    const stages = ["pick", "load", "road", "arrived", "rest", "recv", "closed", "mine"];
    const tabs = ["wait", "progress", "done", "problem", "refused", "all"];
    const built = [
      ...D.NEEDED_WHEN.flatMap((w) => [`when.${w}`, `when_cap.${w}`]), ...D.UNITS.map((u) => `unit.${u}`),
      ...["ok", "part", "miss", "dmg", "wrong"].map((s) => `load.${s}`),
      ...["photo", "loaded_zero", "bad_zero", "status"].map((p) => `load.problem_${p}`),
      ...["pool", "driver", "technician_self"].map((m) => `mode.${m}`), ...["name", "qty", "project"].map((p) => `new.need_${p}`),
      ...stages.map((s) => `stage.${s}`), ...["asked", "approved", "loaded", "unloaded", "accepted"].map((s) => `step.${s}`),
      ...tabs.flatMap((k) => [`office.tab_${k}`, `office.empty_${k}`]), "today.car", "today.problem",
      ...["PRESENCE_REQUIRED_ON_OBJECT", "LABOR_LINE_EXISTS", "TRIP_UNFINISHED", "LINE_TAKEN", "TRIP_ON_ROAD", "REQUEST_CHANGED", "TRIP_CHANGED",
        "NEGATIVE_STOCK", "DRIVER_CANNOT_ACCEPT", "PHOTO_REQUIRED", "IDEMPOTENCY_IN_PROGRESS", "ITEM_ID_REQUIRED"].map((c) => `err.${c}`)];
    for (const dict of [bg, en]) expect(built.filter((k) => typeof get(dict.wp06, k) !== "string")).toEqual([]);
    const statuses = ["draft", "submitted", "wait", "approved", "in_progress", "part", "done", "rejected", "partially_fulfilled", "fulfilled", "cancelled"];
    expect(statuses.filter((s) => !get(wp05bg, `wp05.status.${s}`))).toEqual([]);
  });

  test("no money on these screens (Р182) and no person's name in the texts", () => {
    expect(JSON.stringify(bg)).not.toMatch(/€|лв|цена|Крум/i);
    expect(code).not.toMatch(/unit_price|total_amount|EUR|€/);
  });

  test("photos go only through the shared WP-10 uploader (BOT6-07)", () => {
    expect(code).not.toMatch(/type="file"|FormData|\/media\/upload/);
    expect(code).toMatch(/from "@\/components\/media"/);
  });
});
