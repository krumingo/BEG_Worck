/**
 * FIX-INV-01 — „Прихванат аванс“ on a final (issued) invoice.
 *
 * FLOW-008 §Аванси: the paid advance of a proforma is offset against the final invoice.
 * The offset is NOT a payment (FLOW-006 untouched): it lowers what is still due on this
 * invoice, it adds no revenue (the advance was revenue when it was paid — Р86 / Р90).
 * It is undone only by a reversal record (сторно), never edited or deleted.
 *
 * Backend: GET/POST /finance/invoices/{id}/advance-offsets,
 *          POST /finance/invoices/{id}/advance-offsets/{offset_id}/reverse
 * (office roles only; every write carries an Idempotency-Key).
 *
 * Р168: the same panel on a supplier's (Received) final invoice — „приспаднат аванс“ from
 * the supplier's paid advance invoice / proforma (same supplier, project, currency).
 */
import { useCallback, useEffect, useRef, useState } from "react";
import API from "@/lib/api";
import { apiErrorText, createKeyHolder, idempotencyHeaders } from "@/lib/idempotency";
import { formatCurrency, formatDate } from "@/lib/i18nUtils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { Loader2, Undo2, Link2 } from "lucide-react";

const round2 = (n) => Math.round((Number(n) || 0) * 100) / 100;

export default function AdvanceOffsetPanel({ invoiceId, currency = "EUR", canManage = false, onChanged }) {
  const [data, setData] = useState(null);
  const [proformaId, setProformaId] = useState("");
  const [amount, setAmount] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const offsetKey = useRef(createKeyHolder()).current;   // R29: one key per submission

  const load = useCallback(async () => {
    try {
      const r = await API.get(`/finance/invoices/${invoiceId}/advance-offsets`);
      setData(r.data);
      const first = (r.data.candidates || [])[0];
      setProformaId(first ? first.proforma_id : "");
      setAmount(first ? String(round2(Math.min(first.available, r.data.invoice?.amount_due || 0))) : "");
    } catch {
      setData(null);
    }
  }, [invoiceId]);

  useEffect(() => { load(); }, [load]);

  if (!data || !data.is_final_invoice) return null;
  const supplier = data.direction === "Received";
  const L = supplier
    ? { title: "Приспаднат аванс", from: "от авансова фактура", pick: "Изберете авансова фактура",
        picker: "Приспадни аванс от платена авансова фактура / проформа (същия доставчик и обект)",
        rest: "неприспаднат", action: "Приспадни аванс", err: "Грешка при приспадане на аванса",
        unused: "неприспаднат аванс" }
    : { title: "Прихванат аванс", from: "от проформа", pick: "Изберете проформа",
        picker: "Прихвани аванс от платена проформа (същия клиент и обект)",
        rest: "неприхванат", action: "Прихвани аванс", err: "Грешка при прихващане на аванса",
        unused: "неприхванат аванс" };
  const candidates = data.candidates || [];
  const active = (data.offsets || []).filter((o) => o.status === "active");
  const history = (data.offsets || []).filter((o) => o.status === "reversed");
  const due = data.invoice?.amount_due || 0;
  const picked = candidates.find((c) => c.proforma_id === proformaId);

  const pick = (id) => {
    setProformaId(id);
    const c = candidates.find((x) => x.proforma_id === id);
    setAmount(c ? String(round2(Math.min(c.available, due))) : "");
    setError("");
  };

  const submit = async () => {
    const value = parseFloat(amount);
    if (!proformaId) { setError(L.pick); return; }
    if (!value || value <= 0) { setError("Сумата трябва да е положителна"); return; }
    if (picked && value > picked.available + 0.005) { setError(`Най-много ${formatCurrency(picked.available, currency)} (${L.unused})`); return; }
    if (value > due + 0.005) { setError(`Най-много ${formatCurrency(due, currency)} (остатък по фактурата)`); return; }
    setSaving(true); setError("");
    try {
      await API.post(`/finance/invoices/${invoiceId}/advance-offsets`,
        { proforma_id: proformaId, amount: value }, idempotencyHeaders(offsetKey.get()));
      offsetKey.settle();
      await load();
      if (onChanged) await onChanged();
    } catch (err) {
      offsetKey.settle(err);
      setError(apiErrorText(err, L.err));
    } finally { setSaving(false); }
  };

  const reverse = async (offset) => {
    const reason = (window.prompt("Причина за сторно на прихващането:") || "").trim();
    if (!reason) return;
    const key = window.crypto?.randomUUID ? window.crypto.randomUUID() : `${Date.now()}-${Math.random()}`;
    try {
      await API.post(`/finance/invoices/${invoiceId}/advance-offsets/${offset.id}/reverse`,
        { reason }, idempotencyHeaders(key));
      await load();
      if (onChanged) await onChanged();
    } catch (err) {
      setError(apiErrorText(err, "Грешка при сторно на прихващането"));
    }
  };

  const showPicker = canManage && candidates.length > 0 && due > 0;
  if (!active.length && !history.length && !showPicker) return null;

  return (
    <div className="rounded-xl border border-border bg-card overflow-hidden" data-testid="advance-offset-panel">
      <div className="p-4 border-b border-border flex items-center justify-between">
        <h2 className="text-sm font-semibold text-foreground flex items-center gap-2">
          <Link2 className="w-4 h-4 text-primary" /> {L.title}
        </h2>
        <span className="text-xs text-muted-foreground">не е плащане — намалява остатъка по фактурата</span>
      </div>

      {active.length > 0 && (
        <div className="divide-y divide-border">
          {active.map((o) => (
            <div key={o.id} className="p-4 flex items-center justify-between" data-testid="advance-offset-row">
              <div>
                <span className="text-sm font-medium text-foreground">{formatCurrency(o.amount, currency)}</span>
                <span className="text-xs text-muted-foreground ml-2">
                  {L.from} {o.proforma_no || o.proforma_id} • {formatDate(o.created_at)}
                </span>
              </div>
              {canManage && (
                <Button variant="ghost" size="sm" onClick={() => reverse(o)}
                  data-testid={`advance-offset-reverse-${o.id}`} className="text-destructive">
                  <Undo2 className="w-3.5 h-3.5 mr-1" /> Сторно
                </Button>
              )}
            </div>
          ))}
        </div>
      )}

      {history.length > 0 && (
        <div className="px-4 py-2 text-xs text-muted-foreground border-t border-border" data-testid="advance-offset-history">
          {history.map((o) => (
            <div key={o.id}>
              <Badge variant="outline" className="text-[10px] mr-1">сторнирано</Badge>
              {formatCurrency(o.amount, currency)} {L.from} {o.proforma_no || o.proforma_id}
              {o.reversal_reason ? ` — ${o.reversal_reason}` : ""}
            </div>
          ))}
        </div>
      )}

      {showPicker && (
        <div className="p-4 border-t border-border space-y-2" data-testid="advance-offset-picker">
          <label className="text-xs text-muted-foreground block" htmlFor="advance-offset-proforma">
            {L.picker}
          </label>
          <select id="advance-offset-proforma" value={proformaId} onChange={(e) => pick(e.target.value)}
            className="w-full rounded-md border border-border bg-background px-2 py-1.5 text-sm"
            data-testid="advance-offset-proforma-select">
            {candidates.map((c) => (
              <option key={c.proforma_id} value={c.proforma_id}>
                {(c.invoice_no || c.proforma_id)} — {L.rest} {formatCurrency(c.available, currency)}
              </option>
            ))}
          </select>
          <div className="flex gap-2">
            <Input type="number" step="0.01" min="0" value={amount} onChange={(e) => setAmount(e.target.value)}
              className="bg-background" data-testid="advance-offset-amount" />
            <Button onClick={submit} disabled={saving} size="sm" data-testid="advance-offset-submit">
              {saving ? <Loader2 className="w-4 h-4 animate-spin" /> : L.action}
            </Button>
          </div>
        </div>
      )}
      {error && <p className="px-4 pb-3 text-xs text-destructive" data-testid="advance-offset-error">{error}</p>}
    </div>
  );
}
