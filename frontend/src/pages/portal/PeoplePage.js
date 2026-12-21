/**
 * RC90 WP-02 — „Хора“ from the reports (Р189): who reported, on which object and how many
 * hours; who has no report yet; leave and sick. No start time, no "working now", no location.
 */
import { useTranslation } from "react-i18next";
import { personnelToday } from "@/lib/portal/api";
import { MANAGER_ROLES } from "@/lib/portal/registry";
import { fmtHours, groupPeople, personName } from "@/lib/portal/rules";
import { useLoad } from "@/lib/portal/useLoad";
import PortalLayout from "./PortalLayout";
import { Empty, LoadState } from "./ui";

function Group({ id, title, people }) {
  const { t } = useTranslation();
  if (!people.length) return null;
  return (
    <section className="rounded-2xl border border-border bg-card p-4" data-testid={`people-${id}`}>
      <h2 className="mb-1.5 flex justify-between gap-3 text-base font-bold text-foreground"><span className="truncate">{title}</span><span className="text-muted-foreground">{people.length}</span></h2>
      {people.map((p) => (
        <p key={p.id} className="flex justify-between gap-3 py-1.5 text-sm text-foreground" data-testid={`person-${p.id}`}>
          <span className="truncate">{personName(p)}</span>{p.has_report ? <b>{t("wp02.h", { n: fmtHours(p.hours) })}</b> : null}
        </p>
      ))}
    </section>
  );
}

export default function PeoplePage() {
  const { t } = useTranslation();
  const state = useLoad(() => personnelToday(), []);
  const g = groupPeople(state.data?.personnel);
  const reported = g.sites.reduce((s, x) => s + x.people.length, 0);
  const counts = [["reported", reported], ["noReport", g.noReport.length], ["leave", g.leave.length], ["sick", g.sick.length]];
  return (
    <PortalLayout title={t("wp02.screen.people")} roles={MANAGER_ROLES} onReload={state.reload} loading={state.loading} testId="portal-people">
      <LoadState state={state}>
        <div className="mb-4 grid grid-cols-4 gap-2">
          {counts.map(([k, n]) => (
            <div key={k} className="rounded-xl border border-border bg-card px-1 py-3 text-center" data-testid={`count-${k}`}>
              <b className={`block text-2xl ${k === "noReport" && n ? "text-amber-500" : "text-foreground"}`}>{n}</b>
              <span className="text-xs leading-tight text-muted-foreground">{t(`wp02.people.${k}`)}</span>
            </div>
          ))}
        </div>
        <div className="space-y-3">
          {!(state.data?.personnel || []).length && <Empty testId="no-people">{t("wp02.people.none")}</Empty>}
          <Group id="noReport" title={t("wp02.people.noReport")} people={g.noReport} />
          {g.sites.map((s) => <Group key={s.id || "none"} id={`site-${s.id || "none"}`} title={s.name || t("wp02.people.noSite")} people={s.people} />)}
          <Group id="absent" title={t("wp02.people.absent")} people={g.absent} />
          <Group id="leave" title={t("wp02.people.leave")} people={g.leave} />
          <Group id="sick" title={t("wp02.people.sick")} people={g.sick} />
        </div>
      </LoadState>
    </PortalLayout>
  );
}
