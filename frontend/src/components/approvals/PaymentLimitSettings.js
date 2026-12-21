/**
 * RC90 WP-14 — the firm's payment limit (Р118): above it every payment and reversal waits for a
 * second person. The finance roles read it; only Owner / Admin change it or switch it off, always
 * with a reason (PUT /settings/payment-approval-limit). The history below is the audit log itself.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Loader2, Save, ShieldCheck } from "lucide-react";
import { toast } from "sonner";
import API from "@/lib/api";
import { apiErrorText, createIdempotencyHolder, idempotencyHeaders } from "@/lib/idempotency";
import { formatCurrency, formatDate } from "@/lib/i18nUtils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";

const PATH = "/settings/payment-approval-limit";
const ENTITY = "finance.payment_approval_limit";

/** "1 000,50" → 1000.5; anything that is not a number > 0 → null. */
export function parseLimit(text) {
  const n = Number(String(text).replace(/[\s ]/g, "").replace(",", "."));
  return String(text).trim() && Number.isFinite(n) && n > 0 ? n : null;
}

export default function PaymentLimitSettings({ canEdit }) {
  const { t } = useTranslation();
  const [current, setCurrent] = useState(null);         // {limit, enabled}
  const [failed, setFailed] = useState(false);
  const [on, setOn] = useState(false);
  const [text, setText] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [history, setHistory] = useState([]);
  const key = useRef(createIdempotencyHolder()).current;

  const load = useCallback(async () => {
    try {
      const { data } = await API.get(PATH);
      setCurrent(data);
      setOn(!!data.enabled);
      setText(data.limit == null ? "" : String(data.limit));
      setFailed(false);
    } catch { setFailed(true); return; }
    try {
      const res = await API.get("/audit/events", { params: { entity_type: ENTITY, limit: 10 } });
      setHistory(res.data?.items || []);
    } catch { setHistory([]); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const wanted = on ? parseLimit(text) : null;
  const valid = !on || wanted !== null;
  const changed = current && wanted !== (current.limit ?? null);

  const save = async () => {
    if (busy || !valid || !changed || !reason.trim()) return;
    setBusy(true);
    const body = { limit: wanted, reason: reason.trim() };
    try {
      await API.put(PATH, body, idempotencyHeaders(key.keyFor(PATH, body)));
      key.done();
      toast.success(t("wp14.limit.saved"));
      setReason("");
      await load();
    } catch (err) { toast.error(apiErrorText(err, t("wp14.error"))); } finally { setBusy(false); }
  };

  const show = (limit) => (limit == null ? t("wp14.limit.off") : formatCurrency(limit));

  return (
    <div className="mb-6 rounded-xl border border-border bg-card p-6" data-testid="payment-limit-section">
      <h2 className="flex items-center gap-2 text-sm font-semibold text-foreground"><ShieldCheck className="h-4 w-4" />{t("wp14.limit.title")}</h2>
      <p className="mt-1 text-xs text-muted-foreground">{t("wp14.limit.hint")}</p>
      {failed && <p className="mt-3 text-sm text-destructive" role="alert">{t("wp14.limit.failed")}</p>}
      {current && !failed && (
        <>
          <p className="mt-3 text-sm" data-testid="limit-current">{t("wp14.limit.now")}: <strong>{show(current.limit)}</strong></p>
          {!canEdit && <p className="mt-1 text-xs text-muted-foreground" data-testid="limit-readonly">{t("wp14.limit.readonly")}</p>}
          {canEdit && (
            <div className="mt-4 space-y-3">
              <div className="flex items-center justify-between gap-3">
                <Label htmlFor="limit-on">{t("wp14.limit.enabled")}</Label>
                <Switch id="limit-on" checked={on} onCheckedChange={setOn} disabled={busy} data-testid="limit-toggle" />
              </div>
              {on && (
                <div className="space-y-1">
                  <Label htmlFor="limit-amount">{t("wp14.limit.amount")}</Label>
                  <Input id="limit-amount" inputMode="decimal" value={text} disabled={busy} onChange={(e) => setText(e.target.value)} data-testid="limit-amount" />
                  {text && !valid && <p className="text-xs text-destructive">{t("wp14.limit.bad")}</p>}
                </div>
              )}
              {!on && current.enabled && <p className="text-sm text-amber-600" data-testid="limit-off-warning">{t("wp14.limit.offWarning")}</p>}
              {changed && (
                <div className="space-y-1">
                  <Label htmlFor="limit-reason">{t("wp14.limit.reason")}</Label>
                  <Input id="limit-reason" maxLength={500} value={reason} disabled={busy} onChange={(e) => setReason(e.target.value)} data-testid="limit-reason" />
                </div>
              )}
              <Button onClick={save} disabled={busy || !valid || !changed || !reason.trim()} data-testid="limit-save">
                {busy ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Save className="mr-2 h-4 w-4" />}{t("wp14.limit.save")}
              </Button>
            </div>
          )}
          {history.length > 0 && (
            <div className="mt-5" data-testid="limit-history">
              <h3 className="mb-1 text-xs font-semibold text-muted-foreground">{t("wp14.limit.history")}</h3>
              <ul className="divide-y divide-border text-sm">
                {history.map((e) => (
                  <li key={e.event_id} className="py-1.5">
                    <span className="block">{show(e.diff?.before?.limit)} → <strong>{show(e.diff?.after?.limit)}</strong></span>
                    <span className="block text-xs text-muted-foreground">{formatDate(e.occurred_at)} · {e.actor_name || "—"}{e.reason ? ` · „${e.reason}“` : ""}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </div>
  );
}
