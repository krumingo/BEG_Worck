/** RC90 WP-02 — „Часове“: my hours by week or month (Р182: hours, never money). GET /my-hours-summary. */
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { myHours } from "@/lib/portal/api";
import { dayLabel, fmtHours, monthOf, OVER_8, shiftPeriod, todayStr, weekOf } from "@/lib/portal/rules";
import { useLoad } from "@/lib/portal/useLoad";
import PortalLayout from "./PortalLayout";
import { Empty, LoadState, StatusPill } from "./ui";

const STATUS = { approved: "approved", pending: "submitted", draft: "draft", rejected: "rejected" };

export default function HoursPage() {
  const { t, i18n } = useTranslation();
  const today = todayStr();
  const [kind, setKind] = useState("week");
  // RC90 fix-14: the notice of a refused report opens the week of that day (?date=YYYY-MM-DD)
  const asked = useSearchParams()[0].get("date");
  const [period, setPeriod] = useState(() => weekOf(/^\d{4}-\d{2}-\d{2}$/.test(asked || "") && asked <= today ? asked : today));
  const state = useLoad(() => myHours(period.from, period.to), [period.from, period.to]);
  const d = state.data;
  const choose = (k) => { setKind(k); setPeriod(k === "week" ? weekOf(today) : monthOf(today)); };
  const arrow = "flex h-11 w-11 items-center justify-center rounded-xl border border-border text-foreground active:bg-muted disabled:opacity-40";
  return (
    <PortalLayout title={t("wp02.screen.hours")} onReload={state.reload} loading={state.loading} testId="portal-hours">
      <div className="mb-3 grid grid-cols-2 gap-2">
        {["week", "month"].map((k) => (
          <button key={k} type="button" aria-pressed={kind === k} onClick={() => choose(k)} data-testid={`period-${k}`}
            className={`min-h-[44px] rounded-xl border text-sm font-semibold ${kind === k ? "border-primary bg-primary/10 text-primary" : "border-border bg-card text-muted-foreground"}`}>{t(`wp02.period.${k}`)}</button>
        ))}
      </div>
      <div className="mb-4 flex items-center justify-between gap-2">
        <button type="button" className={arrow} aria-label={t("wp02.period.prev")} onClick={() => setPeriod(shiftPeriod(kind, period.from, -1))} data-testid="period-prev"><ChevronLeft className="h-5 w-5" /></button>
        <span className="text-sm font-medium text-foreground" data-testid="period-label">{dayLabel(period.from, i18n?.language)} – {dayLabel(period.to, i18n?.language)}</span>
        <button type="button" className={arrow} aria-label={t("wp02.period.next")} disabled={period.to >= today} onClick={() => setPeriod(shiftPeriod(kind, period.from, 1))} data-testid="period-next"><ChevronRight className="h-5 w-5" /></button>
      </div>
      <LoadState state={state}>
        {d && (
          <>
            <div className="mb-4 rounded-2xl border border-border bg-card p-4">
              <p className="text-4xl font-bold text-foreground" data-testid="hours-total">{t("wp02.h", { n: fmtHours(d.total_hours) })}</p>
              <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted-foreground">
                <span>{t("wp02.hoursOf.approved", { n: fmtHours(d.approved_hours) })}</span>
                <span>{t("wp02.hoursOf.pending", { n: fmtHours(d.pending_hours) })}</span>
                {d.rejected_hours > 0 && <span className="text-red-500">{t("wp02.hoursOf.rejected", { n: fmtHours(d.rejected_hours) })}</span>}
                <span>{t("wp02.hoursOf.days", { n: d.days_worked || 0 })}</span>
              </div>
            </div>
            {!(d.days || []).length && <Empty testId="no-hours">{t("wp02.hoursOf.none")}</Empty>}
            <div className="space-y-2.5">
              {(d.days || []).map((day) => (
                <div key={day.date} className={`rounded-2xl border bg-card p-3.5 ${day.date === asked ? "border-primary" : "border-border"}`} data-testid={`day-${day.date}`}>
                  <div className="mb-2 flex items-baseline justify-between">
                    <span className="text-sm font-semibold text-foreground">{dayLabel(day.date, i18n?.language)}</span>
                    <b className={day.total_hours > OVER_8 ? "text-orange-500" : "text-foreground"}>{t("wp02.h", { n: fmtHours(day.total_hours) })}</b>
                  </div>
                  {(day.lines || []).map((l, i) => (
                    // eslint-disable-next-line react/no-array-index-key
                    <div key={i} className="flex items-center justify-between gap-3 border-t border-border py-2 text-sm">
                      <span className="min-w-0 flex-1"><span className="block truncate text-foreground">{l.project_name || l.project_code || "—"}</span><span className="block truncate text-xs text-muted-foreground">{l.smr_type}</span></span>
                      <span className="text-foreground">{t("wp02.h", { n: fmtHours(l.hours) })}</span>
                      <StatusPill status={STATUS[l.status] || "submitted"} />
                    </div>
                  ))}
                </div>
              ))}
            </div>
          </>
        )}
      </LoadState>
    </PortalLayout>
  );
}
