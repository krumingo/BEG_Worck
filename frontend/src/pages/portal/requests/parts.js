// RC90 WP-06 — what every request shows: number, object, lines, the owner's answer, the steps.
import { useTranslation } from "react-i18next";
import { Check } from "lucide-react";
import { bucketOf, fmtQty, openClaims, openRest, requestStep } from "@/lib/portal/deliveries";
import { formatDateTime } from "@/lib/i18nUtils";
import { Card, LineName, Notice, Pill } from "../delivery/ui";

const STATUS_TONE = { wait: "info", progress: "warn", done: "ok", refused: "bad" };
const STEPS = ["asked", "approved", "loaded", "unloaded", "accepted"];
const STAGE_TONE = { pick: "warn", load: "info", road: "info", arrived: "warn", rest: "warn", recv: "ok", closed: "neutral" };

export function StatusPill({ req }) {
  const { t } = useTranslation();
  return <Pill tone={req.status === "part" ? "warn" : STATUS_TONE[bucketOf(req)]} testId={`status-${req.id}`}>
    {t(`wp05.status.${req.status}`, req.status)}</Pill>;
}

export const whenLabel = (req, t) => t(`wp06.when.${req.needed_when || "today"}`, req.needed_when || "");

export function sourceLabel(source, t) {
  if (!source || !source.type) return "";
  if (source.type === "supplier") return source.supplier_name || t("wp06.source.supplier");
  return source.name || t("wp06.source.warehouse");
}

/** What the owner answered (Р186): waits / approved — from where, who brings it / refused — why. */
export function OwnerAnswer({ req }) {
  const { t } = useTranslation();
  const b = bucketOf(req);
  if (b === "wait") return <p className="text-sm text-blue-300" data-testid={`answer-${req.id}`}>{t("wp06.answer.wait")}</p>;
  if (req.status === "rejected") {
    return <p className="break-words text-sm font-medium text-red-300" data-testid={`answer-${req.id}`}>
      {t("wp06.answer.rejected", { reason: req.rejected_reason || "—" })}</p>;
  }
  if (!req.source) return null;
  return <p className="text-sm text-emerald-300" data-testid={`answer-${req.id}`}>
    {t("wp06.answer.approved", { from: sourceLabel(req.source, t), who: t(`wp06.mode.${req.delivery_mode || "pool"}`) })}</p>;
}

export function Warnings({ req }) {
  const { t } = useTranslation();
  if (bucketOf(req) !== "progress") return null;
  const s = req.summary || {};
  const rows = [
    s.untaken > 0 && t("wp06.warn.untaken", { n: s.untaken }),
    s.open_rests > 0 && t("wp06.warn.rests", { n: s.open_rests }),
    s.open_claims > 0 && t("wp06.warn.claims", { n: s.open_claims }),
  ].filter(Boolean);
  if (!rows.length) return null;
  return <div className="mt-2 flex flex-wrap gap-1.5" data-testid={`warnings-${req.id}`}>
    {rows.map((r) => <Pill key={r} tone="warn">{r}</Pill>)}</div>;
}

export function StepBar({ req }) {
  const { t } = useTranslation();
  if (bucketOf(req) === "refused") return null;
  const at = requestStep(req);
  return (
    <ol className="mt-3 grid grid-cols-5 gap-1" data-testid={`steps-${req.id}`} data-step={at}>
      {STEPS.map((s, i) => (
        <li key={s} className="min-w-0" aria-current={i === at ? "step" : undefined}>
          <span className={`block h-1.5 rounded-full ${i <= at ? "bg-primary" : "bg-muted"}`} />
          <span className={`mt-1 block truncate text-[10px] ${i <= at ? "text-foreground" : "text-muted-foreground"}`}>{t(`wp06.step.${s}`)}</span>
        </li>
      ))}
    </ol>
  );
}

export function RequestCard({ req, onOpen, showAuthor }) {
  const { t } = useTranslation();
  const lines = req.lines || [];
  return (
    <button type="button" onClick={() => onOpen(req)} data-testid={`request-${req.id}`}
      className="w-full rounded-2xl border border-border bg-card p-4 text-left active:bg-accent">
      <div className="mb-1 flex items-start justify-between gap-2">
        <span className="min-w-0"><span className="font-mono text-sm text-primary">{req.request_number}</span>
          <span className="block break-words text-[15px] font-semibold text-foreground">{req.project_name || req.project_code}</span></span>
        <StatusPill req={req} />
      </div>
      <ul className="mb-2 text-sm text-muted-foreground">
        {lines.slice(0, 4).map((ln) => (
          <li key={ln.id} className="break-words">{ln.bulky ? "🪵 " : ""}{ln.material_name} · {fmtQty(ln.qty_requested)} {ln.unit}</li>
        ))}
        {lines.length > 4 && <li>{t("wp06.more_lines", { n: lines.length - 4 })}</li>}
      </ul>
      <p className="mb-1 text-xs text-muted-foreground">
        {showAuthor && req.requested_by_name ? `${req.requested_by_name} · ` : ""}{t("wp06.for_when", { when: whenLabel(req, t) })}
      </p>
      <OwnerAnswer req={req} />
      <Warnings req={req} />
      <StepBar req={req} />
    </button>
  );
}

export function StagePill({ line, meId }) {
  const { t } = useTranslation();
  if (!line.stage) return null;
  const mine = line.stage === "load" && meId && line.assigned_driver_id === meId;
  return <Pill tone={STAGE_TONE[line.stage] || "neutral"} testId={`stage-${line.id}`}>
    {mine ? t("wp06.stage.mine") : t(`wp06.stage.${line.stage}`, line.stage)}</Pill>;
}

/** One line in full: asked / loaded / accepted, the stage, what is still undecided. */
export function LineRow({ line, children }) {
  const { t } = useTranslation();
  const rest = openRest(line);
  const claims = openClaims(line);
  const facts = [
    line.qty_loaded != null && t("wp06.fact.loaded", { qty: fmtQty(line.qty_loaded), unit: line.unit }),
    Number(line.qty_fulfilled) > 0 && t("wp06.fact.accepted", { qty: fmtQty(line.qty_fulfilled), unit: line.unit }),
    Number(line.qty_dropped) > 0 && t("wp06.fact.dropped", { qty: fmtQty(line.qty_dropped), unit: line.unit }),
  ].filter(Boolean);
  return (
    <li className="border-t border-border py-3 first:border-t-0 first:pt-0" data-testid={`line-${line.id}`}>
      <div className="flex items-start gap-3"><LineName line={line} qty={line.qty_requested} /><StagePill line={line} /></div>
      {facts.length > 0 && <p className="mt-1 text-xs text-muted-foreground">{facts.join(" · ")}</p>}
      {rest && <p className="mt-1 text-xs text-amber-300" data-testid={`rest-${line.id}`}>
        {t("wp06.fact.rest", { qty: fmtQty(rest.qty), unit: line.unit, reason: rest.reason || "" })}</p>}
      {claims.map((c) => <p key={c.id} className="mt-1 text-xs text-red-300" data-testid={`claim-${c.id}`}>
        {t("wp06.fact.claim", { qty: fmtQty(c.qty), unit: line.unit })}</p>)}
      {children}
    </li>
  );
}

export function History({ state }) {
  const { t } = useTranslation();
  if (state.error && state.data == null) return <Notice tone="warn" testId="history-error">{t("wp06.history.error")}</Notice>;
  const rows = state.data || [];
  return (
    <Card testId="request-history">
      <h2 className="mb-2 text-sm font-semibold text-foreground">{t("wp06.history.title")}</h2>
      {rows.length === 0 ? <p className="text-sm text-muted-foreground">{state.loading ? "…" : t("wp06.history.empty")}</p> : (
        <ol className="space-y-2.5">
          {rows.map((h, i) => (
            <li key={h.event_id || i} className="flex gap-2.5 text-sm">
              <Check className="mt-0.5 h-4 w-4 shrink-0 text-primary" />
              <span className="min-w-0"><span className="block break-words text-foreground">{h.text || h.action}</span>
                <span className="text-xs text-muted-foreground">{formatDateTime(h.at)}</span></span>
            </li>
          ))}
        </ol>
      )}
    </Card>
  );
}
