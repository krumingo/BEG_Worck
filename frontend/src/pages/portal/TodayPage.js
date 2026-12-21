/**
 * RC90 WP-02 — „Днес“ / „Табло“: the home screen with big tiles per role (Р190, Р192).
 * No start button and no timer (Р189); no money for any role (Р182) — the company money
 * screens stay in the office menu.
 */
import { useEffect } from "react";
import { useAuth } from "@/contexts/AuthContext";
import { useTranslation } from "react-i18next";
import { useOfflineQueue } from "@/lib/offline";
import { keepForOffline, myHours, newAlarms, pendingCustody, personnelToday, reportLines } from "@/lib/portal/api";
import { usePortalNav } from "@/lib/portal/navigation";
import { APPROVER_ROLES, portalKind, tilesFor } from "@/lib/portal/registry";
import { addDays, dayLabel, fmtHours, groupForCheck, groupPeople, todayStr } from "@/lib/portal/rules";
import { useLoad } from "@/lib/portal/useLoad";
import HomeHandovers from "./HomeHandovers";
import OfflineReports from "./OfflineReports";
import PortalLayout from "./PortalLayout";
import { StatusPill, Tile } from "./ui";

export const tileTestId = (to) => `tile-${to.replace(/^\/|\?.*$/g, "").replace(/\//g, "-") || "office"}`;

// The numbers are a help, not a gate: a failed one leaves the tiles usable.
async function loadHome(role) {
  const today = todayStr();
  const kind = portalKind(role);
  if (kind === "manager") {
    const [waiting, people, alarms] = await Promise.all([
      APPROVER_ROLES.includes(role)
        ? reportLines({ report_status: "Submitted", date_from: addDays(today, -60), date_to: today }).catch(() => null) : null,
      personnelToday().catch(() => null),
      newAlarms().catch(() => null),
    ]);
    const g = people ? groupPeople(people.personnel) : null;
    return { waiting: waiting ? groupForCheck(waiting.items).length : null, noReport: g ? g.noReport.length : null, alarms };
  }
  const [mine, custody] = await Promise.all([
    myHours(today, today).catch(() => null),
    pendingCustody().catch(() => []),
  ]);
  return { mine, custody };
}

function MyDay({ mine }) {
  const { t } = useTranslation();
  const lines = mine?.days?.[0]?.lines || [];
  const returned = lines.filter((l) => l.status === "rejected").length;
  const status = returned ? "rejected" : lines.some((l) => l.status === "pending") ? "submitted"
    : lines.some((l) => l.status === "draft") ? "draft" : "approved";
  return (
    <div className="mb-4 flex items-center justify-between gap-3 rounded-2xl border border-border bg-card px-4 py-3.5" data-testid="my-day-summary">
      <span className="text-sm text-muted-foreground">{t("wp02.home.today")}</span>
      {lines.length ? (
        <span className="flex items-center gap-2"><b className="text-xl text-foreground">{t("wp02.h", { n: fmtHours(mine.total_hours) })}</b><StatusPill status={status} /></span>
      ) : <span className="text-sm font-medium text-foreground">{t("wp02.home.noReport")}</span>}
    </div>
  );
}

export default function TodayPage() {
  const { t, i18n } = useTranslation();
  const { user } = useAuth();
  const { go } = usePortalNav();
  const role = user?.role;
  const kind = portalKind(role);
  const state = useLoad(() => loadHome(role), [role]);
  // fix-03d: what a report starts from is kept on the phone while there is a connection
  const { enabled } = useOfflineQueue();
  useEffect(() => { if (enabled) keepForOffline(role); }, [enabled, role]);
  const d = state.data || {};
  const badges = { check: d.waiting, people: d.noReport, alarms: d.alarms };
  // „Проблем“ (WP-16): reports a problem; with new alarms the manager opens them first
  const open = (tile) => go(tile.badge === "alarms" && d.alarms > 0 ? "/alarms" : tile.to);
  return (
    <PortalLayout home title={t(kind === "manager" ? "wp02.screen.board" : "wp02.screen.home")} onReload={state.reload} loading={state.loading} testId="portal-home">
      <p className="-mt-3 mb-4 text-sm text-muted-foreground">{user?.first_name} · {dayLabel(todayStr(), i18n?.language)}</p>
      <OfflineReports onSent={state.reload} />
      {kind !== "manager" && d.mine && <MyDay mine={d.mine} />}
      <HomeHandovers records={d.custody} onOpen={() => go("/tech/tools")} onChanged={state.reload} />
      <div className="grid grid-cols-2 gap-3" data-testid="portal-tiles">
        {tilesFor(role).map((tile) => (
          <Tile key={tile.to} icon={tile.icon} label={t(tile.labelKey)} tone={tile.tone} wide={tile.wide}
            badge={tile.badge ? badges[tile.badge] : null} onClick={() => open(tile)} testId={tileTestId(tile.to)} />
        ))}
      </div>
    </PortalLayout>
  );
}
