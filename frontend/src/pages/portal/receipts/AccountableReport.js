// RC90 WP-08 — the report of one accountable account (Р194(6)): who owes whom, received,
// spent, own money, by project and by document. Computed live by the server from the ledger.
import { useEffect, useState } from "react";
import { listProjects } from "./receiptsApi";
import { PAY_ICON, StatusPill, cash, useText } from "./ui";

export function useNames() {
  const [projects, setProjects] = useState([]);
  useEffect(() => { listProjects().then(setProjects).catch(() => setProjects([])); }, []);
  return (id) => projects.find((p) => p.id === id)?.name || id;
}

const ROWS = ["issued", "spent_accountable", "paid_own", "returned", "reimbursed"];

export default function AccountableReport({ report: r, projectName, own = false }) {
  const t = useText();
  const owes = r.company_owes > 0;
  const headline = owes ? (own ? "owesMe" : "companyOwes") : r.returns_to_company > 0 ? (own ? "atMe" : "atPerson") : "settledZero";
  return (
    <div className="space-y-4" data-testid="accountable-report">
      <div className="rounded-2xl border border-border bg-card p-4 text-center">
        <p className="text-sm text-muted-foreground">{t(`acc.${headline}`)}</p>
        <p className={`text-4xl font-bold ${owes ? "text-amber-600" : ""}`} data-testid="report-balance">{cash(owes ? r.company_owes : r.returns_to_company, r.currency)}</p>
      </div>
      <dl className="space-y-1 rounded-2xl border border-border p-3 text-sm">
        {ROWS.filter((k) => k === "issued" || k === "spent_accountable" || r[k] > 0).map((k) => (
          <div key={k} className="flex justify-between"><dt>{t(`acc.${k}`)}</dt><dd className="font-mono" data-testid={`report-${k}`}>{cash(r[k], r.currency)}</dd></div>
        ))}
      </dl>
      {Object.keys(r.by_project || {}).length > 0 && (
        <section className="space-y-1 text-sm">
          <h3 className="font-semibold">🏗️ {t("acc.byProject")}</h3>
          {Object.entries(r.by_project).map(([id, v]) => (
            <div key={id} className="flex justify-between gap-2"><span className="truncate">{projectName(id)}</span><span className="font-mono">{cash(v, r.currency)}</span></div>
          ))}
        </section>
      )}
      <section className="space-y-1 text-sm">
        <h3 className="font-semibold">🧾 {t("acc.byDocument")}</h3>
        {(r.documents || []).length === 0 && <p className="text-muted-foreground">{t("noReceipts")}</p>}
        {(r.documents || []).slice().reverse().map((d) => (
          <div key={d.id} className="flex items-center gap-2 border-b border-border py-1" data-testid={`doc-${d.id}`}>
            <span aria-hidden="true">{d.unreadable && !d.total ? "⚠️" : PAY_ICON[d.paid_with] || "·"}</span>
            <span className="min-w-0 flex-1 truncate">{d.date || ""} {d.supplier || t("receipt")}</span>
            <span className="font-mono">{cash(d.total, r.currency)}</span>
            <StatusPill status={d.status} />
          </div>
        ))}
      </section>
      {(r.settlements || []).length > 0 && (
        <section className="space-y-1 text-sm">
          <h3 className="font-semibold">✓ {t("acc.settlements")}</h3>
          {r.settlements.slice().reverse().map((s) => <p key={s.id}>{String(s.at).slice(0, 10)} — {cash(s.balance, r.currency)} {s.note}</p>)}
        </section>
      )}
    </div>
  );
}
