/**
 * RC90 WP-14 — „Одобрения“ (FLOW-034 Център за решения): everything that waits for a decision in
 * one place. „Чака мен“ / „Всички“ / „Одобрени, чакат изпълнение“, a filter by kind, approve,
 * refuse with a reason, and a link to the record itself. The list is only a view (GET /approvals);
 * every button calls the record's own existing route (lib/approvals.js).
 * Approving a payment moves no money — „Одобрени, чакат изпълнение“ sends the approved request (§3).
 * fix-14: „Моите заявки“ (what I asked for: waiting, then answered) and „Решени“ (who decided, when,
 * why), by kind, period and page. The address keeps the tab and the one record a notice points to:
 * /approvals?tab=requests&record=<kind>:<id>.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Check, CheckCircle2, ChevronLeft, ChevronRight, ExternalLink, Loader2, RefreshCw, X } from "lucide-react";
import { toast } from "sonner";
import { apiErrorText, createIdempotencyHolder } from "@/lib/idempotency";
import { announceChange, HISTORY_TABS, loadApprovals, localDay, sendCall } from "@/lib/approvals";
import { formatCurrency, formatDate, formatDateTime } from "@/lib/i18nUtils";
import { Button } from "@/components/ui/button";

const TABS = ["mine", "requests", "approved", "decided", "all"];
const OUTCOME_STYLE = {
  approved: "bg-emerald-600/15 text-emerald-600", rejected: "bg-destructive/15 text-destructive",
  returned: "bg-amber-500/15 text-amber-600", withdrawn: "bg-muted text-muted-foreground" };
const slug = (action) => String(action || "").replace(/\./g, "_");

/** The rate of a worker as one text: "Hourly 10 €/ч". Only the finance roles ever receive it. */
function rateText(r, t) {
  if (!r) return "—";
  const parts = [["hourly_rate", "hour"], ["daily_rate", "day"], ["monthly_salary", "month"]]
    .filter(([k]) => r[k]).map(([k, unit]) => `${formatCurrency(r[k])}/${t(`wp14.unit.${unit}`)}`);
  return parts.join(" · ") || "—";
}

/** The facts of one record, in the order a person reads them. */
export function factsOf(item, t) {
  const d = item.details || {};
  const out = [];
  if (d.person) out.push(d.person);
  if (d.advance_type) out.push(t(`wp14.advanceType.${d.advance_type}`, { defaultValue: d.advance_type }));
  if (d.employees) out.push(t("wp14.fact.employees", { n: d.employees }));
  if (d.period_start) out.push(`${formatDate(d.period_start)} – ${formatDate(d.period_end)}`);
  if (d.date) out.push(formatDate(d.date));
  if (d.hours !== undefined) out.push(t("wp14.fact.hours", { n: d.hours }));
  if (d.quantity !== undefined) out.push(`${d.quantity} ${d.unit || ""}`.trim());
  if (d.activity) out.push(d.activity);
  if (d.tranche) out.push(t("wp14.fact.tranche", { n: d.tranche }));
  if (d.description) out.push(d.description);
  if (d.before || d.after) out.push(`${rateText(d.before, t)} → ${rateText(d.after, t)}`);
  if (d.effective_from) out.push(t("wp14.fact.from", { date: formatDate(d.effective_from) }));
  if (d.receipt_no) out.push(`№ ${d.receipt_no}`);
  if (d.items) {
    out.push(d.items.map((i) => `${i.name || "?"} ${i.qty ?? ""} ${i.unit || ""}`.trim()).join(", ")
      + (d.lines > d.items.length ? ` … (${d.lines})` : ""));
  }
  if (d.needed_date) out.push(t("wp14.fact.needed", { date: formatDate(d.needed_date) }));
  [d.brand, d.model, d.serial_no, d.location].filter(Boolean).forEach((x) => out.push(x));
  if (d.entity_type) out.push(t(`wp14.entity.${d.entity_type}`, { defaultValue: d.entity_type }));
  if (d.decided_by) out.push(t("wp14.fact.approvedBy", { name: d.decided_by }));
  return out;
}

function ReasonBox({ kind, withdraw, busy, onCancel, onSend }) {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  const approve = kind === "approve";
  const label = approve ? "wp14.approve" : withdraw ? "wp14.withdraw" : "wp14.reject";
  return (
    <form className="mt-3 space-y-2 rounded-lg bg-muted/50 p-3" data-testid="reason-box"
      onSubmit={(e) => { e.preventDefault(); if (text.trim() && !busy) onSend(text.trim()); }}>
      <label className="block text-sm font-medium">{t(approve ? "wp14.whyApprove" : "wp14.whyReject")}
        <textarea autoFocus rows={2} maxLength={500} value={text} onChange={(e) => setText(e.target.value)} data-testid="reason-text"
          className="mt-1 w-full rounded-md border border-border bg-background p-2 text-base font-normal" /></label>
      <div className="grid grid-cols-2 gap-2">
        <Button type="button" variant="outline" className="h-11" onClick={onCancel}>{t("wp14.cancel")}</Button>
        <Button type="submit" variant={approve ? "default" : "destructive"} className="h-11" disabled={!text.trim() || busy} data-testid="reason-send">{t(label)}</Button>
      </div>
    </form>
  );
}

/** The answer: what, who, when and why. */
function Decision({ item }) {
  const { t } = useTranslation();
  return (
    <div className="mt-2 rounded-lg bg-muted/50 p-3 text-sm" data-testid="decision">
      <p className="flex flex-wrap items-center gap-2">
        <span className={`rounded px-1.5 py-0.5 text-xs font-semibold ${OUTCOME_STYLE[item.outcome] || ""}`} data-testid="outcome">{t(`wp14.outcome.${item.outcome}`)}</span>
        {item.execution && <span className="text-xs text-muted-foreground" data-testid="execution">{t(`wp14.execution.${item.execution}`)}</span>}
        <span className="text-muted-foreground">{t("wp14.decidedBy", {
          name: item.decided_by_name || "—", date: item.decided_at ? formatDateTime(item.decided_at) : "—" })}</span>
      </p>
      {item.decision_reason && <p className="mt-1 break-words" data-testid="decision-reason">{t("wp14.why", { text: item.decision_reason })}</p>}
      {!item.decision_reason && item.outcome === "rejected" && <p className="mt-1 text-muted-foreground">{t("wp14.noReason")}</p>}
    </div>
  );
}

function ApprovalCard({ item, busy, locked, onDecide, onExecute }) {
  const { t } = useTranslation();
  const [ask, setAsk] = useState(null);                 // "approve" | "reject" — which one asks why
  const approve = () => (item.approve?.reason_required ? setAsk("approve") : onDecide(item, "approve"));
  const d = item.details || {};
  return (
    <li className="rounded-xl border border-border bg-card p-4" data-testid={`approval-${item.key}`}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs text-muted-foreground">
            {t(`wp14.kind.${item.kind}`)}{item.action ? ` · ${t(`wp14.action.${slug(item.action)}`, { defaultValue: "" })}` : ""}
            {item.overdue && <span className="ml-2 rounded bg-destructive/15 px-1.5 py-0.5 font-semibold text-destructive" data-testid="overdue">{t("wp14.overdue")}</span>}
          </p>
          <p className="break-words font-semibold text-foreground">{item.title || t("wp14.untitled")}</p>
        </div>
        {typeof item.amount === "number" && (
          <p className="shrink-0 font-mono font-bold" data-testid="amount">{formatCurrency(item.amount, item.currency || "EUR")}</p>)}
      </div>
      {item.project_name && <p className="mt-1 text-sm">🏗️ {item.project_name}</p>}
      <p className="mt-1 break-words text-sm text-muted-foreground" data-testid="facts">{factsOf(item, t).join(" · ")}</p>
      {d.reason && <p className="mt-1 break-words text-sm">„{d.reason}“</p>}
      <p className="mt-1 text-xs text-muted-foreground">
        {t("wp14.askedBy", { name: item.requested_by_name || "—", date: item.requested_at ? formatDate(item.requested_at) : "—" })}</p>
      {item.outcome && <Decision item={item} />}
      {item.blocked && (
        <p className="mt-2 text-sm text-amber-600" data-testid="blocked">
          {t(`wp14.blocked.${item.blocked.code}`, { defaultValue: item.blocked.message })}</p>)}

      {ask ? (
        <ReasonBox kind={ask} withdraw={item.withdraw} busy={locked} onCancel={() => setAsk(null)}
          onSend={(reason) => onDecide(item, ask, reason)} />
      ) : (
        <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:flex-wrap">
          {item.execute && (
            <Button className="h-11 sm:flex-1" disabled={locked} onClick={() => onExecute(item)} data-testid="execute">
              {busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <CheckCircle2 className="mr-1 h-4 w-4" />}
              {t(item.kind === "reversal" ? "wp14.executeReversal" : "wp14.executePayment")}</Button>)}
          {item.can_approve && (
            <Button className="h-11 bg-emerald-600 text-white hover:bg-emerald-700 sm:flex-1" disabled={locked} onClick={approve} data-testid="approve">
              {busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Check className="mr-1 h-4 w-4" />}{t("wp14.approve")}</Button>)}
          {item.can_reject && (
            <Button variant="outline" className="h-11 text-destructive sm:flex-1" disabled={locked} onClick={() => setAsk("reject")} data-testid="reject">
              <X className="mr-1 h-4 w-4" />{t(item.withdraw ? "wp14.withdraw" : "wp14.reject")}</Button>)}
          {item.link && (
            <Button asChild variant={item.approve_in_source ? "default" : "ghost"} className="h-11 sm:flex-1">
              <Link to={item.link} data-testid="open"><ExternalLink className="mr-1 h-4 w-4" />
                {t(item.approve_in_source ? "wp14.openToApprove" : "wp14.open")}</Link></Button>)}
        </div>
      )}
    </li>
  );
}

export default function ApprovalsPage() {
  const { t } = useTranslation();
  const [params, setParams] = useSearchParams();
  const tab = TABS.includes(params.get("tab")) ? params.get("tab") : "mine";
  const past = HISTORY_TABS.includes(tab);
  const record = past ? params.get("record") || "" : "";
  const [kind, setKind] = useState("");
  const [from, setFrom] = useState(() => localDay(30));
  const [to, setTo] = useState("");
  const [page, setPage] = useState(1);
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(null);
  const sending = useRef(false);                        // two clicks in one frame are one request
  const keys = useRef({}).current;
  const asked = useRef(0);

  const load = useCallback(async () => {
    const mine = ++asked.current;                       // an older answer never replaces a newer tab
    try {
      const d = await loadApprovals(tab, record ? "" : kind,
        record ? { record } : past ? { date_from: from, date_to: to, page: page > 1 ? page : null } : {});
      if (mine === asked.current) { setData(d); setError(null); }
    } catch (err) {
      if (mine === asked.current) { setData(null); setError(apiErrorText(err, t("wp14.loadFailed"))); }
    }
  }, [tab, past, record, kind, from, to, page, t]);
  useEffect(() => { setData(null); load(); }, [load]);

  const run = async (item, what, call, extra, done) => {
    if (sending.current) return;
    sending.current = true;
    setBusy(item.key);
    const holder = (keys[`${what}:${item.key}`] = keys[`${what}:${item.key}`] || createIdempotencyHolder());
    try {
      const res = await sendCall(call, extra, holder.keyFor(call.path, extra || {}));
      holder.done();
      // 202: the request differs from the approved one and waits again — nothing was paid
      if (what === "execute" && res?.data?.approval_required) toast.warning(t("wp14.waitsAgain"));
      else toast.success(done);
    } catch (err) {
      if (err?.response) holder.done();                 // the server answered: the next try is a new one
      toast.error(apiErrorText(err, t("wp14.error")));
    } finally {
      await load();
      announceChange();
      sending.current = false;
      setBusy(null);
    }
  };

  const decide = (item, what, reason) => run(item, what, item[what], reason ? { reason } : null,
    t(what === "reject" ? (item.withdraw ? "wp14.withdrawn" : "wp14.rejected")
      : ["payment", "reversal"].includes(item.kind) ? "wp14.approvedPayment" : "wp14.approved"));
  const execute = (item) => run(item, "execute", item.execute, null, t("wp14.executed"));

  const counts = data?.counts || {};
  const tabs = TABS.filter((x) => x !== "approved" || data?.shows_money || tab === "approved");
  const kinds = Object.entries(data?.kinds || {});
  const waiting = data?.waiting || [];
  const items = data?.items || [];
  const pick = (next) => { setKind(""); setPage(1); setParams(next === "mine" ? {} : { tab: next }); };
  const narrow = (set) => (e) => { setPage(1); set(e.target.value); };
  const field = "mt-1 h-11 w-full rounded-md border border-border bg-background px-2 text-base text-foreground";
  const cards = (list) => (
    <ul className="space-y-3">
      {list.map((it) => (
        <ApprovalCard key={it.key} item={it} busy={busy === it.key} locked={!!busy} onDecide={decide} onExecute={execute} />))}
    </ul>
  );

  return (
    <div className="mx-auto max-w-4xl space-y-4 p-4 md:p-6" data-testid="approvals-page">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-foreground">{t("wp14.title")}</h1>
          <p className="text-sm text-muted-foreground">{t("wp14.subtitle")}</p>
        </div>
        <Button variant="ghost" size="icon" className="h-11 w-11" aria-label={t("wp14.refresh")} onClick={load}><RefreshCw className="h-4 w-4" /></Button>
      </div>

      <div className="flex gap-1 overflow-x-auto border-b border-border" role="tablist">
        {tabs.map((x) => (
          <button key={x} type="button" role="tab" aria-selected={tab === x} onClick={() => pick(x)} data-testid={`tab-${x}`}
            className={`min-h-[44px] shrink-0 border-b-2 px-3 text-sm font-medium ${tab === x ? "border-primary text-foreground" : "border-transparent text-muted-foreground"}`}>
            {t(`wp14.tab.${x}`)}{counts[x] !== undefined ? ` (${counts[x]})` : ""}</button>
        ))}
      </div>
      {tab === "approved" && <p className="text-sm text-muted-foreground">{t("wp14.approvedHint")}</p>}

      {past && !record && (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3" data-testid="history-filters">
          <label className="col-span-2 block text-sm text-muted-foreground sm:col-span-1">{t("wp14.filter")}
            <select value={kind} onChange={narrow(setKind)} data-testid="history-kind" className={field}>
              <option value="">{t("wp14.allKinds")}</option>
              {(data?.all_kinds || (kind ? [kind] : [])).map((k) => <option key={k} value={k}>{t(`wp14.kind.${k}`)}</option>)}
            </select></label>
          <label className="block text-sm text-muted-foreground">{t("wp14.from")}
            <input type="date" value={from} max={to || undefined} onChange={narrow(setFrom)} data-testid="history-from" className={field} /></label>
          <label className="block text-sm text-muted-foreground">{t("wp14.to")}
            <input type="date" value={to} min={from || undefined} onChange={narrow(setTo)} data-testid="history-to" className={field} /></label>
        </div>
      )}
      {record && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-muted/50 p-3 text-sm" data-testid="one-record">
          <span>{t("wp14.oneRecord")}</span>
          <Button variant="outline" className="h-11" onClick={() => pick(tab)} data-testid="show-all">{t("wp14.showAll")}</Button>
        </div>
      )}

      {!past && (kinds.length > 1 || kind) && (
        <label className="block text-sm text-muted-foreground">{t("wp14.filter")}
          <select value={kind} onChange={(e) => setKind(e.target.value)} data-testid="kind-filter"
            className="mt-1 h-11 w-full rounded-md border border-border bg-background px-2 text-base text-foreground sm:w-72">
            <option value="">{t("wp14.allKinds")}</option>
            {kinds.map(([k, n]) => <option key={k} value={k}>{`${t(`wp14.kind.${k}`)} (${n})`}</option>)}
            {kind && !data?.kinds?.[kind] && <option value={kind}>{t(`wp14.kind.${kind}`)}</option>}
          </select></label>
      )}

      {error && <p className="rounded-lg bg-destructive/10 p-3 text-sm text-destructive" role="alert">{error}</p>}
      {!data && !error && <div className="flex justify-center py-12"><Loader2 className="h-6 w-6 animate-spin text-primary" /></div>}
      {data?.truncated && <p className="text-sm text-amber-600" data-testid="truncated">{t("wp14.truncated")}</p>}
      {data && items.length === 0 && waiting.length === 0 && (
        <div className="py-12 text-center" data-testid="approvals-empty">
          <CheckCircle2 className="mx-auto mb-2 h-10 w-10 text-emerald-600" />
          <p className="font-medium text-foreground">{t(`wp14.empty.${record ? "record" : tab}`)}</p>
          {tab === "mine" && counts.all > 0 && <p className="mt-1 text-sm text-muted-foreground">{t("wp14.empty.others", { n: counts.all })}</p>}
        </div>
      )}
      {waiting.length > 0 && (
        <section className="space-y-3" data-testid="waiting-list">
          <h2 className="text-sm font-semibold text-muted-foreground">{t("wp14.stillWaiting", { n: waiting.length })}</h2>
          {cards(waiting)}
        </section>
      )}
      {waiting.length > 0 && items.length > 0 && <h2 className="text-sm font-semibold text-muted-foreground">{t("wp14.answered")}</h2>}
      {cards(items)}
      {past && data && (page > 1 || data.has_more) && (
        <div className="flex items-center justify-between gap-2" data-testid="pager">
          <Button variant="outline" className="h-11" disabled={page <= 1} onClick={() => setPage(page - 1)} data-testid="page-prev">
            <ChevronLeft className="mr-1 h-4 w-4" />{t("wp14.newer")}</Button>
          <span className="text-sm text-muted-foreground">{t("wp14.page", { n: page })}</span>
          <Button variant="outline" className="h-11" disabled={!data.has_more} onClick={() => setPage(page + 1)} data-testid="page-next">
            {t("wp14.older")}<ChevronRight className="ml-1 h-4 w-4" /></Button>
        </div>
      )}
    </div>
  );
}
