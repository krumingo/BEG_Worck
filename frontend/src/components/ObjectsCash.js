/**
 * RC90 WP-13 (Р105, Р106) — „Всички обекти: сверка с касата“ and „Обекти на минус“ (FLOW-008).
 * One read: GET /org/objects-cash. The difference between the cash and the objects opens to the
 * movements that belong to no object.
 */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { AlertTriangle, Loader2 } from "lucide-react";
import API from "@/lib/api";
import { money } from "@/lib/i18nUtils";
import { RecordsDialog } from "@/components/ObjectDashboard";

const reasonText = (r, t) => `${t(`wp13.reason.${r.code}`)}${r.amount ? ` (${money(r.amount)})` : ""}`;

export function NegativeObjectsView({ data, t }) {
  if (!data?.negative?.length) return null;
  return (
    <section className="rounded-xl border border-red-500/40 bg-red-500/5 p-5 mb-6" data-testid="negative-objects">
      <h2 className="text-sm font-semibold text-red-400 flex items-center gap-2 mb-3">
        <AlertTriangle className="w-4 h-4" />{t("wp13.negative.list", { count: data.negative.length })}
      </h2>
      <ul className="divide-y divide-border">
        {data.negative.map((p) => (
          <li key={p.id}>
            <Link to={p.link} className="block py-2 hover:bg-muted/40 px-1">
              <span className="flex justify-between gap-3 text-sm">
                <span>{p.code} {p.name}</span>
                <span className="text-red-400 tabular-nums whitespace-nowrap">{money(p.left_after_all)}</span>
              </span>
              <span className="block text-xs text-muted-foreground">
                {p.reasons.map((r) => reasonText(r, t)).join(" · ") || t("wp13.negative.unknown")}
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function ReconciliationView({ data, onOpen, t }) {
  // Р204: the future tranches are named under „Предстои“, never added to it
  const toPay = (r) => (
    <td className={`px-2 py-2 text-right tabular-nums whitespace-nowrap ${r.to_pay < 0 ? "text-red-400" : ""}`}>
      {money(r.to_pay)}
      {r.tranches_future > 0 && <span className="block text-xs font-normal text-muted-foreground" data-testid="recon-future">
        {t("wp13.recon.future", { amount: money(r.tranches_future) })}</span>}
    </td>
  );
  const num = (v) => <td className={`px-2 py-2 text-right tabular-nums whitespace-nowrap ${v < 0 ? "text-red-400" : ""}`}>{money(v)}</td>;
  return (
    <section className="rounded-xl border border-border bg-card p-4 space-y-3" data-testid="reconciliation">
      <div>
        <h2 className="text-sm font-semibold">{t("wp13.recon.title")}</h2>
        <p className="text-xs text-muted-foreground">{t("wp13.recon.hint")}</p>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-xs text-muted-foreground">
              <th className="text-left py-1">{t("wp13.recon.object")}</th>
              {["available", "to_pay", "left_after_all"].map((k, i) => <th key={k} className="text-right px-2">{i + 1}. {t(`wp13.recon.${k}`)}</th>)}
            </tr>
          </thead>
          <tbody>
            {data.projects.map((p) => (
              <tr key={p.id} className="border-t border-border" data-testid="recon-row">
                <td className="py-2">
                  <Link to={p.link} className="hover:underline">{p.code} {p.name}</Link>
                  {p.financially_closed && <span className="ml-2 text-xs text-muted-foreground">{t("wp13.recon.closed")}</span>}
                  {p.is_negative && <span className="block text-xs text-red-400">{p.reasons.map((r) => reasonText(r, t)).join(" · ")}</span>}
                </td>
                {num(p.available)}{toPay(p)}{num(p.left_after_all)}
              </tr>
            ))}
            <tr className="border-t-2 border-border font-semibold" data-testid="recon-total">
              <td className="py-2">{t("wp13.recon.total")}</td>
              {num(data.totals.available)}{toPay(data.totals)}{num(data.totals.left_after_all)}
            </tr>
            <tr className="border-t border-border" data-testid="recon-cash">
              <td className="py-2"><Link to="/finance/accounts" className="hover:underline">{t("wp13.recon.cash")}</Link></td>
              {num(data.cash.balance)}<td /><td />
            </tr>
            <tr className="border-t border-border" data-testid="recon-difference">
              <td className="py-2">{t("wp13.recon.difference")}</td>
              {num(data.cash.difference)}<td /><td />
            </tr>
          </tbody>
        </table>
      </div>
      <ul className="text-sm space-y-1">
        {data.cash.outside.map((o) => (
          <li key={o.kind}>
            <button type="button" onClick={() => onOpen(o.kind)} data-testid={`outside-${o.kind}`}
              className="w-full flex justify-between gap-3 hover:underline text-left">
              <span className="text-muted-foreground">{t(`wp13.outside.${o.kind}`)} ({o.count})</span>
              <span className="tabular-nums">{money(o.amount)}</span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** ``mode="negative"`` — only the card of the main dashboard. */
export default function ObjectsCash({ mode = "full" }) {
  const { t } = useTranslation();
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const [kind, setKind] = useState(null);
  useEffect(() => {
    let alive = true;
    API.get("/org/objects-cash").then((r) => { if (alive) setData(r.data); })
      .catch(() => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, []);
  if (mode === "negative") return <NegativeObjectsView data={data} t={t} />;
  if (failed) return <p className="text-sm text-red-400">{t("wp13.loadFailed")}</p>;
  if (!data) return <Loader2 className="w-5 h-5 animate-spin text-muted-foreground" />;
  return (
    <>
      <NegativeObjectsView data={data} t={t} />
      <ReconciliationView data={data} onOpen={setKind} t={t} />
      <RecordsDialog title={kind ? t(`wp13.outside.${kind}`) : ""} url={kind ? `/org/objects-cash/records?kind=${kind}` : null}
        onClose={() => setKind(null)} />
    </>
  );
}
