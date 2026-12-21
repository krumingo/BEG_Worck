/**
 * RC90 WP-02 — the frame of every portal screen (FLOW-037, Р191): the back bar, the title and
 * one narrow column for the phone. The shell around it (header, bottom tabs, profile) is
 * DashboardLayout; the bottom tabs per role are in lib/roleTabs.js, the tiles in
 * lib/portal/registry.js (blocks for WP-06, WP-08, WP-16).
 */
import { ChevronLeft, RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/contexts/AuthContext";
import { usePortalNav } from "@/lib/portal/navigation";
import { portalKind } from "@/lib/portal/registry";
import { Notice } from "./ui";

export default function PortalLayout({ title, home = false, roles, onReload, loading, children, testId }) {
  const { t } = useTranslation();
  const { user } = useAuth();
  const { back, backKey } = usePortalNav();
  // the manager's home is „Табло“, everybody else's „Днес“
  const backTo = backKey === "wp02.screen.home" && portalKind(user?.role) === "manager" ? "wp02.screen.board" : backKey;
  const allowed = !roles || roles.includes(user?.role);
  return (
    <div className="mx-auto w-full max-w-[560px] px-4 pb-8 pt-3" data-testid={testId}>
      {!home && (
        <button type="button" onClick={back} data-testid="portal-back"
          className="-ml-2 mb-1 flex min-h-[44px] items-center gap-1 rounded-lg px-2 text-sm font-medium text-muted-foreground active:bg-muted">
          <ChevronLeft className="h-5 w-5" aria-hidden />{t("wp02.back", { screen: t(backTo) })}
        </button>
      )}
      <div className="mb-4 flex items-center justify-between gap-3">
        <h1 className="text-2xl font-bold tracking-tight text-foreground">{title}</h1>
        {onReload && allowed && (
          <button type="button" onClick={onReload} aria-label={t("wp02.refresh")} data-testid="portal-refresh"
            className="flex h-11 w-11 items-center justify-center rounded-xl border border-border text-muted-foreground active:bg-muted">
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} aria-hidden />
          </button>
        )}
      </div>
      {allowed ? children : <Notice tone="warn" testId="portal-forbidden">{t("wp02.err.forbidden")}</Notice>}
    </div>
  );
}
