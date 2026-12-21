// RC90 WP-08 — the office's box of receipts (Р196(4), В5): the photo, the buyer and the
// technician side by side; „✓ Одобри всичко“ is locked while a line is ⏳ / ⚠ / ✗. The
// approver is never the buyer (403 FOUR_EYES), except Крум's own receipt (Р198).
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useAuth } from "@/contexts/AuthContext";
import { MediaThumb } from "@/components/media";
import { apiErrorText, createIdempotencyHolder } from "@/lib/idempotency";
import { useNames } from "./AccountableReport";
import { inferVat, lineAmounts, NET } from "./receiptMath";
import { approveBatch, approveReceipt, companyAccounts, officeCheck, personName, receiptsInbox, rejectReceipt, returnReceipt } from "./receiptsApi";
import ReceiptEdit, { photoOf } from "./ReceiptEdit";
import { CHECK_ICON } from "./SiteReceiptChecks";
import { BigButton, FIELD, KIND_ICON, Loading, PAY_ICON, StatusPill, Tile, cash, useText } from "./ui";

const STATUSES = ["submitted", "returned", "approved", "rejected"];
const REASONS = ["noPhoto", "wrongProject", "wrongSum", "other"];
const BATCH = 100;                                   // the server takes at most 100 at once
const detailText = (d, fallback) => (typeof d === "string" ? d : d?.message || fallback);

/** Why this receipt cannot be approved now, as a text key; null = it can. */
export function lockOf(r, user, accountId) {
  if (r.buyer_user_id === user?.id && user?.role !== "Owner") return "lock.fourEyes";
  const why = (r.approve_blockers || []).map((b) => b.reason);
  if (why.includes("unreadable") || why.includes("no_lines")) return "lock.noLines";
  if (why.includes("flagged") && user?.id !== r.buyer_user_id) return "lock.flagged";
  if (why.includes("waiting_technician") && user?.id !== r.buyer_user_id) return "lock.waiting";
  if (!r.can_approve && r.buyer_user_id !== user?.id) return "lock.flagged";
  if (r.paid_with === "card" && !accountId) return "lock.account";
  return null;
}

export default function ReceiptsInbox() {
  const t = useText();
  const { user } = useAuth();
  const [status, setStatus] = useState("submitted");
  const [items, setItems] = useState(null);
  const [failed, setFailed] = useState(false);
  const [accounts, setAccounts] = useState([]);
  const [chosen, setChosen] = useState({});         // receipt id → the company account of the card
  const [ask, setAsk] = useState(null);             // {id, action: return|reject|line, row, text}
  const [editing, setEditing] = useState(null);
  const [busy, setBusy] = useState(null);
  const [results, setResults] = useState(null);
  const keys = useRef({}).current;
  const projectName = useNames();
  const keyFor = (what, body) => (keys[what] = keys[what] || createIdempotencyHolder()).keyFor(what, body);

  const load = useCallback(async () => {
    try {
      const d = await receiptsInbox(status);
      setItems(d.items || []);
      setFailed(false);
    } catch { setItems([]); setFailed(true); }
  }, [status]);
  useEffect(() => { setItems(null); load(); }, [load]);
  // RC90 WP-14: „Одобрения“ opens one receipt with ?id= — bring it into view, once
  const wanted = useRef(new URLSearchParams(window.location.search).get("id"));
  useEffect(() => {
    if (!wanted.current || !items) return;
    const card = document.querySelector(`[data-testid="inbox-${CSS.escape(wanted.current)}"]`);
    if (card?.scrollIntoView) card.scrollIntoView({ block: "start" });
    wanted.current = null;
  }, [items]);
  useEffect(() => { companyAccounts().then(setAccounts).catch(() => setAccounts([])); }, []);

  const accountOf = (r) => chosen[r.id] || r.account_id || "";
  const label = (r) => `${r.supplier_name || t("receipt")} · ${personName(r.buyer)}`;
  const ready = (items || []).filter((r) => status === "submitted" && !lockOf(r, user, accountOf(r)));

  const act = async (id, work, done) => {
    setBusy(id);
    try { await work(); if (done) toast.success(done); setAsk(null); } catch (err) { toast.error(apiErrorText(err, t("error"))); }
    await load();
    setBusy(null);
  };

  const approveOne = (r) => {
    const body = r.paid_with === "card" ? { account_id: accountOf(r) } : {};
    return act(r.id, async () => { await approveReceipt(r.id, body, keyFor(`approve:${r.id}`, body)); keys[`approve:${r.id}`].done(); }, t("approved"));
  };

  /** Every receipt is decided on its own; one refused does not stop the others. */
  const approveAll = async () => {
    setBusy("all");
    const names = Object.fromEntries(ready.map((r) => [r.id, label(r)]));
    const out = [];
    // approve-batch takes no account; a card receipt whose account was chosen here goes alone
    const single = ready.filter((r) => r.paid_with === "card" && accountOf(r) !== (r.account_id || ""));
    const batch = ready.filter((r) => !single.includes(r)).map((r) => r.id);
    for (let i = 0; i < batch.length; i += BATCH) {
      const ids = batch.slice(i, i + BATCH);
      try {
        const res = await approveBatch(ids, keyFor("batch", ids));
        keys.batch.done();
        for (const x of res.results || []) out.push({ id: x.receipt_id, ok: x.ok, text: x.ok ? t(`status.${x.status || "approved"}`) : detailText(x.detail, t("error")) });
      } catch (err) { ids.forEach((id) => out.push({ id, ok: false, text: apiErrorText(err, t("error")) })); }
    }
    for (const r of single) {
      const body = { account_id: accountOf(r) };
      try {
        await approveReceipt(r.id, body, keyFor(`approve:${r.id}`, body));
        keys[`approve:${r.id}`].done();
        out.push({ id: r.id, ok: true, text: t("status.approved") });
      } catch (err) { out.push({ id: r.id, ok: false, text: apiErrorText(err, t("error")) }); }
    }
    setResults(out.map((x) => ({ ...x, name: names[x.id] || x.id })));
    await load();
    setBusy(null);
  };

  const decide = (r, action, reason) => act(r.id, async () => {
    const what = `${action}:${r.id}`;
    await (action === "return" ? returnReceipt : rejectReceipt)(r.id, reason, keyFor(what, reason));
    keys[what].done();
  }, t(action === "return" ? "returned" : "rejected"));

  const acceptLine = (r, row, note) => act(r.id, async () => {
    const body = { dest_type: row.dest_type, dest_ref_id: row.dest_ref_id, ...(note ? { note } : {}) };
    const what = `office:${r.id}:${row.invoice_line_id}:${row.dest_ref_id}`;
    await officeCheck(r.id, row.invoice_line_id, body, keyFor(what, body));
    keys[what].done();
  });

  const where = (row) => (row.dest_type === "project" ? `🏗️ ${projectName(row.dest_ref_id)}` : row.dest_type === "vehicle" ? `🚐 ${t("kind.vehicle")}` : `🏢 ${t("companyAsset")}`);
  const techState = (r) => {
    const rows = (r.checks || []).filter((c) => c.checker === "technician" || c.status === "self_confirmed");
    if (!rows.length) return "🏢";
    if (rows.some((c) => c.status === "not_for_this_project")) return "✗";
    if (rows.some((c) => c.status === "partial")) return "⚠";
    return rows.some((c) => c.status === "open") ? "⏳" : "👷✓";
  };

  return (
    <div className="mx-auto max-w-5xl space-y-4 p-4 md:p-6" data-testid="receipts-inbox">
      <h1 className="text-xl font-bold">🧾 {t("inboxTitle")}</h1>
      <div className="grid grid-cols-4 gap-2">
        {STATUSES.map((s) => <Tile key={s} label={t(`inbox.${s}`)} active={status === s} onClick={() => { setStatus(s); setResults(null); }} testId={`tab-${s}`} />)}
      </div>
      {status === "submitted" && items?.length > 0 && (
        <BigButton busy={busy === "all"} disabled={!ready.length || !!busy} onClick={approveAll} data-testid="approve-all">
          ✓ {t("approveAll", { n: ready.length, all: items.length })}</BigButton>
      )}
      {results && (
        <ul className="space-y-1 rounded-2xl border border-border p-3 text-sm" data-testid="batch-results" role="status">
          {results.map((x) => <li key={x.id} data-testid={`result-${x.id}`} className={x.ok ? "text-emerald-600" : "text-destructive"}>{x.ok ? "✓" : "✗"} {x.name} — {x.text}</li>)}
        </ul>
      )}
      {failed && <p className="text-sm text-destructive" role="alert">{t("loadFailed")} <button type="button" className="underline" onClick={load}>{t("retry")}</button></p>}
      {!items && <Loading />}
      {items && !failed && items.length === 0 && <p className="py-12 text-center text-sm text-muted-foreground" data-testid="inbox-empty">{t("inboxEmpty")}</p>}

      {(items || []).map((r) => {
        const lock = status === "submitted" ? lockOf(r, user, accountOf(r)) : null;
        const vat = inferVat(r);
        const linesById = Object.fromEntries((r.lines || []).map((l) => [l.id, l]));
        const tools = new Set(((r.ai_reading || {}).lines || []).filter((l) => l.kind === "company_asset").map((l) => l.description));
        const asking = ask?.id === r.id ? ask : null;
        return (
          <article key={r.id} className="grid gap-4 rounded-2xl border border-border bg-card p-4 md:grid-cols-[220px_1fr]" data-testid={`inbox-${r.id}`}>
            <div>{photoOf(r) ? <MediaThumb item={photoOf(r)} className="h-56 w-full [&_img]:object-contain" alt={t("photo")} />
              : <div className="flex h-24 items-center justify-center rounded-lg bg-muted text-sm text-muted-foreground">{t("noPhoto")}</div>}</div>
            <div className="min-w-0 space-y-3">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <p className="truncate font-semibold">{KIND_ICON[r.doc_kind]} {r.supplier_name || t(`docType.${r.document_type || "cash_receipt"}`)} {r.document_type === "invoice" ? r.receipt_no : ""}</p>
                  <p className="text-xs text-muted-foreground">{r.receipt_date || String(r.submitted_at || "").slice(0, 10)}{r.note ? ` · ${r.note}` : ""}</p>
                </div>
                <div className="text-right"><p className="font-mono text-lg font-bold">{cash(r.totals?.total, r.currency)}</p>
                  {r.totals?.subtotal != null && <p className="text-xs text-muted-foreground">{t("net")} {cash(r.totals.subtotal, r.currency)}</p>}</div>
              </div>
              <div className="grid grid-cols-3 gap-2 text-center text-sm">
                <div className="rounded-xl bg-muted/50 p-2">👤 {personName(r.buyer)}</div>
                <div className="rounded-xl bg-muted/50 p-2">{PAY_ICON[r.paid_with]} {r.paid_with ? t(`pay.${r.paid_with}`) : "—"}</div>
                <div className="rounded-xl bg-muted/50 p-2" data-testid={`tech-${r.id}`}>{status === "submitted" ? techState(r) : <StatusPill status={r.status} />}</div>
              </div>
              {r.unreadable && !(r.lines || []).length && <p className="text-sm text-amber-600" data-testid={`unreadable-${r.id}`}>⚠ {t("unreadableOffice")}</p>}
              {(r.return_reason || r.rejection_reason) && <p className="text-sm">↩ {r.return_reason || r.rejection_reason}</p>}

              <ul className="divide-y divide-border text-sm">
                {(status === "submitted" ? r.checks || [] : (r.lines || []).flatMap((l) => (l.allocations || []).map((a) => ({
                  invoice_line_id: l.id, description: l.description, dest_type: a.type, dest_ref_id: a.ref_id, qty: a.qty, status: null })))).map((row) => {
                  const l = linesById[row.invoice_line_id] || {};
                  const bad = ["partial", "not_for_this_project"].includes(row.status);
                  const wait = row.status === "open" && row.checker === "technician";
                  const lineAsk = asking?.action === "line" && asking.row.invoice_line_id === row.invoice_line_id && asking.row.dest_ref_id === row.dest_ref_id;
                  return (
                    <li key={`${row.invoice_line_id}:${row.dest_type}:${row.dest_ref_id}`} className="py-2">
                      <div className="flex items-center gap-2">
                        <span className="w-8 text-center">{CHECK_ICON[row.status] || ""}</span>
                        <span className="min-w-0 flex-1"><span className="block truncate">{row.description}{tools.has(row.description) && !["tool", "machine"].includes(l.line_kind) ? ` · 🔧 ${t("maybeAsset")}` : ""}</span>
                          <span className="block text-xs text-muted-foreground">{row.qty} {l.unit || ""} · {where(row)}{row.check?.qty_present != null ? ` · ${t("present", { n: row.check.qty_present })}` : ""}{row.check?.note ? ` · „${row.check.note}“` : ""}</span></span>
                        <span className="font-mono">{l.qty ? cash(lineAmounts({ qty: l.qty, price: l.unit_price, vat: l.vat_percent ?? vat }, NET).inc * (row.qty / l.qty), r.currency) : ""}</span>
                        {(bad || wait) && !lineAsk && (
                          <button type="button" className="min-h-[36px] rounded-lg border border-border px-2 text-xs" disabled={!!busy} data-testid={`office-ok-${row.invoice_line_id}`}
                            onClick={() => (bad ? setAsk({ id: r.id, action: "line", row, text: "" }) : acceptLine(r, row))}>🏢 ✓</button>
                        )}
                      </div>
                      {lineAsk && (
                        <div className="mt-2 flex gap-2">
                          <input className={FIELD} autoFocus maxLength={500} placeholder={t("whyAccept")} aria-label={t("whyAccept")} value={asking.text} onChange={(e) => setAsk({ ...asking, text: e.target.value })} data-testid="office-note" />
                          <button type="button" className="rounded-xl bg-primary px-4 text-primary-foreground disabled:opacity-40" disabled={!asking.text.trim() || !!busy} onClick={() => acceptLine(r, row, asking.text.trim())} data-testid="office-note-save">✓</button>
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>

              {status === "submitted" && (
                <>
                  {r.paid_with === "card" && (
                    <select className={FIELD} value={accountOf(r)} aria-label={t("cardAccount")} data-testid={`account-${r.id}`} onChange={(e) => setChosen((c) => ({ ...c, [r.id]: e.target.value }))}>
                      <option value="">{t("cardAccount")}…</option>
                      {accounts.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
                    </select>
                  )}
                  {lock && <p className="text-sm text-amber-600" data-testid={`lock-${r.id}`}>🔒 {t(lock)}</p>}
                  <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
                    <BigButton busy={busy === r.id} disabled={!!lock || !!busy} onClick={() => approveOne(r)} data-testid={`approve-${r.id}`}>✓ {t("approve")}</BigButton>
                    <BigButton variant="outline" disabled={!!busy} onClick={() => setEditing(r.id)} data-testid={`edit-${r.id}`}>✏️ {t(r.lines?.length ? "correct" : "enter")}</BigButton>
                    <BigButton variant="outline" disabled={!!busy} onClick={() => setAsk({ id: r.id, action: "return", text: "" })} data-testid={`return-${r.id}`}>↩ {t("giveBack")}</BigButton>
                    <BigButton variant="danger" disabled={!!busy} onClick={() => setAsk({ id: r.id, action: "reject", text: "" })} data-testid={`reject-${r.id}`}>✗ {t("refuse")}</BigButton>
                  </div>
                  {asking && asking.action !== "line" && (
                    <div className="space-y-2 rounded-xl bg-muted/50 p-3" data-testid="reason-box">
                      <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
                        {REASONS.map((k) => <Tile key={k} label={t(`reason.${k}`)} active={k !== "other" && asking.text === t(`reason.${k}`)} onClick={() => setAsk({ ...asking, text: k === "other" ? "" : t(`reason.${k}`) })} testId={`reason-${k}`} />)}
                      </div>
                      <input className={FIELD} value={asking.text} maxLength={500} placeholder={t("reasonText")} aria-label={t("reasonText")} onChange={(e) => setAsk({ ...asking, text: e.target.value })} data-testid="reason-text" />
                      <div className="grid grid-cols-2 gap-2">
                        <BigButton variant="outline" onClick={() => setAsk(null)}>{t("cancel")}</BigButton>
                        <BigButton disabled={!asking.text.trim() || !!busy} variant={asking.action === "reject" ? "danger" : "primary"} onClick={() => decide(r, asking.action, asking.text.trim())} data-testid="reason-save">
                          {asking.action === "return" ? `↩ ${t("giveBack")}` : `✗ ${t("refuse")}`}</BigButton>
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
          </article>
        );
      })}
      {editing && <ReceiptEdit receiptId={editing} onBack={() => setEditing(null)} onSaved={() => { setEditing(null); load(); }} />}
    </div>
  );
}
