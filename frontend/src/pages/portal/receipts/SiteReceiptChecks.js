// RC90 WP-08 — the technician of the project confirms every line of a receipt (Р196(3), Р198,
// FLOW-020): ✓ Има го / ✗ Няма го / ⚠ part of it. „✓ Всичко има“ for a whole receipt. Other
// people's receipts: name and quantity only — no sums and no photo, the photo shows them (В8).
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { MediaThumb } from "@/components/media";
import { apiErrorText, createIdempotencyHolder } from "@/lib/idempotency";
import { photoOf } from "./ReceiptEdit";
import { parseNum } from "./receiptMath";
import { checkLine, siteChecks } from "./receiptsApi";
import { useNames } from "./AccountableReport";
import { BigButton, FIELD, Loading, useText } from "./ui";

export const CHECK_ICON = { open: "⏳", confirmed: "✓", self_confirmed: "✓", office_confirmed: "🏢✓", partial: "⚠", not_for_this_project: "✗" };
const rowKey = (row) => `${row.invoice_line_id}:${row.dest_ref_id}`;

export default function SiteReceiptChecks({ onCount, hideEmpty = false }) {
  const t = useText();
  const [items, setItems] = useState(null);
  const [failed, setFailed] = useState(false);
  const [ask, setAsk] = useState(null);             // {key, decision, note, qty}
  const [busy, setBusy] = useState(null);
  const keys = useRef({}).current;
  const projectName = useNames();
  const count = useRef(onCount);                    // an inline callback of the parent never reloads the list
  count.current = onCount;

  const load = useCallback(async () => {
    try {
      const d = await siteChecks();
      setItems(d.items || []);
      setFailed(false);
      if (count.current) count.current(d.open || 0);
    } catch { setItems([]); setFailed(true); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const post = async (receiptId, row, decision, extra = {}) => {
    const body = { project_id: row.dest_ref_id, decision, ...extra };
    if (row.status !== "open" && row.check?.id) body.corrects_check_id = row.check.id;   // the technician changes his answer
    const holder = (keys[rowKey(row)] = keys[rowKey(row)] || createIdempotencyHolder());
    await checkLine(receiptId, row.invoice_line_id, body, holder.keyFor(receiptId, body));
    holder.done();
  };
  const run = async (id, work) => {
    setBusy(id);
    try { await work(); setAsk(null); } catch (err) { toast.error(apiErrorText(err, t("error"))); }
    await load();
    setBusy(null);
  };
  const openRows = (item) => (item.checks || []).filter((c) => c.status === "open" && c.checker === "technician");

  if (!items) return hideEmpty ? null : <Loading />;
  const waiting = items.filter((i) => openRows(i).length > 0);
  const checked = items.filter((i) => openRows(i).length === 0 && i.checks?.length);
  if (hideEmpty && !failed && !waiting.length) return null;

  const row = (item, c) => {
    const k = rowKey(c);
    const line = (item.lines || []).find((l) => l.id === c.invoice_line_id);
    const asking = ask?.key === k ? ask : null;
    return (
      <div key={k} className="space-y-2 border-t border-border py-3" data-testid={`check-${k}`}>
        <div className="flex items-start justify-between gap-2">
          <div><p className="font-medium">{c.description}</p>
            <p className="text-sm text-muted-foreground">{c.qty} {line?.unit || ""} · 🏗️ {projectName(c.dest_ref_id)}</p></div>
          <span className="text-lg" data-testid={`check-state-${k}`}>{CHECK_ICON[c.status]}{c.status === "partial" && c.check?.qty_present != null ? ` ${c.check.qty_present}` : ""}</span>
        </div>
        {c.checker === "technician" && !asking && (c.status === "open" || ["confirmed", "partial", "not_for_this_project"].includes(c.status)) && (
          c.status === "open" ? (
            <div className="grid grid-cols-3 gap-2">
              <BigButton busy={busy === k} onClick={() => run(k, () => post(item.id, c, "confirmed"))} data-testid={`yes-${k}`}>✓ {t("isHere")}</BigButton>
              <BigButton variant="danger" onClick={() => setAsk({ key: k, decision: "not_for_this_project", note: t("notHere") })} data-testid={`no-${k}`}>✗ {t("notHere")}</BigButton>
              <BigButton variant="outline" onClick={() => setAsk({ key: k, decision: "partial", note: "", qty: "" })} data-testid={`part-${k}`}>⚠ {t("part")}</BigButton>
            </div>
          ) : (
            <button type="button" className="text-sm underline" data-testid={`change-${k}`}
              onClick={() => (c.status === "confirmed" ? setAsk({ key: k, decision: "not_for_this_project", note: t("notHere") }) : run(k, () => post(item.id, c, "confirmed")))}>
              {t(c.status === "confirmed" ? "notHere" : "isHere")}</button>
          )
        )}
        {asking && (
          <div className="space-y-2 rounded-xl bg-muted/50 p-3">
            {asking.decision === "partial" && (
              <label className="block text-sm">{t("howMany", { n: c.qty })}
                <input className={FIELD} inputMode="decimal" autoFocus value={asking.qty} onChange={(e) => setAsk({ ...asking, qty: e.target.value })} data-testid="qty-present" /></label>
            )}
            <label className="block text-sm">{t("note")}
              <input className={FIELD} maxLength={500} value={asking.note} onChange={(e) => setAsk({ ...asking, note: e.target.value })} data-testid="check-note" /></label>
            <div className="grid grid-cols-2 gap-2">
              <BigButton variant="outline" onClick={() => setAsk(null)}>{t("cancel")}</BigButton>
              <BigButton busy={busy === k} data-testid="check-save"
                disabled={asking.decision === "partial" ? !(parseNum(asking.qty) != null && parseNum(asking.qty) < c.qty) : !asking.note.trim()}
                onClick={() => run(k, () => post(item.id, c, asking.decision, {
                  ...(asking.note.trim() ? { note: asking.note.trim() } : {}),
                  ...(asking.decision === "partial" ? { qty_present: parseNum(asking.qty) } : {}) }))}>{t("save")}</BigButton>
            </div>
          </div>
        )}
      </div>
    );
  };

  const card = (item) => {
    const open = openRows(item);
    return (
      <article key={item.id} className="rounded-2xl border border-border bg-card p-4" data-testid={`site-receipt-${item.id}`}>
        <div className="flex items-center gap-3 pb-2">
          {item.own && photoOf(item) && <MediaThumb item={photoOf(item)} className="h-14 w-14" alt={t("photo")} />}
          <div className="flex-1"><p className="font-semibold">🏬 {item.supplier_name || t("receipt")}</p><p className="text-xs text-muted-foreground">{item.receipt_date || ""}</p></div>
        </div>
        {open.length > 1 && (
          <BigButton busy={busy === item.id} data-testid={`all-here-${item.id}`} className="mb-2"
            onClick={() => run(item.id, async () => { for (const c of open) await post(item.id, c, "confirmed"); })}>✓ {t("allHere")}</BigButton>
        )}
        {item.checks.map((c) => row(item, c))}
      </article>
    );
  };

  return (
    <section className="mx-auto max-w-lg space-y-4 p-4" data-testid="site-receipt-checks">
      <h1 className="text-xl font-bold">🧾 {t("checkTitle")}</h1>
      {failed && <p className="text-sm text-destructive" role="alert">{t("loadFailed")} <button type="button" className="underline" onClick={load}>{t("retry")}</button></p>}
      {!failed && waiting.length === 0 && <p className="py-6 text-center text-sm text-muted-foreground" data-testid="checks-none">✓ {t("nothingToCheck")}</p>}
      {waiting.map(card)}
      {!hideEmpty && checked.length > 0 && <><h2 className="text-sm font-semibold text-muted-foreground">{t("checked")}</h2>{checked.map(card)}</>}
    </section>
  );
}
