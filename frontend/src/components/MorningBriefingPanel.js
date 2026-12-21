/**
 * MorningBriefingPanel — Rule-based daily management summary.
 */
import { useState, useEffect } from "react";
import { money } from "@/lib/i18nUtils";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import API from "@/lib/api";
import { OverdueBadge } from "@/components/alarms/AlarmCard";
import { useAuth } from "@/contexts/AuthContext";
import { alarmScreen, LEVEL_LOOK, levelOf, LEVELS } from "@/lib/alarms";
import { Badge } from "@/components/ui/badge";
import {
  AlertCircle, AlertTriangle, DollarSign, FileX, Loader2,
  ChevronRight, CheckCircle2, Building2, Receipt, Sun,
} from "lucide-react";

const SEV = {
  critical: { icon: AlertCircle, color: "text-red-400", bg: "bg-red-500/10 border-red-500/20" },
  warning: { icon: AlertTriangle, color: "text-amber-400", bg: "bg-amber-500/10 border-amber-500/20" },
  info: { icon: CheckCircle2, color: "text-blue-400", bg: "bg-blue-500/10 border-blue-500/20" },
};

export default function MorningBriefingPanel() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { user } = useAuth();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    API.get("/morning-briefing").then(r => setData(r.data)).catch(() => {}).finally(() => setLoading(false));
  }, []);

  if (loading) return <div className="rounded-xl border border-border bg-card p-4 flex items-center justify-center"><Loader2 className="w-5 h-5 animate-spin" /></div>;
  if (!data) return null;

  const hasContent = data.top_risks?.length > 0 || data.payments?.length > 0 || data.missing_reports?.length > 0 || data.open_alarms?.open_count > 0;
  const alarms = data.open_alarms || { open_count: 0, by_level: {}, items: [] };

  return (
    <div className="rounded-xl border border-border bg-card p-5 mb-6" data-testid="morning-briefing-panel">
      {/* Header */}
      <div className="flex items-center gap-3 mb-4">
        <div className="w-9 h-9 rounded-lg bg-amber-500/10 flex items-center justify-center">
          <Sun className="w-5 h-5 text-amber-400" />
        </div>
        <div className="flex-1">
          <h2 className="text-sm font-bold">{t("dashboard.morningBriefing.title")}</h2>
          <p className="text-xs text-muted-foreground">{data.headline}</p>
        </div>
        {alarms.open_count > 0 && (
          <div className="flex flex-wrap justify-end gap-1.5" data-testid="briefing-levels">
            {alarms.overdue_count > 0 && <span className="rounded-full bg-red-600 px-2 py-0.5 text-xs font-semibold text-white" data-testid="briefing-overdue">{t("wp16.onlyOverdue", { n: alarms.overdue_count })}</span>}
            {LEVELS.filter((l) => alarms.by_level?.[l] > 0).map((l) => (
              <span key={l} className={`rounded-full border px-2 py-0.5 text-xs font-semibold ${LEVEL_LOOK[l].box} ${LEVEL_LOOK[l].color}`}>{alarms.by_level[l]} {t(`wp16.level.${l}`)}</span>
            ))}
          </div>
        )}
      </div>

      {!hasContent ? (
        <div className="flex items-center gap-2 text-sm text-emerald-400">
          <CheckCircle2 className="w-4 h-4" />
          {t("dashboard.morningBriefing.allClear")}
        </div>
      ) : (<>
        {alarms.open_count > 0 && (
          <div className="mb-4" data-testid="briefing-alarms">
            <div className="mb-2 flex items-center justify-between gap-2">
              <p className="text-xs font-semibold text-muted-foreground">{t("wp16.brief.open", { n: alarms.open_count })}</p>
              <button type="button" onClick={() => navigate(alarmScreen(user?.role))} className="flex items-center text-xs text-primary hover:underline" data-testid="briefing-all-alarms">{t("wp16.bell.all")}<ChevronRight className="h-3.5 w-3.5" aria-hidden /></button>
            </div>
            <div className="space-y-1.5">
              {alarms.items.map((a) => {
                const { icon: Icon, color, box } = LEVEL_LOOK[levelOf(a.severity)];
                return (
                  <button key={a.id} type="button" onClick={() => navigate(alarmScreen(user?.role, a.id))} data-testid={`briefing-alarm-${a.id}`}
                    className={`flex w-full items-start gap-2 rounded-lg border p-2.5 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-ring ${box}`}>
                    <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${color}`} aria-hidden />
                    <span className="line-clamp-2 min-w-0 flex-1 text-sm text-foreground">{a.message}</span>
                    {a.overdue && <OverdueBadge id={a.id} />}
                  </button>
                );
              })}
            </div>
          </div>
        )}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          {/* Risks */}
          {data.top_risks?.length > 0 && (
            <div>
              <p className="text-[10px] font-semibold text-muted-foreground uppercase tracking-wider mb-2">{t("dashboard.morningBriefing.risks")}</p>
              <div className="space-y-1.5">
                {data.top_risks.map((r, i) => {
                  const cfg = SEV[r.severity] || SEV.info;
                  const Icon = cfg.icon;
                  return (
                    <div key={i} onClick={() => navigate(`/projects/${r.project_id}`)} className={`rounded-lg border p-2.5 cursor-pointer hover:brightness-110 ${cfg.bg}`}>
                      <div className="flex items-center gap-2 mb-0.5">
                        <Icon className={`w-3.5 h-3.5 ${cfg.color}`} />
                        <span className="text-xs font-medium truncate">{r.project_name}</span>
                      </div>
                      <p className="text-[10px] text-muted-foreground">{r.reasons?.join(", ")}</p>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* Payments */}
          {data.payments?.length > 0 && (
            <div>
              <p className="text-[10px] font-semibold text-muted-foreground uppercase tracking-wider mb-2">{t("dashboard.morningBriefing.payments")}</p>
              <div className="space-y-1.5">
                {data.payments.map((p, i) => (
                  <div key={i} onClick={() => navigate(`/finance/invoices/${p.id}`)} className={`rounded-lg border p-2.5 cursor-pointer hover:brightness-110 ${p.urgency === "overdue" ? "bg-red-500/10 border-red-500/20" : "bg-amber-500/10 border-amber-500/20"}`}>
                    <div className="flex items-center justify-between mb-0.5">
                      <span className="text-xs font-mono">{p.invoice_number}</span>
                      <Badge variant="outline" className={`text-[9px] ${p.urgency === "overdue" ? "text-red-400" : "text-amber-400"}`}>
                        {p.urgency === "overdue" ? t("dashboard.morningBriefing.overdue") : t("dashboard.morningBriefing.dueSoon")}
                      </Badge>
                    </div>
                    <div className="flex justify-between text-[10px]">
                      <span className="text-muted-foreground truncate">{p.counterparty_name}</span>
                      <span className="font-mono font-bold">{money(p.unpaid)}</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Missing */}
          {data.missing_reports?.length > 0 && (
            <div>
              <p className="text-[10px] font-semibold text-muted-foreground uppercase tracking-wider mb-2">{t("dashboard.morningBriefing.missing")}</p>
              <div className="space-y-1.5">
                {data.missing_reports.map((m, i) => (
                  <div key={i} className="rounded-lg border border-border bg-muted/5 p-2.5">
                    <div className="flex items-center gap-2">
                      <FileX className="w-3.5 h-3.5 text-muted-foreground" />
                      <span className="text-xs truncate">{m.project}</span>
                    </div>
                    <p className="text-[10px] text-muted-foreground mt-0.5">{m.reason}</p>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </>)}
    </div>
  );
}
