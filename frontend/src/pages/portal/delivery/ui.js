// RC90 WP-06 — the building blocks of the phone screens (Р196(5): big icons, one or two words).
// Standalone on purpose: the WP-02 frame can wrap any of these screens without changes here.
import { useLocation, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ChevronLeft, Loader2, Minus, Plus, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { ROUTE_TEMPLATES } from "@/lib/analytics";
import { clampQty, fmtQty, r4, refusalText, stepFor } from "@/lib/portal/deliveries";

/** Is there a screen on this address in this build? (every new <Route> is in ROUTE_TEMPLATES) */
export const routeExists = (path) => ROUTE_TEMPLATES.includes(path);

/** One phone screen. The back bar (Р191) returns where the person came from when the link said
 * so ({ state: { from } }, the WP-02 rule), else to `back`, else to the portal home. */
export function PortalScreen({ title, back, home = false, onReload, loading, children, testId }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { state } = useLocation();
  const goBack = () => (state && state.from ? navigate(-1) : navigate(back || (routeExists("/portal") ? "/portal" : "/")));
  return (
    <div className="mx-auto w-full max-w-[560px] px-4 py-4 pb-8" data-testid={testId}>
      {!home && (
        <button type="button" onClick={goBack} data-testid="portal-back"
          className="mb-2 -ml-1 flex min-h-[44px] items-center gap-1 text-sm text-muted-foreground active:text-foreground">
          <ChevronLeft className="h-5 w-5" />{t("wp06.back")}
        </button>
      )}
      <div className="mb-4 flex items-center justify-between gap-3">
        <h1 className="text-xl font-bold text-foreground">{title}</h1>
        {onReload && (
          <button type="button" onClick={onReload} aria-label={t("wp06.refresh")} data-testid="portal-refresh"
            className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border border-border bg-card text-muted-foreground">
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin motion-reduce:animate-none" : ""}`} />
          </button>
        )}
      </div>
      {children}
    </div>
  );
}

/** Loading, a failed first load with "Опитай пак", or the children. */
export function LoadState({ state, children }) {
  const { t } = useTranslation();
  if (state.data != null) {
    return (
      <>
        {state.error && <Notice tone="warn" testId="stale-data">{t("wp06.stale")}</Notice>}
        {children}
      </>
    );
  }
  if (state.error) {
    return (
      <div className="space-y-3 rounded-2xl border border-border bg-card p-5 text-center" role="alert" data-testid="load-error">
        <p className="text-sm text-foreground">{refusalText(state.error, t)}</p>
        <Button variant="outline" className="h-11" onClick={state.reload}>{t("wp06.retry")}</Button>
      </div>
    );
  }
  return <div className="flex justify-center py-16" data-testid="loading"><Loader2 className="h-6 w-6 animate-spin text-muted-foreground" /></div>;
}

const TONES = {
  info: "border-border bg-card text-foreground",
  ok: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  warn: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  bad: "border-red-500/40 bg-red-500/10 text-red-300",
};
export function Notice({ tone = "info", children, testId, role }) {
  return (
    <div className={`mb-3 rounded-xl border px-3.5 py-3 text-sm ${TONES[tone]}`} data-testid={testId}
      role={role || (tone === "bad" ? "alert" : undefined)}>{children}</div>
  );
}

const PILLS = {
  neutral: "bg-muted text-muted-foreground",
  info: "bg-blue-500/20 text-blue-300",
  ok: "bg-emerald-500/20 text-emerald-300",
  warn: "bg-amber-500/20 text-amber-300",
  bad: "bg-red-500/20 text-red-300",
};
export function Pill({ tone = "neutral", children, testId }) {
  return <span className={`inline-flex shrink-0 items-center rounded-full px-2.5 py-1 text-xs font-medium ${PILLS[tone]}`} data-testid={testId}>{children}</span>;
}

export function Card({ children, className = "", testId }) {
  return <div className={`rounded-2xl border border-border bg-card p-4 ${className}`} data-testid={testId}>{children}</div>;
}

export function Empty({ icon: Icon, children, testId }) {
  return (
    <div className="flex flex-col items-center gap-3 py-14 text-center text-sm text-muted-foreground" data-testid={testId}>
      {Icon && <Icon className="h-9 w-9 opacity-40" />}<p>{children}</p>
    </div>
  );
}

/** A big card of the "Днес" screen (Р190). */
export function Tile({ icon: Icon, label, badge, tone = "neutral", onClick, wide, disabled, testId }) {
  return (
    <button type="button" onClick={onClick} disabled={disabled} data-testid={testId}
      className={`relative flex min-h-[104px] flex-col items-start justify-between rounded-2xl border border-border bg-card p-4 text-left transition-colors active:bg-accent disabled:opacity-60 ${wide ? "col-span-2 min-h-[72px] flex-row items-center justify-center gap-3" : ""}`}>
      <Icon className="h-7 w-7 text-primary" />
      <span className="text-base font-semibold leading-tight text-foreground">{label}</span>
      {badge != null && badge !== "" && <span className={wide ? "" : "absolute right-3 top-3"}><Pill tone={tone}>{badge}</Pill></span>}
    </button>
  );
}

/** The large action at the bottom of a card or a sheet. */
export function BigButton({ busy, icon: Icon, children, className = "", tone = "primary", ...rest }) {
  const look = tone === "primary" ? "" : "border border-border bg-card text-foreground hover:bg-accent";
  return (
    <Button {...rest} disabled={rest.disabled || busy} className={`h-14 w-full gap-2 whitespace-normal rounded-2xl text-base font-semibold ${look} ${className}`}>
      {busy ? <Loader2 className="h-5 w-5 animate-spin" /> : Icon && <Icon className="h-5 w-5 shrink-0" />}{children}
    </Button>
  );
}

export function BottomSheet({ open, onClose, title, children, testId }) {
  return (
    <Sheet open={open} onOpenChange={(o) => { if (!o) onClose(); }}>
      <SheetContent side="bottom" aria-describedby={undefined} data-testid={testId}
        className="max-h-[92vh] overflow-y-auto rounded-t-2xl p-5 pb-8">
        <div className="mx-auto max-w-[560px]">
          <SheetTitle className="mb-4 pr-8 text-lg">{title}</SheetTitle>
          {children}
        </div>
      </SheetContent>
    </Sheet>
  );
}

/** Quantity without a keyboard (Р187): slider, −/+, and the quick values 0 / half / all. */
export function QtyPicker({ label, value, max, unit, onChange, min = 0, testId = "qty" }) {
  const { t } = useTranslation();
  const step = stepFor(max);
  const set = (v) => onChange(clampQty(v, max, min));
  const half = step === 1 ? Math.floor(max / 2) : r4(Math.round(max * 5) / 10);
  const quick = [...new Set([min, half, r4(max)])].filter((v) => v >= min);
  return (
    <div className="rounded-xl border border-border p-3" data-testid={testId}>
      <div className="mb-1 flex items-baseline justify-between gap-3">
        <span className="text-sm text-muted-foreground">{label}</span>
        <span className="text-xl font-bold text-foreground" data-testid={`${testId}-value`}>{fmtQty(value)}
          <span className="text-sm font-normal text-muted-foreground"> / {fmtQty(max)} {unit}</span></span>
      </div>
      <div className="flex items-center gap-3">
        <button type="button" className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl border border-border bg-card" aria-label={t("wp06.less")}
          onClick={() => set(r4(value - step))} data-testid={`${testId}-minus`}><Minus className="h-5 w-5" /></button>
        <input type="range" min={min} max={max} step={step} value={value} aria-label={label} data-testid={`${testId}-slider`}
          onChange={(ev) => set(Number(ev.target.value))} className="h-12 w-full min-w-0 cursor-pointer accent-amber-500" />
        <button type="button" className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl border border-border bg-card" aria-label={t("wp06.more")}
          onClick={() => set(r4(value + step))} data-testid={`${testId}-plus`}><Plus className="h-5 w-5" /></button>
      </div>
      <div className="mt-2 flex gap-2">
        {quick.map((v) => (
          <button key={v} type="button" onClick={() => set(v)} data-testid={`${testId}-quick-${v}`}
            className={`h-10 flex-1 rounded-lg border text-sm ${value === v ? "border-primary bg-primary/10 text-primary" : "border-border text-muted-foreground"}`}>
            {v === r4(max) ? t("wp06.all") : fmtQty(v)}
          </button>
        ))}
      </div>
    </div>
  );
}

/** One line "name … qty unit". */
export function LineName({ line, qty }) {
  return (
    <span className="min-w-0 flex-1">
      <span className="block break-words text-[15px] font-medium text-foreground">{line.bulky ? "🪵 " : ""}{line.material_name}</span>
      <span className="text-sm text-muted-foreground">{fmtQty(qty)} {line.unit}</span>
    </span>
  );
}
