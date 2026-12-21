// RC90 WP-08 — small pieces of the receipts screens: big targets, one or two words (Р196(5)).
import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { ChevronLeft, Loader2 } from "lucide-react";
import { formatCurrency } from "@/lib/i18nUtils";

export const cash = (v, currency = "EUR") => (v == null ? "—" : formatCurrency(v, currency || "EUR"));

/** Texts of this package: t("snap") → wp08.snap (frontend/src/i18n/parts/wp-08.*.json). */
export function useText() {
  const { t } = useTranslation();
  return (key, vars) => t(`wp08.${key}`, vars);
}

/** A full-screen step with „‹ Назад“ (Р191, Р199); Escape = back. */
export function FullSheet({ title, onBack, children, footer, testId }) {
  const t = useText();
  useEffect(() => {
    const esc = (e) => { if (e.key === "Escape") onBack(); };
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [onBack]);
  return (
    <div className="fixed inset-0 z-50 !m-0 flex flex-col bg-background" role="dialog" aria-modal="true" aria-label={title} data-testid={testId}>
      <button type="button" onClick={onBack} className="flex h-12 items-center gap-1 border-b border-border px-3 text-sm" data-testid={`${testId}-back`}>
        <ChevronLeft className="h-5 w-5" /> {t("back")}
      </button>
      <div className="mx-auto w-full max-w-lg flex-1 space-y-4 overflow-y-auto p-4">
        {title && <h2 className="text-lg font-bold">{title}</h2>}
        {children}
      </div>
      {footer && <div className="mx-auto w-full max-w-lg border-t border-border p-3">{footer}</div>}
    </div>
  );
}

export function Tile({ active, icon, label, sub, onClick, testId, disabled, className = "" }) {
  return (
    <button type="button" onClick={onClick} disabled={disabled} aria-pressed={!!active} data-testid={testId}
      className={`flex min-h-[64px] flex-col items-center justify-center gap-0.5 rounded-2xl border p-2 text-center text-sm disabled:opacity-40 ${
        active ? "border-primary bg-primary/15 font-semibold" : "border-border bg-card"} ${className}`}>
      {icon && <span className="text-2xl leading-none" aria-hidden="true">{icon}</span>}
      <span className="break-words">{label}</span>
      {sub && <span className="text-xs text-muted-foreground">{sub}</span>}
    </button>
  );
}

export function BigButton({ children, busy, variant = "primary", className = "", ...props }) {
  const look = { primary: "bg-primary text-primary-foreground", outline: "border border-border bg-card",
    danger: "border border-destructive/50 text-destructive" }[variant];
  return (
    <button type="button" {...props} disabled={props.disabled || busy}
      className={`flex min-h-[56px] w-full items-center justify-center gap-2 rounded-2xl px-4 text-base font-semibold disabled:opacity-40 ${look} ${className}`}>
      {busy && <Loader2 className="h-5 w-5 animate-spin" />}{children}
    </button>
  );
}

export function Loading() {
  return <div className="flex justify-center py-12"><Loader2 className="h-6 w-6 animate-spin" aria-label="…" /></div>;
}

const TONE = { draft: "bg-muted text-muted-foreground", submitted: "bg-amber-500/15 text-amber-600",
  returned: "bg-red-500/15 text-red-500", approved: "bg-emerald-500/15 text-emerald-600", rejected: "bg-muted text-muted-foreground" };
export function StatusPill({ status }) {
  const t = useText();
  return <span className={`whitespace-nowrap rounded-full px-2 py-0.5 text-xs ${TONE[status] || TONE.draft}`} data-testid={`status-${status}`}>{t(`status.${status}`)}</span>;
}

export const KIND_ICON = { goods: "📦", fuel: "⛽", vehicle: "🚐" };
export const PAY_ICON = { accountable: "💵", own: "👛", card: "💳", bank: "🏦" };
export const FIELD = "h-12 w-full rounded-xl border border-input bg-background px-3 text-base";
