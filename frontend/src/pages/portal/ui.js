// RC90 WP-02 — the big, few-words building blocks of the portal (Р196(5): big icons, 1–2 words).
import { AlertTriangle, ArrowDownLeft, Camera, Check, Clock, Loader2, Minus, Plus, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { useBackCloses } from "@/lib/portal/navigation";
import { filedByOther, fmtHours, lineStatus, MAX_LINE_HOURS, STEP, stepHours } from "@/lib/portal/rules";
import { refusalText } from "@/lib/portal/api";

export const FIELD = "h-12 w-full rounded-xl border border-input bg-background px-3 text-base text-foreground focus:outline-none focus:ring-2 focus:ring-ring";

export function Tile({ icon: Icon, label, badge, tone, wide, onClick, testId }) {
  const primary = tone === "primary";
  return (
    <button type="button" onClick={onClick} data-testid={testId}
      className={`relative flex min-h-[104px] flex-col items-center justify-center gap-2 rounded-2xl border p-4 text-center font-semibold transition-transform active:scale-[0.98] focus:outline-none focus-visible:ring-2 focus-visible:ring-ring ${wide ? "col-span-2" : ""} ${primary ? "border-primary bg-primary text-primary-foreground" : "border-border bg-card text-foreground"}`}>
      <Icon className={primary ? "h-9 w-9" : "h-7 w-7 text-primary"} aria-hidden />
      <span className={primary ? "text-lg" : "text-sm"}>{label}</span>
      {badge ? <span className="absolute right-3 top-3 min-w-[26px] rounded-full bg-amber-500 px-1.5 py-0.5 text-xs font-bold text-black" data-testid={`${testId}-badge`}>{badge}</span> : null}
    </button>
  );
}

export function BigButton({ busy, icon: Icon, tone = "primary", className = "", children, ...rest }) {
  const tones = {
    primary: "bg-primary text-primary-foreground",
    outline: "border border-border bg-card text-foreground",
    danger: "border border-red-500/50 bg-red-500/10 text-red-500",
    ok: "bg-emerald-600 text-white",
  };
  return (
    <button type="button" {...rest} disabled={busy || rest.disabled}
      className={`flex min-h-[52px] w-full items-center justify-center gap-2 rounded-2xl px-4 text-base font-semibold transition-transform active:scale-[0.98] disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-ring ${tones[tone]} ${className}`}>
      {busy ? <Loader2 className="h-5 w-5 animate-spin" aria-hidden /> : Icon ? <Icon className="h-5 w-5" aria-hidden /> : null}
      {children}
    </button>
  );
}

const NOTICE = {
  info: "border-border bg-card text-foreground",
  ok: "border-emerald-500/40 bg-emerald-500/10 text-foreground",
  warn: "border-amber-500/40 bg-amber-500/10 text-foreground",
  error: "border-red-500/40 bg-red-500/10 text-foreground",
};
export function Notice({ tone = "info", children, testId }) {
  return (
    <div className={`mb-3 rounded-xl border px-3.5 py-3 text-sm ${NOTICE[tone]}`} data-testid={testId}
      role={tone === "error" ? "alert" : "status"}>{children}</div>
  );
}

const PILL = {
  submitted: ["bg-amber-500/15 text-amber-600 dark:text-amber-400", Clock],
  approved: ["bg-emerald-500/15 text-emerald-600 dark:text-emerald-400", Check],
  rejected: ["bg-red-500/15 text-red-600 dark:text-red-400", ArrowDownLeft],
  late: ["bg-orange-500/15 text-orange-600 dark:text-orange-400", AlertTriangle],
  draft: ["bg-muted text-muted-foreground", Clock],
};
export function StatusPill({ status }) {
  const { t } = useTranslation();
  const [cls, Icon] = PILL[status] || PILL.draft;
  return (
    <span className={`inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-1 text-xs font-medium ${cls}`} data-testid={`status-${status}`}>
      <Icon className="h-3 w-3" aria-hidden />{t(`wp02.status.${status}`)}
    </span>
  );
}
export function Over8Pill() {
  const { t } = useTranslation();
  return <span className="inline-flex shrink-0 items-center rounded-full bg-orange-500/15 px-2.5 py-1 text-xs font-bold text-orange-600 dark:text-orange-400" data-testid="over8-pill">{t("wp02.over8.badge")}</span>;
}

export function NoPhotoPill() {
  const { t } = useTranslation();
  return <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-amber-500/15 px-2.5 py-1 text-xs font-medium text-amber-600 dark:text-amber-400" data-testid="no-photo-pill"><Camera className="h-3 w-3" aria-hidden />{t("wp02.risky.badge")}</span>;
}

/** Р203: work on a paused object — with the reason, or marked for a check (an offline record). */
export function PausedPill({ line }) {
  const { t } = useTranslation();
  const none = !!line.pause_reason_missing;
  return (
    <span className={`inline-flex items-center rounded-full px-2.5 py-1 text-xs font-medium ${none ? "bg-red-500/15 text-red-600 dark:text-red-400" : "bg-amber-500/15 text-amber-600 dark:text-amber-400"}`} data-testid="paused-pill">
      {none ? t("wp02.paused.noReason") : [t("wp02.paused.badge"), line.pause_reason].filter(Boolean).join(": ")}
    </span>
  );
}

/** One sent line: object, activity, hours, status and — when somebody else filed it — the stamp (Р183). */
export function ReportLine({ line, children, showPerson }) {
  const { t } = useTranslation();
  const by = filedByOther(line);
  return (
    <div className="rounded-2xl border border-border bg-card p-3.5" data-testid={`line-${line.id}`}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          {showPerson && <p className="truncate text-sm font-semibold text-foreground">{line.worker_name}</p>}
          <p className="truncate text-sm font-semibold text-foreground">{line.site_name || line.project_name || "—"}</p>
          <p className="text-sm text-muted-foreground">{line.smr_type}</p>
        </div>
        <span className="shrink-0 text-lg font-bold text-foreground">{t("wp02.h", { n: fmtHours(line.hours) })}</span>
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <StatusPill status={lineStatus(line)} />
        {line.over_8_confirmed && <Over8Pill />}
        {line.photo_missing && <NoPhotoPill />}
        {line.project_paused && <PausedPill line={line} />}
        {by && <span className="text-xs text-muted-foreground" data-testid="filed-stamp">{t(by.technician ? "wp02.stamp.technician" : "wp02.stamp.other", { name: by.name })}</span>}
      </div>
      {line.notes ? <p className="mt-2 text-xs text-muted-foreground">{line.notes}</p> : null}
      {children}
    </div>
  );
}

/** − 3,5 ч ＋ (steps of half an hour, no keyboard). */
export function HoursStepper({ value, onChange, max = MAX_LINE_HOURS, label, testId = "hours" }) {
  const { t } = useTranslation();
  const btn = "flex h-12 w-12 shrink-0 items-center justify-center rounded-xl border border-border bg-background text-foreground active:bg-muted disabled:opacity-40";
  return (
    <div className="flex items-center gap-2" role="group" aria-label={label || t("wp02.hours")}>
      <button type="button" className={btn} disabled={!(value > 0)} aria-label={t("wp02.less")}
        onClick={() => onChange(stepHours(value, -STEP, max))} data-testid={`${testId}-minus`}><Minus className="h-5 w-5" /></button>
      <span className="min-w-[64px] text-center text-lg font-bold text-foreground" aria-live="polite" data-testid={`${testId}-value`}>{t("wp02.h", { n: fmtHours(value) })}</span>
      <button type="button" className={btn} disabled={value >= max} aria-label={t("wp02.more")}
        onClick={() => onChange(stepHours(value, STEP, max))} data-testid={`${testId}-plus`}><Plus className="h-5 w-5" /></button>
    </div>
  );
}

/** Bottom sheet; the phone's back closes it first (Р191). */
export function BottomSheet({ open, onClose, title, children, testId }) {
  useBackCloses(open, onClose);
  return (
    <Sheet open={open} onOpenChange={(v) => { if (!v) onClose(); }}>
      <SheetContent side="bottom" aria-describedby={undefined} data-testid={testId}
        className="mx-auto max-h-[88vh] max-w-[560px] overflow-y-auto rounded-t-3xl p-5 pb-8">
        <SheetTitle className="mb-4 pr-8 text-left text-lg font-bold">{title}</SheetTitle>
        {children}
      </SheetContent>
    </Sheet>
  );
}

/** A whole-screen step over the page (object choice, Р199); back = one step back. */
export function FullStep({ open, onClose, title, footer, children, testId }) {
  const { t } = useTranslation();
  useBackCloses(open, onClose);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex flex-col bg-background" role="dialog" aria-modal="true" aria-label={title} data-testid={testId}>
      <div className="flex items-center gap-2 border-b border-border px-4 py-3">
        <button type="button" onClick={onClose} aria-label={t("wp02.close")} data-testid={`${testId}-close`}
          className="flex h-11 w-11 items-center justify-center rounded-xl active:bg-muted"><X className="h-5 w-5" /></button>
        <h2 className="text-lg font-bold text-foreground">{title}</h2>
      </div>
      <div className="mx-auto w-full max-w-[560px] flex-1 overflow-y-auto px-4 py-4">{children}</div>
      {footer && <div className="mx-auto w-full max-w-[560px] border-t border-border px-4 py-3">{footer}</div>}
    </div>
  );
}

export function LoadState({ state, children }) {
  const { t } = useTranslation();
  if (state.data != null) return children;
  if (state.error) {
    return (
      <div className="space-y-3 rounded-2xl border border-border bg-card p-5 text-center" role="alert" data-testid="load-error">
        <p className="text-sm text-foreground">{refusalText(state.error, t)}</p>
        <BigButton tone="outline" onClick={state.reload}>{t("wp02.retry")}</BigButton>
      </div>
    );
  }
  return <div className="flex justify-center py-16" data-testid="loading"><Loader2 className="h-6 w-6 animate-spin text-muted-foreground" aria-label={t("wp02.loading")} /></div>;
}

export function Empty({ children, testId }) {
  return <p className="rounded-2xl border border-dashed border-border px-4 py-10 text-center text-sm text-muted-foreground" data-testid={testId}>{children}</p>;
}

/** „над 8 ч“ — the person confirms, the report still goes to review (Р182 / Р183). */
export function Over8Sheet({ open, people, onConfirm, onClose, busy }) {
  const { t } = useTranslation();
  return (
    <BottomSheet open={open} onClose={onClose} title={t("wp02.over8.title")} testId="over8-sheet">
      <ul className="mb-3 space-y-1.5">
        {(people || []).map((p) => (
          <li key={p.worker_id || p.name} className="flex justify-between gap-3 text-base">
            <span>{p.name}</span><b>{t("wp02.h", { n: fmtHours(p.total) })}</b>
          </li>
        ))}
      </ul>
      <p className="mb-4 text-sm text-muted-foreground">{t("wp02.over8.text")}</p>
      <div className="grid gap-2">
        <BigButton onClick={onConfirm} busy={busy} data-testid="over8-confirm">{t("wp02.over8.confirm")}</BigButton>
        <BigButton tone="outline" onClick={onClose} disabled={busy}>{t("wp02.over8.fix")}</BigButton>
      </div>
    </BottomSheet>
  );
}

/** A short reason (returning a report, a late report): at least 3 letters. */
export function ReasonSheet({ open, title, label, action, tone = "primary", value, onChange, onConfirm, onClose, busy }) {
  return (
    <BottomSheet open={open} onClose={onClose} title={title} testId="reason-sheet">
      <label className="mb-1.5 block text-sm font-medium" htmlFor="portal-reason">{label}</label>
      <textarea id="portal-reason" rows={3} className={`${FIELD} mb-4 h-auto py-2.5`} value={value}
        onChange={(e) => onChange(e.target.value)} data-testid="reason-input" />
      <BigButton tone={tone} onClick={onConfirm} busy={busy} disabled={String(value || "").trim().length < 3} data-testid="reason-confirm">{action}</BigButton>
    </BottomSheet>
  );
}
