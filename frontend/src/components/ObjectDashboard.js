/**
 * RC90 WP-13 — the object dashboard (Р106, approved mock-up v3; Р102, Р103, Р105; FLOW-008).
 *
 * „Парични потоци“ in 3 rows, invoices to the client, labor per СМР, materials, the advance
 * block, the reasons of an object „на минус“ and the pending positions. The server computes
 * every number (GET /projects/{id}/object-dashboard); a click on ANY number opens the records
 * under it (…/records?figure=) and each record opens its own screen. Nothing is calculated here.
 */
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { AlertTriangle, ChevronRight, Loader2, Wallet } from "lucide-react";
import API from "@/lib/api";
import { money, formatDate } from "@/lib/i18nUtils";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";

/** Р102 / Р106 colours: paid — graphite, approved — blue, forecast — green, the rest — light. */
export const COLORS = { paid: "#6b7680", approved: "#2563b8", reported: "#2f8a4f", left: "#cfd6d2" };

/** The records under a figure — one window for the dashboard, „Статистика“ and the reconciliation. */
export function RecordsDialog({ title, url, onClose }) {
  const { t } = useTranslation();
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!url) return undefined;
    let alive = true;
    setData(null);
    setFailed(false);
    API.get(url).then((r) => { if (alive) setData(r.data); })
      .catch(() => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, [url]);
  return (
    <Dialog open={!!url} onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto" aria-describedby={undefined} data-testid="records-dialog">
        <DialogHeader><DialogTitle>{title}</DialogTitle></DialogHeader>
        <RecordsList data={data} failed={failed} t={t} />
      </DialogContent>
    </Dialog>
  );
}

export function RecordsList({ data, failed, t }) {
  if (failed) return <p className="text-sm text-red-400" data-testid="records-failed">{t("wp13.loadFailed")}</p>;
  if (!data) return <Loader2 className="w-5 h-5 animate-spin text-muted-foreground" />;
  return (
    <div className="space-y-3">
      {data.formula && (
        <p className="text-xs text-muted-foreground" data-testid="records-formula">
          {data.formula.map((p, i) => (
            <span key={p.figure}>
              {p.sign < 0 ? " − " : i ? " + " : ""}{t(`wp13.fig.${p.figure}`)} {money(p.amount)}
            </span>
          ))}
          {" = "}<b className="text-foreground">{money(data.amount)}</b>
        </p>
      )}
      {data.records.length === 0 && <p className="text-sm text-muted-foreground">{t("wp13.noRecords")}</p>}
      <ul className="divide-y divide-border">
        {data.records.map((r, i) => (
          <li key={`${r.type}:${r.id}:${r.figure || ""}:${i}`}>
            <Link to={r.link || "#"} className="flex items-center gap-3 py-2 hover:bg-muted/40 px-1" data-testid="record-row">
              <span className="text-xs text-muted-foreground w-24 shrink-0">{r.date ? formatDate(r.date) : "—"}</span>
              <span className="flex-1 min-w-0 text-sm">
                <span className="block truncate">{r.label}</span>
                <span className="block text-xs text-muted-foreground truncate">
                  {[r.activity, r.hours != null ? `${r.hours} ${t("wp13.hours")}` : null, r.supplier, r.invoice_no,
                    r.qty != null ? `${r.qty} ${r.unit || ""}` : null].filter(Boolean).join(" · ")}
                </span>
              </span>
              <span className={`text-sm tabular-nums whitespace-nowrap ${r.amount < 0 ? "text-red-400" : ""}`}>
                {r.keep && !r.amount ? "—" : money(r.amount)}
              </span>
              <ChevronRight className="w-4 h-4 text-muted-foreground shrink-0" />
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Tile({ fig, id, sign, strong, onOpen, t, note }) {
  if (!fig) return null;
  const negative = fig.amount < 0;
  return (
    <button type="button" onClick={() => onOpen(id)} data-testid={`fig-${id}`}
      className={`text-left rounded-lg border p-3 transition-colors hover:border-primary/60 focus-visible:ring-2 focus-visible:ring-ring ${
        strong ? (negative ? "border-red-500/60 bg-red-500/10" : "border-emerald-500/50 bg-emerald-500/10") : "border-border bg-card"}`}>
      <span className="block text-xs text-muted-foreground">{sign ? `${sign} ` : ""}{t(`wp13.fig.${id}`)}</span>
      <span className={`block text-lg font-bold tabular-nums ${negative ? "text-red-400" : "text-foreground"}`}>{money(fig.amount)}</span>
      <span className="block text-[11px] text-muted-foreground">
        {note || t("wp13.records", { count: fig.count })}
      </span>
    </button>
  );
}

function Row({ children, testId }) {
  return <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2" data-testid={testId}>{children}</div>;
}

function Block({ title, hint, children, testId }) {
  return (
    <section className="rounded-xl border border-border bg-card/60 p-4 space-y-3" data-testid={testId}>
      <div>
        <h3 className="text-sm font-semibold text-foreground">{title}</h3>
        {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
      </div>
      {children}
    </section>
  );
}

/** Paid / approved / reported as parts of the budget (or of the spent when there is none). */
export function laborParts(row) {
  const spent = row.paid + row.approved + row.reported;
  const whole = Math.max(row.budget || 0, spent);
  if (!whole) return [];
  return ["paid", "approved", "reported"].map((k) => ({ key: k, pct: Math.round((row[k] / whole) * 1000) / 10 }));
}

export function LaborTable({ labor, onOpenActivity, t }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" data-testid="labor-table">
        <thead>
          <tr className="text-xs text-muted-foreground text-right">
            <th className="text-left py-1 pr-2">{t("wp13.labor.activity")}</th>
            {["budget", "paid", "approved", "reported", "left"].map((k) => <th key={k} className="py-1 px-2">{t(`wp13.labor.${k}`)}</th>)}
          </tr>
        </thead>
        <tbody>
          {labor.by_activity.map((r) => (
            <tr key={r.key} className="border-t border-border hover:bg-muted/40 cursor-pointer" data-testid="labor-row"
              onClick={() => onOpenActivity(r.activity)}>
              <td className="py-2 pr-2">
                <button type="button" className="text-left hover:underline">{r.activity}</button>
                <span className="flex h-1.5 mt-1 rounded overflow-hidden min-w-[120px]" style={{ background: COLORS.left }} aria-hidden="true">
                  {laborParts(r).map((p) => <span key={p.key} style={{ width: `${p.pct}%`, background: COLORS[p.key] }} />)}
                </span>
              </td>
              {["budget", "paid", "approved", "reported", "left"].map((k) => (
                <td key={k} className={`px-2 text-right tabular-nums whitespace-nowrap ${r[k] < 0 ? "text-red-400" : ""}`}>
                  {r[k] == null ? "—" : money(r[k])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {labor.by_activity.length === 0 && <p className="text-sm text-muted-foreground">{t("wp13.noRecords")}</p>}
    </div>
  );
}

export function NegativeReasons({ negative, onOpen, t }) {
  if (!negative?.is_negative) return null;
  return (
    <section className="rounded-xl border border-red-500/50 bg-red-500/10 p-4" data-testid="negative-reasons">
      <h3 className="text-sm font-semibold text-red-400 flex items-center gap-2">
        <AlertTriangle className="w-4 h-4" />{t("wp13.negative.title")}
      </h3>
      {negative.reasons.length === 0 && <p className="text-sm">{t("wp13.negative.unknown")}</p>}
      <ul className="mt-2 space-y-1">
        {negative.reasons.map((r) => (
          <li key={r.code}>
            <button type="button" className="text-sm hover:underline text-left" onClick={() => onOpen(r.figure)}>
              {t(`wp13.reason.${r.code}`)}{r.amount ? ` — ${money(r.amount)}` : ""}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function ObjectDashboardView({ data, onOpen, onOpenActivity, t }) {
  const f = data.figures;
  const tile = (id, extra = {}) => <Tile key={id} id={id} fig={f[id]} onOpen={onOpen} t={t} {...extra} />;
  const quiet = (id) => (f[id]?.count || f[id]?.amount ? tile(id) : null);
  return (
    <div className="space-y-4" data-testid="object-dashboard">
      {data.project.financially_closed && (
        <p className="rounded-lg border border-border bg-muted/40 px-3 py-2 text-sm" data-testid="financially-closed">
          {t("wp13.closed")}
        </p>
      )}
      <NegativeReasons negative={data.negative} onOpen={onOpen} t={t} />

      <Block title={t("wp13.cash.title")} hint={t("wp13.cash.hint")} testId="cash-block">
        <Row testId="cash-row-1">
          {tile("contract")}{tile("client_paid", { sign: "−", note: t("wp13.cash.split", {
            advance: money(f.client_paid_advance.amount), invoices: money(f.client_paid_invoices.amount) }) })}
          {tile("contract_left", { sign: "=" })}
        </Row>
        <Row testId="cash-row-2">
          {tile("client_paid")}{tile("labor_paid", { sign: "−" })}{tile("materials_paid", { sign: "−" })}
          {tile("other_paid", { sign: "−" })}{tile("available", { sign: "=", strong: true })}
        </Row>
        <Row testId="cash-row-3">
          {tile("available")}{tile("labor_unpaid", { sign: "−" })}{tile("materials_delivered_unpaid", { sign: "−" })}
          {tile("other_unpaid", { sign: "−" })}{tile("left_after_all", { sign: "=", strong: true })}
        </Row>
        <div className="text-xs text-muted-foreground space-y-1" data-testid="not-due-yet">
          <p className="font-medium">{t("wp13.cash.notDue")}</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="hover:underline" onClick={() => onOpen("materials_ordered")}>
              {t("wp13.cash.ordered", { count: f.materials_ordered.count })}</button>
            <button type="button" className="hover:underline" onClick={() => onOpen("materials_waiting_unpaid")}>
              {t("wp13.fig.materials_waiting_unpaid")}: {money(f.materials_waiting_unpaid.amount)}</button>
            <button type="button" className="hover:underline" onClick={() => onOpen("labor_reported")}>
              {t("wp13.fig.labor_reported")}: {money(f.labor_reported.amount)}</button>
          </div>
          {f.tranches_future?.count > 0 && (
            <button type="button" data-testid="tranches-future" onClick={() => onOpen("tranches_future")}
              className="w-full flex justify-between gap-3 rounded-lg border border-border px-3 py-2 text-sm text-left hover:bg-muted/40">
              <span>{t("wp13.fig.tranches_future")} ({f.tranches_future.count})
                <span className="block text-xs text-muted-foreground">{t("wp13.cash.futureNote")}</span></span>
              <span className="tabular-nums whitespace-nowrap text-foreground">{money(f.tranches_future.amount)}</span>
            </button>
          )}
          <p data-testid="to-completion">
            {data.to_completion.amount == null ? t(data.to_completion.missing === "no_contract" ? "wp13.cash.noContract" : "wp13.cash.noBudget")
              : <button type="button" className="hover:underline" onClick={() => onOpen("budget")}>
                {t("wp13.cash.toCompletion")}: <b className="text-foreground">{money(data.to_completion.amount, { vat: "excl" })}</b></button>}
          </p>
        </div>
      </Block>

      <Block title={t("wp13.invoices.title")} testId="invoices-block">
        <Row>{tile("invoices_paid")}{tile("invoices_partial", { note: t("wp13.invoices.partialNote", {
          paid: money(f.invoices_partial.paid), left: money(f.invoices_partial.left) }) })}
        {tile("invoices_waiting")}{tile("to_invoice")}{quiet("acts_not_invoiced")}</Row>
      </Block>

      {(f.advance_received.count > 0 || f.advance_unpaid.count > 0) && (
        <Block title={t("wp13.advance.title")} hint={t("wp13.advance.hint")} testId="advance-block">
          <Row>{tile("advance_received")}{tile("advance_offset", { sign: "−" })}{tile("advance_left", { sign: "=" })}
            {tile("advance_coverage", { strong: true })}{quiet("advance_unpaid")}</Row>
        </Block>
      )}

      <Block title={t("wp13.labor.title")} hint={data.labor.budget_source === "offer" ? t("wp13.budgetFromOffer") : null} testId="labor-block">
        <Row>{tile("labor_paid")}{tile("labor_unpaid")}{tile("labor_reported")}{quiet("labor_clock")}</Row>
        <LaborTable labor={data.labor} onOpenActivity={onOpenActivity} t={t} />
      </Block>

      <Block title={t("wp13.materials.title")} hint={data.materials.left == null ? null
        : t("wp13.materials.left", { left: money(data.materials.left, { vat: "excl" }), budget: money(data.materials.budget) })} testId="materials-block">
        <Row>{tile("materials_waiting_unpaid")}{tile("materials_delivered_unpaid")}{tile("materials_delivered_paid")}
          {quiet("materials_waiting_paid")}{quiet("materials_from_stock")}</Row>
      </Block>

      <Block title={t("wp13.result.title")} hint={t("wp13.result.hint")} testId="result-block">
        <p className="text-sm">
          {t("wp13.result.revenue")} <b>{money(data.result.revenue)}</b> − {t("wp13.result.expense")} <b>{money(data.result.expense)}</b>
          {" = "}{t("wp13.result.profit")} <b className={data.result.gross_profit < 0 ? "text-red-400" : "text-emerald-400"}>{money(data.result.gross_profit)}</b>
        </p>
      </Block>

      {data.pending.length > 0 && (
        <Block title={t("wp13.pending.title")} testId="pending-block">
          <ul className="divide-y divide-border">
            {data.pending.map((p) => (
              <li key={p.figure}>
                <button type="button" onClick={() => onOpen(p.figure)} data-testid={`pending-${p.figure}`}
                  className="w-full flex items-center justify-between gap-3 py-2 text-sm hover:bg-muted/40 text-left">
                  <span>{t(`wp13.fig.${p.figure}`)} <span className="text-muted-foreground">({p.count})</span></span>
                  <span className="tabular-nums">{p.amount ? money(p.amount) : "—"}</span>
                </button>
              </li>
            ))}
          </ul>
        </Block>
      )}
    </div>
  );
}

export default function ObjectDashboard({ projectId, refreshKey }) {
  const { t } = useTranslation();
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(null);
  useEffect(() => {
    let alive = true;
    setFailed(false);
    API.get(`/projects/${projectId}/object-dashboard`)
      .then((r) => { if (alive) setData(r.data); })
      .catch(() => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, [projectId, refreshKey]);
  const base = `/projects/${projectId}/object-dashboard/records?figure=`;
  const onOpen = useCallback((id) => setOpen({
    title: id === "budget" ? t("wp13.budget") : t(`wp13.fig.${id}`), url: `${base}${id}` }), [base, t]);
  const onOpenActivity = useCallback((name) => setOpen({
    title: name, url: `${base}labor_activity&activity=${encodeURIComponent(name)}` }), [base]);
  if (failed) return <p className="text-sm text-red-400" data-testid="object-dashboard-failed">{t("wp13.loadFailed")}</p>;
  if (!data) return <div className="flex items-center gap-2 text-sm text-muted-foreground"><Wallet className="w-4 h-4" /><Loader2 className="w-4 h-4 animate-spin" /></div>;
  return (
    <>
      <ObjectDashboardView data={data} onOpen={onOpen} onOpenActivity={onOpenActivity} t={t} />
      <RecordsDialog title={open?.title} url={open?.url} onClose={() => setOpen(null)} />
    </>
  );
}
