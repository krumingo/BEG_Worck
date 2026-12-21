// RC90 WP-08 — „Разходи“: the person's own receipts with their sums (Р194, В8). The worker
// sees one number, without the VAT split (Р198); the server already sends it that way.
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { useAuth } from "@/contexts/AuthContext";
import { MediaThumb } from "@/components/media";
import { apiErrorText } from "@/lib/idempotency";
import { getReceipt, listProjects, myReceipts } from "./receiptsApi";
import ReceiptEdit, { photoOf } from "./ReceiptEdit";
import { inferVat, lineAmounts, NET, round2 } from "./receiptMath";
import { BigButton, FullSheet, KIND_ICON, Loading, PAY_ICON, StatusPill, Tile, cash, useText } from "./ui";

const canEdit = (r) => r.status === "draft" || r.status === "returned";
const dayOf = (r) => r.receipt_date || String(r.submitted_at || r.created_at || "").slice(0, 10);
const monthOf = (date) => String(date || "").slice(0, 7);
const localMonth = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`; };

export function ReceiptRow({ r, onOpen }) {
  const t = useText();
  return (
    <button type="button" onClick={() => onOpen(r)} data-testid={`receipt-${r.id}`}
      className={`flex w-full items-center gap-3 rounded-2xl border bg-card p-3 text-left ${r.status === "returned" ? "border-red-500" : "border-border"}`}>
      <span className="text-2xl" aria-hidden="true">{r.unreadable ? "⚠️" : KIND_ICON[r.doc_kind] || "📦"}</span>
      <span className="min-w-0 flex-1">
        <span className="block truncate font-medium">{r.supplier_name || t(`kind.${r.doc_kind || "goods"}`)}</span>
        <span className="block text-xs text-muted-foreground">{dayOf(r)} {r.paid_with ? `· ${PAY_ICON[r.paid_with]} ${t(`pay.${r.paid_with}`)}` : ""}</span>
        {r.return_reason && r.status === "returned" && <span className="block text-xs text-red-500">↩ {r.return_reason}</span>}
      </span>
      <span className="text-right">
        <span className="block font-mono font-semibold">{r.unreadable && !(r.lines || []).length ? "?" : cash(r.totals?.total, r.currency)}</span>
        <StatusPill status={r.status} />
      </span>
    </button>
  );
}

/** One own receipt, read only. */
export function ReceiptDetail({ receiptId, projects, onBack, onEdit }) {
  const t = useText();
  const { user } = useAuth();
  const [r, setR] = useState(null);
  useEffect(() => {
    let live = true;
    getReceipt(receiptId).then((d) => live && setR(d)).catch((e) => { toast.error(apiErrorText(e, t("error"))); onBack(); });
    return () => { live = false; };
  }, [receiptId]);  // eslint-disable-line react-hooks/exhaustive-deps
  const name = (id) => projects.find((p) => p.id === id)?.name || id;
  if (!r) return <FullSheet title={t("receipt")} onBack={onBack} testId="receipt-detail"><Loading /></FullSheet>;
  const fallback = inferVat(r);
  const total = r.totals?.total;
  const where = (a) => (a.type === "project" ? `🏗️ ${name(a.ref_id)}` : a.type === "vehicle" ? `🚐 ${t("kind.vehicle")}` : `🏢 ${t("companyAsset")}`);
  return (
    <FullSheet title={r.supplier_name || t("receipt")} onBack={onBack} testId="receipt-detail"
      footer={canEdit(r) ? <BigButton onClick={() => onEdit(r)} data-testid="detail-edit">✏️ {t(r.status === "returned" ? "fix" : "finish")}</BigButton> : null}>
      <div className="flex items-center justify-between"><StatusPill status={r.status} /><span className="text-sm">{dayOf(r)}</span></div>
      {r.return_reason && <p className="rounded-xl bg-red-500/10 p-3 text-sm">↩ {r.return_reason}</p>}
      {r.rejection_reason && <p className="rounded-xl bg-muted p-3 text-sm">✗ {r.rejection_reason}</p>}
      {photoOf(r) && <MediaThumb item={photoOf(r)} className="h-56 w-full [&_img]:object-contain" alt={t("photo")} />}
      {r.unreadable && !(r.lines || []).length && <p className="text-sm" data-testid="waits-office">⚠ {t("waitsOffice")}</p>}
      <ul className="space-y-2">
        {(r.lines || []).map((l) => (
          <li key={l.id} className="rounded-xl border border-border p-3 text-sm">
            <div className="flex justify-between gap-2"><span className="font-medium">{l.description}</span>
              <span className="font-mono">{cash(lineAmounts({ qty: l.qty, price: l.unit_price, vat: l.vat_percent ?? fallback }, NET).inc, r.currency)}</span></div>
            <div className="text-xs text-muted-foreground">{l.qty} {l.unit} · {(l.allocations || []).map(where).join(" · ")}</div>
          </li>
        ))}
      </ul>
      <div className="space-y-1 rounded-2xl border border-border p-3 text-sm" data-testid="detail-totals">
        {user?.role !== "Worker" && r.totals?.subtotal != null && <>
          <div className="flex justify-between"><span>{t("net")}</span><span className="font-mono">{cash(r.totals.subtotal, r.currency)}</span></div>
          <div className="flex justify-between"><span>{t("vat")}</span><span className="font-mono">{cash(r.totals.vat_amount, r.currency)}</span></div></>}
        <div className="flex justify-between text-lg font-bold"><span>{t("total")}</span><span className="font-mono">{cash(total, r.currency)}</span></div>
        {r.paid_with && <p>{PAY_ICON[r.paid_with]} {t(`pay.${r.paid_with}`)}</p>}
      </div>
    </FullSheet>
  );
}

/** openId (RC90 fix-14): the receipt a notice points to — /portal/receipts?id= */
export default function MyReceipts({ onNew, onMoney, openId }) {
  const t = useText();
  const [rows, setRows] = useState(null);
  const [failed, setFailed] = useState(false);
  const [projects, setProjects] = useState([]);
  const [open, setOpen] = useState(openId ? { id: openId, edit: false } : null);   // {id, edit}
  const [all, setAll] = useState(false);

  const load = useCallback(() => {
    setFailed(false);
    return myReceipts().then((d) => setRows(d.items || [])).catch(() => { setRows([]); setFailed(true); });
  }, []);
  useEffect(() => { load(); listProjects().then(setProjects).catch(() => setProjects([])); }, [load]);

  if (!rows) return <Loading />;
  const month = localMonth();
  const shown = rows.filter((r) => all || canEdit(r) || monthOf(dayOf(r)) === month);
  // sums per currency: BGN and EUR are never added together
  const sums = {};
  for (const r of shown) {
    if (!["submitted", "approved"].includes(r.status) || r.totals?.total == null) continue;
    const c = r.currency || "EUR";
    sums[c] = round2((sums[c] || 0) + r.totals.total);
  }
  const unread = shown.filter((r) => r.unreadable && r.status === "submitted" && !(r.lines || []).length).length;

  return (
    <div className="mx-auto max-w-lg space-y-4 p-4" data-testid="my-receipts">
      <h1 className="text-xl font-bold">🧾 {t("expenses")}</h1>
      {onNew && <BigButton onClick={onNew} className="min-h-[72px] text-lg" data-testid="new-receipt">📷 {t("snap")}</BigButton>}
      {onMoney && <BigButton variant="outline" onClick={onMoney} data-testid="to-money">💵 {t("money")}</BigButton>}
      <div className="grid grid-cols-2 gap-2">
        <Tile label={t("thisMonth")} active={!all} onClick={() => setAll(false)} testId="period-month" />
        <Tile label={t("all")} active={all} onClick={() => setAll(true)} testId="period-all" />
      </div>
      <p className="text-center text-4xl font-bold" data-testid="expenses-total">
        {Object.keys(sums).length ? Object.entries(sums).map(([c, v]) => cash(v, c)).join(" + ") : cash(0)}</p>
      {unread > 0 && <p className="text-sm text-amber-600" data-testid="unread-note">⚠ {t("unreadNote", { n: unread })}</p>}
      {failed && <p className="text-sm text-destructive" role="alert">{t("loadFailed")} <button type="button" className="underline" onClick={load}>{t("retry")}</button></p>}
      {!failed && shown.length === 0 && <p className="py-8 text-center text-sm text-muted-foreground">{t("noReceipts")}</p>}
      <div className="space-y-2">{shown.map((r) => <ReceiptRow key={r.id} r={r} onOpen={(x) => setOpen({ id: x.id, edit: false })} />)}</div>
      {open && !open.edit && <ReceiptDetail receiptId={open.id} projects={projects} onBack={() => setOpen(null)} onEdit={(r) => setOpen({ id: r.id, edit: true })} />}
      {open && open.edit && <ReceiptEdit receiptId={open.id} onBack={() => setOpen(null)} onSaved={() => { setOpen(null); load(); }} />}
    </div>
  );
}
