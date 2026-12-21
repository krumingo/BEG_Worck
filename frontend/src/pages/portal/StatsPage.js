/**
 * RC90 WP-02 — „Статистика“ of the manager: hours and people per object for the day, the week
 * or the month, straight from the reports (Р182, Р189). The company's money is not here — it
 * belongs to the office screens of WP-13.
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { reportLines } from "@/lib/portal/api";
import { MANAGER_ROLES } from "@/lib/portal/registry";
import { countsForDay, fmtHours, hoursByProject, lineStatus, monthOf, sumHours, todayStr, weekOf } from "@/lib/portal/rules";
import { useLoad } from "@/lib/portal/useLoad";
import PortalLayout from "./PortalLayout";
import { Empty, LoadState, Notice } from "./ui";

const range = (kind) => {
  const today = todayStr();
  if (kind === "today") return { from: today, to: today };
  const { from } = kind === "week" ? weekOf(today) : monthOf(today);
  return { from, to: today };
};

export default function StatsPage() {
  const { t } = useTranslation();
  const [kind, setKind] = useState("today");
  const state = useLoad(() => { const r = range(kind); return reportLines({ date_from: r.from, date_to: r.to }); }, [kind]);
  const items = (state.data?.items || []).filter(countsForDay);
  const rows = hoursByProject(items);
  const max = Math.max(...rows.map((r) => r.hours), 1);
  const cards = [
    ["hours", t("wp02.h", { n: fmtHours(sumHours(items)) })],
    ["people", new Set(items.map((l) => l.worker_id)).size],
    ["waiting", t("wp02.h", { n: fmtHours(sumHours(items.filter((l) => lineStatus(l) === "submitted"))) })],
  ];
  return (
    <PortalLayout title={t("wp02.screen.stats")} roles={MANAGER_ROLES} onReload={state.reload} loading={state.loading} testId="portal-stats">
      <div className="mb-4 grid grid-cols-3 gap-2">
        {["today", "week", "month"].map((k) => (
          <button key={k} type="button" aria-pressed={kind === k} onClick={() => setKind(k)} data-testid={`stats-${k}`}
            className={`min-h-[44px] rounded-xl border text-sm font-semibold ${kind === k ? "border-primary bg-primary/10 text-primary" : "border-border bg-card text-muted-foreground"}`}>{t(`wp02.period.${k}`)}</button>
        ))}
      </div>
      <LoadState state={state}>
        <div className="mb-4 grid grid-cols-3 gap-2">
          {cards.map(([k, v]) => (
            <div key={k} className="rounded-xl border border-border bg-card px-2 py-3 text-center" data-testid={`stat-${k}`}>
              <b className="block text-xl text-foreground">{v}</b><span className="text-xs text-muted-foreground">{t(`wp02.stats.${k}`)}</span>
            </div>
          ))}
        </div>
        {state.data?.partial && <Notice tone="warn" testId="stats-partial">{t("wp02.stats.partial", { n: state.data.items.length, all: state.data.total })}</Notice>}
        {!rows.length && <Empty testId="stats-empty">{t("wp02.stats.none")}</Empty>}
        <div className="space-y-2.5">
          {rows.map((r) => (
            <div key={r.project_id || "none"} className="rounded-2xl border border-border bg-card p-3.5" data-testid={`stats-site-${r.project_id || "none"}`}>
              <div className="mb-2 flex items-baseline justify-between gap-3">
                <span className="truncate text-sm font-semibold text-foreground">{r.name || t("wp02.people.noSite")}</span>
                <span className="shrink-0 text-sm text-muted-foreground">{t("wp02.stats.men", { n: r.people })} · <b className="text-foreground">{t("wp02.h", { n: fmtHours(r.hours) })}</b></span>
              </div>
              <div className="h-2 overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-primary" style={{ width: `${Math.round((r.hours / max) * 100)}%` }} /></div>
            </div>
          ))}
        </div>
      </LoadState>
    </PortalLayout>
  );
}
