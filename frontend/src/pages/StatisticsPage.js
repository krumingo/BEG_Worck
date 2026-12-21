/**
 * RC90 WP-13 — „Статистика“ (Р182) for the manager: фирма (хора), фирма-финанси, обекти, and
 * the comparison of the objects with the cash (Р105). Read only; „пари вижда само
 * управителят“ — the route and the server let in the finance roles only.
 */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { Loader2 } from "lucide-react";
import API from "@/lib/api";
import { money, formatDate } from "@/lib/i18nUtils";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import ObjectsCash from "@/components/ObjectsCash";

const GROUPS = ["reported", "not_reported", "vacation", "sick", "absence", "rest"];

export function PeopleBlock({ people, t }) {
  const [open, setOpen] = useState(null);
  return (
    <section className="rounded-xl border border-border bg-card p-4 space-y-3" data-testid="stats-people">
      <h2 className="text-sm font-semibold">{t("wp13.stats.people")} — {people.people}</h2>
      {!people.workday && <p className="text-xs text-muted-foreground" data-testid="not-workday">{t("wp13.stats.notWorkday")}</p>}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2">
        {GROUPS.map((g) => (
          <button key={g} type="button" onClick={() => setOpen(open === g ? null : g)} aria-expanded={open === g} data-testid={`people-${g}`}
            className="rounded-lg border border-border p-3 text-left hover:border-primary/60">
            <span className="block text-xl font-bold tabular-nums">{people[g].count}</span>
            <span className="block text-xs text-muted-foreground">{t(`wp13.stats.${g}`)}</span>
          </button>
        ))}
      </div>
      {open && (
        <ul className="text-sm divide-y divide-border" data-testid="people-list">
          {people[open].people.map((p) => (
            <li key={p.id}><Link className="flex justify-between py-1.5 hover:underline" to={`/all-reports?worker_id=${p.id}`}>
              <span>{p.name}</span><span className="text-muted-foreground">{p.hours ? `${p.hours} ${t("wp13.hours")}` : ""}</span></Link></li>
          ))}
          {people[open].count === 0 && <li className="text-muted-foreground">{t("wp13.noRecords")}</li>}
        </ul>
      )}
    </section>
  );
}

function Stat({ label, value, sub, to }) {
  return (
    <Link to={to} className="rounded-lg border border-border p-3 hover:border-primary/60 block">
      <span className="block text-xs text-muted-foreground">{label}</span>
      <span className="block text-lg font-bold tabular-nums">{value}</span>
      {sub && <span className="block text-[11px] text-muted-foreground">{sub}</span>}
    </Link>
  );
}

export function FinanceBlock({ fin, profit, t }) {
  const inv = fin.invoices;
  return (
    <section className="rounded-xl border border-border bg-card p-4 space-y-4" data-testid="stats-finance">
      <h2 className="text-sm font-semibold">{t("wp13.stats.finance")}</h2>
      <table className="w-full text-sm" data-testid="turnover">
        <thead><tr className="text-xs text-muted-foreground">
          <th className="text-left">{t("wp13.stats.turnover")}</th>
          <th className="text-right">{t("wp13.stats.invoiced")}</th><th className="text-right">{t("wp13.stats.received")}</th>
        </tr></thead>
        <tbody>
          {["day", "week", "month"].map((k) => (
            <tr key={k} className="border-t border-border">
              <td className="py-2">{t(`wp13.stats.${k}`)}</td>
              <td className="text-right tabular-nums">{money(fin.turnover[k].invoiced)}</td>
              <td className="text-right tabular-nums">{money(fin.turnover[k].received)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2">
        <Stat to="/finance/accounts" label={t("wp13.stats.cash")} value={money(fin.cash.balance)}
          sub={fin.cash.accounts.map((a) => `${a.name}: ${money(a.balance)}`).join(" · ")} />
        <Stat to={inv.link} label={t("wp13.stats.invPaid", { count: inv.paid.count })} value={money(inv.paid.amount)} />
        <Stat to={inv.link} label={t("wp13.stats.invUnpaid", { count: inv.unpaid.count })} value={money(inv.unpaid.amount)}
          sub={inv.overdue.count ? t("wp13.stats.overdue", { count: inv.overdue.count, amount: money(inv.overdue.amount) }) : null} />
        <Stat to="/pay-runs" label={t("wp13.stats.salaries")} value={money(fin.salaries.paid_month)}
          sub={t("wp13.stats.salariesUnpaid", { amount: money(fin.salaries.unpaid) })} />
        {profit && <Stat to="/finance" label={t("wp13.stats.profit")} value={money(profit.totals.profit, { vat: "excl" })}
          sub={profit.closed_count ? t("wp13.stats.closedCount", { count: profit.closed_count }) : null} />}
      </div>
    </section>
  );
}

export function ProjectsTable({ rows, t }) {
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-3" data-testid="stats-projects">
      {rows.map((p) => (
        <Link key={p.id} to={p.link} data-testid="stats-project"
          className={`rounded-xl border p-4 block hover:border-primary/60 ${p.is_negative ? "border-red-500/50" : "border-border"} bg-card`}>
          <span className="flex justify-between gap-2 font-semibold text-sm">
            <span>{p.code} {p.name}</span>
            <span className={p.available < 0 ? "text-red-400" : ""}>{money(p.available)}</span>
          </span>
          <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
            {[
              ["pdReported", `${p.person_days.reported}`],
              ["pdLeft", p.person_days.left == null ? t("wp13.stats.noPlan") : `${p.person_days.left}`],
              ["deadline", p.deadline ? `${formatDate(p.deadline)}${p.overdue ? ` — ${t("wp13.stats.late")}` : ` (${p.workdays_left} ${t("wp13.stats.wd")})`}` : "—"],
              ["peopleNeeded", p.people_needed == null ? "—" : p.people_needed],
              ["requests", `${p.requests.waiting} / ${p.requests.open}`],
              ["orders", p.orders_open_lines],
              ["machines", p.machines],
              ["laborMoney", `${money(p.salaries.paid)} / ${money(p.salaries.unpaid)}`],
              ["materialsMoney", `${money(p.materials.paid)} / ${money(p.materials.delivered_unpaid)}`],
            ].map(([k, v]) => (
              <div key={k} className="flex justify-between gap-2 border-b border-border/50 py-0.5">
                <dt className="text-muted-foreground">{t(`wp13.stats.${k}`)}</dt><dd className="tabular-nums text-right">{v}</dd>
              </div>
            ))}
          </dl>
        </Link>
      ))}
      {rows.length === 0 && <p className="text-sm text-muted-foreground">{t("wp13.noRecords")}</p>}
    </div>
  );
}

export default function StatisticsPage() {
  const { t } = useTranslation();
  const [day, setDay] = useState("");
  const [tab, setTab] = useState("company");
  const [stats, setStats] = useState(null);
  const [profit, setProfit] = useState(null);
  const [projects, setProjects] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let alive = true;
    setFailed(false);
    API.get("/reports/manager-stats", { params: day ? { date: day } : {} })
      .then((r) => { if (alive) setStats(r.data); }).catch(() => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, [day]);
  useEffect(() => {
    let alive = true;
    API.get("/org/pnl-overview").then((r) => { if (alive) setProfit(r.data); }).catch(() => {});
    return () => { alive = false; };
  }, []);
  useEffect(() => {
    if (tab !== "projects" || projects) return undefined;
    let alive = true;
    API.get("/reports/manager-stats/projects").then((r) => { if (alive) setProjects(r.data.projects); })
      .catch(() => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, [tab, projects]);

  const wait = <Loader2 className="w-5 h-5 animate-spin text-muted-foreground" />;
  return (
    <div className="p-4 sm:p-8 max-w-[1200px] space-y-4" data-testid="statistics-page">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-bold">{t("wp13.stats.title")}</h1>
        <label className="flex items-center gap-2 text-sm">{t("wp13.stats.date")}
          <Input type="date" value={day || stats?.people?.date || ""} onChange={(e) => setDay(e.target.value)} className="w-40" data-testid="stats-date" />
        </label>
      </div>
      {failed && <p className="text-sm text-red-400" data-testid="stats-failed">{t("wp13.loadFailed")}</p>}
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList>
          <TabsTrigger value="company">{t("wp13.stats.company")}</TabsTrigger>
          <TabsTrigger value="projects">{t("wp13.stats.projects")}</TabsTrigger>
          <TabsTrigger value="cash">{t("wp13.stats.recon")}</TabsTrigger>
        </TabsList>
        <TabsContent value="company" className="space-y-4 mt-4">
          {stats ? <><PeopleBlock people={stats.people} t={t} /><FinanceBlock fin={stats.finance} profit={profit} t={t} /></> : !failed && wait}
        </TabsContent>
        <TabsContent value="projects" className="mt-4">
          {projects ? <ProjectsTable rows={projects} t={t} /> : !failed && wait}
        </TabsContent>
        <TabsContent value="cash" className="mt-4 space-y-4">{tab === "cash" && <ObjectsCash />}</TabsContent>
      </Tabs>
    </div>
  );
}
