/**
 * RC90 WP-11 (Р193) — the card of a company car: plate, km, oil change, readings and, for who
 * may see them, the costs of the month. A reading from a receipt or a trip comes by itself;
 * here one writes it by hand. The oil state (unknown / ok / due_soon / overdue) is the
 * server's — the same one WP-16 raises the alarm on.
 */
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import API from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Droplet, Gauge, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { errorText } from "@/components/assets/HandoverForm";

const OIL_CLS = {
  unknown: "text-muted-foreground bg-muted",
  ok: "text-emerald-500 bg-emerald-500/10",
  due_soon: "text-amber-500 bg-amber-500/10",
  overdue: "text-red-500 bg-red-500/10",
};
const fmt = (n) => (n == null ? "—" : Number(n).toLocaleString("bg-BG"));
const money = (n) => `${Number(n || 0).toLocaleString("bg-BG", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} €`;

export function OilBadge({ oil }) {
  const { t } = useTranslation();
  const state = oil?.state || "unknown";
  const left = oil?.remaining_km;
  return (
    <span className={`text-xs px-2 py-1 rounded inline-flex items-center gap-1 ${OIL_CLS[state]}`} data-testid={`oil-${state}`}>
      <Droplet className="w-3.5 h-3.5" />
      {t(`wp11.oil.${state}`, { km: fmt(Math.abs(left ?? 0)) })}
    </span>
  );
}

export default function VehicleCard({ vehicleId, canWrite = true, canVoid = false, onChanged }) {
  const { t } = useTranslation();
  const [v, setV] = useState(null);
  const [failed, setFailed] = useState(false);
  const [stats, setStats] = useState(null);
  const [month, setMonth] = useState(new Date().toISOString().slice(0, 7));
  const [km, setKm] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    API.get(`/assets/vehicles/${vehicleId}`).then((r) => live && setV(r.data)).catch(() => live && setFailed(true));
    return () => { live = false; };
  }, [vehicleId]);

  const loadStats = useCallback(() => {
    // 403 = this person does not see the costs of this car: the block is simply not there
    API.get(`/assets/vehicles/${vehicleId}/stats?month=${month}`).then((r) => setStats(r.data)).catch(() => setStats(null));
  }, [vehicleId, month]);
  useEffect(() => { if (month) loadStats(); }, [loadStats, month]);

  const write = async (path, body, ok) => {
    setBusy(true);
    try {
      const r = await API.post(`/assets/vehicles/${vehicleId}${path}`, body);
      setV(r.data); setKm("");
      toast.success(ok);
      loadStats();
      onChanged?.(r.data);
    } catch (e) {
      toast.error(errorText(e, t("wp11.error")));
    } finally {
      setBusy(false);
    }
  };
  const send = (path, ok) => write(path, { km: Number(km) }, ok);
  const oilChange = () => (km ? send("/oil-change", t("wp11.oil.saved")) : toast.error(t("wp11.oil.needsKm")));
  const voidReading = (r) => {
    const reason = window.prompt(t("wp11.km.voidWhy"));
    if (reason && reason.trim()) write(`/km/${r.id}/void`, { reason: reason.trim() }, t("wp11.km.voided"));
  };

  if (failed) return <p className="text-sm text-muted-foreground" data-testid="vehicle-failed">{t("wp11.error")}</p>;
  if (!v) return <div className="flex justify-center py-6"><Loader2 className="w-5 h-5 animate-spin" /></div>;

  return (
    <div className="space-y-3" data-testid="vehicle-card">
      <div className="flex items-center gap-2 flex-wrap">
        {v.plate && <span className="font-mono font-semibold px-2 py-0.5 rounded border border-border">{v.plate}</span>}
        <span className="inline-flex items-center gap-1 text-lg font-semibold" data-testid="vehicle-km"><Gauge className="w-4 h-4" />{fmt(v.km)} {t("wp11.km.unit")}</span>
        {v.km_date && <span className="text-xs text-muted-foreground">{v.km_date}</span>}
        <OilBadge oil={v.oil} />
      </div>
      <p className="text-xs text-muted-foreground">
        {v.oil?.last_km != null
          ? t("wp11.oil.last", { km: fmt(v.oil.last_km), date: v.oil.last_date || "—", next: fmt(v.oil.next_km) })
          : t("wp11.oil.noLast")}
      </p>

      {canWrite && (
        <div className="flex gap-2 flex-wrap">
          <Input type="number" inputMode="numeric" min="0" step="1" value={km} onChange={(e) => setKm(e.target.value)}
            placeholder={t("wp11.km.enter")} className="w-40 h-11" data-testid="km-input" />
          <Button className="h-11" disabled={busy || !km} onClick={() => send("/km", t("wp11.km.saved"))} data-testid="km-save">{t("wp11.km.save")}</Button>
          <Button className="h-11" variant="outline" disabled={busy} onClick={oilChange} data-testid="oil-save"><Droplet className="w-4 h-4 mr-1" />{t("wp11.oil.change")}</Button>
        </div>
      )}

      {stats && (
        <div className="rounded-lg border border-border p-3 text-sm space-y-1" data-testid="vehicle-stats">
          <div className="flex items-center justify-between gap-2">
            <span className="font-medium">{t(stats.scope === "own" ? "wp11.stats.own" : "wp11.stats.title")}</span>
            <Input type="month" value={month} onChange={(e) => setMonth(e.target.value)} className="w-40 h-9" />
          </div>
          {Object.entries(stats.by_kind || {}).map(([k, sum]) => (
            <div key={k} className="flex justify-between text-muted-foreground"><span>{t(`wp11.costs.${k}`, k)}</span><span>{money(sum)}</span></div>
          ))}
          <div className="flex justify-between font-semibold"><span>{t("wp11.stats.total")}</span><span>{money(stats.total)}</span></div>
          <p className="text-xs text-muted-foreground">
            {fmt(stats.km)} {t("wp11.km.unit")}
            {stats.litres_per_100km != null && ` · ${fmt(stats.litres_per_100km)} ${t("wp11.stats.per100")}`}
            {stats.cost_per_km != null && ` · ${money(stats.cost_per_km)} / ${t("wp11.km.unit")}`}
          </p>
          {(stats.documents || []).length > 0 && (
            <details>
              <summary className="cursor-pointer text-muted-foreground">{t("wp11.stats.documents", { n: stats.documents.length })}</summary>
              {stats.documents.map((d) => (
                <div key={d.invoice_id} className="mt-1 flex justify-between gap-2 text-xs" data-testid={`doc-${d.invoice_id}`}>
                  <span className="min-w-0 truncate">{[d.date, t(`wp11.costs.${d.kind}`, d.kind), d.supplier].filter(Boolean).join(" · ")}</span>
                  <span className="shrink-0">{money(d.inc_vat)}</span>
                </div>
              ))}
            </details>
          )}
        </div>
      )}

      {(v.km_readings || []).length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer text-muted-foreground">{t("wp11.km.history", { n: v.km_readings.length })}</summary>
          <div className="mt-2 space-y-1">
            {v.km_readings.map((r) => (
              <div key={r.id} className={`flex items-center justify-between gap-2 text-xs ${r.void ? "line-through text-muted-foreground" : ""}`}>
                <span>{r.date} · {t(`wp11.source.${r.source}`, r.source)}{r.oil_change ? ` · ${t("wp11.oil.change")}` : ""}</span>
                <span className="inline-flex items-center gap-2">
                  {r.out_of_order && !r.void && <span className="text-amber-500">{t("wp11.km.lower")}</span>}
                  <b>{fmt(r.km)}</b>
                  {canVoid && !r.void && <button type="button" className="underline text-muted-foreground" onClick={() => voidReading(r)} data-testid={`void-${r.id}`}>{t("wp11.km.void")}</button>}
                </span>
              </div>
            ))}
          </div>
        </details>
      )}
    </div>
  );
}
