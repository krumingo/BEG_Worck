// RC90 WP-08 — the client of the WP-07 receipts / accountable-money API and the WP-09
// reading (docs/ops/RC90_WP07_RECEIPTS_API.md). One place for the calls; the server decides.
import API from "@/lib/api";
import { idempotencyHeaders } from "@/lib/idempotency";
import { linkMedia } from "@/components/media/mediaApi";

const data = (p) => p.then((r) => r.data);
const enc = encodeURIComponent;

// ── receipts ───────────────────────────────────────────────────────
export const createReceipt = (body, key) => data(API.post("/receipts", body, idempotencyHeaders(key)));
export const updateReceipt = (id, body) => data(API.put(`/receipts/${enc(id)}`, body));
export const submitReceipt = (id, key) => data(API.post(`/receipts/${enc(id)}/submit`, {}, idempotencyHeaders(key)));
export const receiptFromIntake = (intakeId, body) => data(API.post(`/receipts/from-intake/${enc(intakeId)}`, body));
export const getReceipt = (id) => data(API.get(`/receipts/${enc(id)}`));
export const myReceipts = () => data(API.get("/receipts/my"));
export const receiptsInbox = (status = "submitted") => data(API.get("/receipts/inbox", { params: { status } }));
export const siteChecks = () => data(API.get("/receipts/site-checks"));
export const checkLine = (id, lineId, body, key) =>
  data(API.post(`/receipts/${enc(id)}/lines/${enc(lineId)}/check`, body, idempotencyHeaders(key)));
export const officeCheck = (id, lineId, body, key) =>
  data(API.post(`/receipts/${enc(id)}/lines/${enc(lineId)}/office-check`, body, idempotencyHeaders(key)));
export const approveReceipt = (id, body, key) => data(API.post(`/receipts/${enc(id)}/approve`, body, idempotencyHeaders(key)));
export const approveBatch = (ids, key) => data(API.post("/receipts/approve-batch", { receipt_ids: ids }, idempotencyHeaders(key)));
export const returnReceipt = (id, reason, key) => data(API.post(`/receipts/${enc(id)}/return`, { reason }, idempotencyHeaders(key)));
export const rejectReceipt = (id, reason, key) => data(API.post(`/receipts/${enc(id)}/reject`, { reason }, idempotencyHeaders(key)));

// ── AI reading (WP-09; off by default) ─────────────────────────────
export const aiAvailable = () => data(API.get("/ai/status")).then((d) => !!d?.available).catch(() => false);
/** Reads the stored original of the draft; the answer keeps it in `ai_reading`. */
export const readReceipt = (id) => data(API.post(`/ai/receipts/${enc(id)}/read`));

/** The photo belongs to the receipt (File Registry): its author and the finance roles open
 *  it. Never linked to the project — the sums on it are not for the technician (В8). */
export const linkPhoto = (mediaId, receiptId) => linkMedia(mediaId, "ocrIntake", receiptId);

// ── an OCR invoice of the office → the receipts flow ─────────────────
export const intakeFromMedia = (mediaId, projectId) => data(API.post("/ocr-invoice/from-media", { media_id: mediaId, project_id: projectId || null }));

// ── accountable money ──────────────────────────────────────────────
export const myAccountable = () => data(API.get("/accountable/my"));
export const confirmReceived = (transferId) => data(API.post(`/accountable/handovers/${enc(transferId)}/received`));
export const accountableAccounts = () => data(API.get("/accountable/accounts"));
export const accountableReport = (id) => data(API.get(`/accountable/accounts/${enc(id)}/report`));
export const issueMoney = (body, key) => data(API.post("/accountable/issue", body, idempotencyHeaders(key)));
/** → {status: 201 | 202, data}: 202 = waits for the second person (Р118, В11). */
export const reimburse = (id, body, key) =>
  API.post(`/accountable/accounts/${enc(id)}/reimburse`, body, idempotencyHeaders(key)).then((r) => ({ status: r.status, data: r.data }));
export const returnMoney = (id, body, key) => data(API.post(`/accountable/accounts/${enc(id)}/return`, body, idempotencyHeaders(key)));
export const settleAccount = (id, note, key) => data(API.post(`/accountable/accounts/${enc(id)}/settle`, { note }, idempotencyHeaders(key)));
/** The second person („друг човек“, Р118): only the server decides who may. */
export const approvePayment = (id, key) => data(API.post(`/payment-approvals/${enc(id)}/approve`, {}, idempotencyHeaders(key)));
export const paymentApprovals = (status) => data(API.get("/payment-approvals", { params: { status } }));

// ── lists the forms choose from ────────────────────────────────────
const items = (d) => (Array.isArray(d) ? d : d?.items || []);

/** Projects this person may choose (the server filters by the person's team). */
export const listProjects = () => data(API.get("/projects")).then(items)
  .then((rows) => rows.filter((p) => !p.status || ["Active", "Draft"].includes(p.status))
    .map((p) => ({ id: p.id, name: p.name || p.code || p.id, code: p.code || "" })));

const mineFirst = (rows) => rows.sort((a, b) => Number(b.mine) - Number(a.mine));
const CAR = /vehicle|car\b|van\b|truck|kola|автомобил|кола|бус|камион|пикап/i;
/** A server without the cars of WP-11: the asset units that look like a car, no kilometres. */
const carsByName = (userId) => data(API.get("/assets/units", { params: { page_size: 500 } })).then(items)
  .then((rows) => mineFirst(rows.filter((u) => CAR.test(`${u.item_type || ""} ${u.item_name || ""}`))
    .map((u) => ({ id: u.id, name: [u.item_name || u.name, u.inventory_no].filter(Boolean).join(" · ") || u.id,
      mine: u.location_type === "employee" && u.location_id === userId }))));
/** The company cars (WP-11, Р193), „mine“ first; `tracksKm` = the receipt may carry kilometres. */
export const listVehicles = (userId) => data(API.get("/assets/vehicles")).then(items)
  .then((rows) => mineFirst(rows.map((v) => ({ id: v.id, name: [v.name, v.plate].filter(Boolean).join(" · ") || v.id,
    mine: !!userId && v.holder_user_id === userId, tracksKm: true, km: v.km ?? null }))))
  .catch((err) => { if (err?.response?.status === 404) return carsByName(userId); throw err; });

export const myRequests = () => data(API.get("/material-requests", { params: { mine: true } })).then(items);
export const listPeople = () => data(API.get("/users")).then(items)
  .then((rows) => rows.filter((u) => u.is_active !== false)
    .map((u) => ({ id: u.id, role: u.role, name: personName(u) })));
export const personName = (u) => (u ? [u.first_name, u.last_name].filter(Boolean).join(" ") || u.name || "—" : "—");
/** Cash desks and banks of the firm — the personal accountable accounts are not among them. */
export const companyAccounts = () => data(API.get("/finance/accounts")).then(items)
  .then((rows) => rows.filter((a) => a.kind !== "accountable" && a.active !== false));
