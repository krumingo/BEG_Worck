/**
 * RateHistoryPanel — RC90 WP-04 (FLOW-002): the worker's rate history and the pending change.
 *
 * A change of an existing rate waits for a SECOND person: the requester sees "чака одобрение"
 * (and may withdraw it); another finance person approves it or rejects it with a reason.
 * Reads GET /employees/{id}/rate-history; decides via
 * POST /employees/{id}/rate-changes/{change_id}/approve | /reject.
 */
import { useState, useEffect, useCallback } from "react";
import { useTranslation } from "react-i18next";
import API from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { toast } from "sonner";

const FIELDS = ["pay_type", "hourly_rate", "daily_rate", "monthly_salary"];

export function rateText(v) {
  if (!v) return "—";
  return FIELDS.filter(k => v[k] !== null && v[k] !== undefined && v[k] !== "")
    .map(k => (k === "pay_type" ? v[k] : `${v[k]}`)).join(" · ") || "—";
}

function errorText(err) {
  const d = err?.response?.data?.detail;
  if (!d) return "Грешка";
  return typeof d === "string" ? d : (d.message || "Грешка");
}

export default function RateHistoryPanel({ userId, currentUserId, refreshKey, onChanged }) {
  const { t } = useTranslation();
  const [data, setData] = useState(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try { const r = await API.get(`/employees/${userId}/rate-history`); setData(r.data); }
    catch { setData(null); }
  }, [userId]);

  useEffect(() => { load(); }, [load, refreshKey]);

  const decide = async (approve) => {
    const pend = data?.pending;
    if (!pend) return;
    setBusy(true);
    try {
      await API.post(`/employees/${userId}/rate-changes/${pend.id}/${approve ? "approve" : "reject"}`,
        approve ? {} : { reason });
      toast.success(approve ? t("wp04.rate.approved") : t("wp04.rate.rejected"));
      setReason("");
      await load();
      onChanged && onChanged();
    } catch (err) { toast.error(errorText(err)); }
    finally { setBusy(false); }
  };

  if (!data) return null;
  const pend = data.pending;
  const own = pend && pend.requested_by === currentUserId;
  const items = (data.items || []).slice(0, 8);

  return (
    <div className="rounded-xl border border-border bg-card p-3 mb-4" data-testid="rate-history-panel">
      <div className="flex items-center justify-between mb-2">
        <p className="text-xs font-semibold">{t("wp04.rate.title")}</p>
        <span className="text-[10px] text-muted-foreground">
          {data.second_person ? t("wp04.rate.secondPersonOn") : t("wp04.rate.secondPersonOff")}
        </span>
      </div>
      {pend && (
        <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-2 mb-2 space-y-2" data-testid="rate-pending">
          <p className="text-xs text-amber-400 font-semibold">{t("wp04.rate.pending")}</p>
          <p className="text-xs font-mono">{rateText(pend.before)} → <strong>{rateText(pend.after)}</strong></p>
          <p className="text-[10px] text-muted-foreground">
            {t("wp04.rate.from")} {pend.effective_from}{pend.reason ? ` · ${pend.reason}` : ""}
          </p>
          <div className="flex flex-wrap items-center gap-2">
            {!own && (
              <Button size="sm" className="h-7 text-xs bg-emerald-600 hover:bg-emerald-700" disabled={busy}
                onClick={() => decide(true)} data-testid="rate-approve-btn">{t("wp04.rate.approve")}</Button>
            )}
            {!own && (
              <Input value={reason} onChange={e => setReason(e.target.value)} placeholder={t("wp04.rate.rejectReason")}
                className="h-7 text-xs w-48" data-testid="rate-reject-reason" />
            )}
            <Button size="sm" variant="outline" className="h-7 text-xs" disabled={busy || (!own && !reason.trim())}
              onClick={() => decide(false)} data-testid="rate-reject-btn">
              {own ? t("wp04.rate.withdraw") : t("wp04.rate.reject")}
            </Button>
            {own && <span className="text-[10px] text-muted-foreground">{t("wp04.rate.ownHint")}</span>}
          </div>
        </div>
      )}
      {items.length === 0 ? (
        <p className="text-[10px] text-muted-foreground">{t("wp04.rate.empty")}</p>
      ) : (
        <div className="space-y-1">
          {items.map(h => (
            <div key={h.id} className="flex items-center justify-between text-[11px]">
              <span className="font-mono truncate">{rateText(h.before)} → {rateText(h.after)}</span>
              <span className="flex items-center gap-2 shrink-0">
                <span className="text-muted-foreground">{(h.decided_at || h.requested_at || "").slice(0, 10)}</span>
                <Badge variant="outline" className="text-[9px]">{t(`wp04.rate.status.${h.status}`)}</Badge>
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
