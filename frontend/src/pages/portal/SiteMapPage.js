/**
 * RC90 WP-02 — „Карта на обекта“ (Р184): address, how to get in, coordinates and
 * 📍 „Навигация“; the owner / contact with „Обади се“ for the technician and the manager. The
 * server leaves the contact out for the worker and the driver (contact_hidden), so there is
 * nothing to hide here. Photos go through WP-10's shared upload component (BOT6-07).
 */
import { useParams } from "react-router-dom";
import { AlertTriangle, ClipboardPen, HardHat, KeyRound, MapPin, Navigation, Phone, User } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/contexts/AuthContext";
import { ProjectGallery } from "@/components/media";
import { siteCard, sitePeople } from "@/lib/portal/api";
import { usePortalNav } from "@/lib/portal/navigation";
import { PORTAL, quickLink, REPORT_ROLES, TEAM_REPORT_ROLES } from "@/lib/portal/registry";
import { fmtHours, personName } from "@/lib/portal/rules";
import { useLoad } from "@/lib/portal/useLoad";
import PortalLayout from "./PortalLayout";
import { LoadState, Tile } from "./ui";

export function coordsText(location) {
  if (location?.lat == null || location?.lng == null) return null;
  const lat = Number(location.lat);
  const lng = Number(location.lng);
  return Number.isFinite(lat) && Number.isFinite(lng) ? `${lat.toFixed(5)}, ${lng.toFixed(5)}` : null;
}

export default function SiteMapPage() {
  const { t } = useTranslation();
  const { projectId } = useParams();
  const { user } = useAuth();
  const { go } = usePortalNav();
  const team = TEAM_REPORT_ROLES.includes(user?.role);
  const state = useLoad(async () => {
    const [card, people] = await Promise.all([siteCard(projectId), team ? sitePeople(projectId).catch(() => null) : null]);
    return { card, people };
  }, [projectId, team]);
  const card = state.data?.card;
  const coords = coordsText(card?.location);
  const here = (state.data?.people || []).filter((p) => p.hours_on_project > 0);
  const query = `?project_id=${encodeURIComponent(projectId)}`;
  return (
    <PortalLayout title={card?.name || t("wp02.screen.project")} onReload={state.reload} loading={state.loading} testId="portal-project">
      <LoadState state={state}>
        {card && (
          <div className="space-y-4">
            <section className="space-y-3 rounded-2xl border border-border bg-card p-4" data-testid="site-card">
              <p className="flex items-start gap-2 text-base text-foreground" data-testid="site-address">
                <MapPin className="mt-0.5 h-5 w-5 shrink-0 text-primary" aria-hidden />{card.address_text || t("wp02.site.noAddress")}
              </p>
              {card.access_notes && (
                <p className="flex items-start gap-2 text-sm text-foreground" data-testid="site-access">
                  <KeyRound className="mt-0.5 h-5 w-5 shrink-0 text-amber-500" aria-hidden />{card.access_notes}
                </p>
              )}
              {coords && <p className="pl-7 text-xs text-muted-foreground" data-testid="site-coords">{coords}</p>}
              {card.navigation_url && (
                <a href={card.navigation_url} target="_blank" rel="noopener noreferrer" data-testid="site-navigate"
                  className="flex min-h-[52px] items-center justify-center gap-2 rounded-2xl bg-primary px-4 text-base font-semibold text-primary-foreground active:scale-[0.98]">
                  <Navigation className="h-5 w-5" aria-hidden />{t("wp02.site.navigate")}
                </a>
              )}
              {!card.contact_hidden && card.contact && (
                <div className="flex items-center justify-between gap-3 border-t border-border pt-3" data-testid="site-contact">
                  <span className="flex min-w-0 items-center gap-2 text-sm text-foreground">
                    <User className="h-5 w-5 shrink-0 text-muted-foreground" aria-hidden />
                    <span className="min-w-0">
                      <span className="block truncate font-semibold">{card.contact.name}</span>
                      <span className="text-xs text-muted-foreground">{t(card.contact.source === "owner" ? "wp02.site.owner" : "wp02.site.contact")}{card.contact.phone ? ` · ${card.contact.phone}` : ""}</span>
                    </span>
                  </span>
                  {card.contact.tel_url && (
                    <a href={card.contact.tel_url} data-testid="site-call"
                      className="flex min-h-[44px] shrink-0 items-center gap-2 rounded-xl border border-border px-4 text-sm font-semibold text-foreground active:bg-muted">
                      <Phone className="h-4 w-4" aria-hidden />{t("wp02.site.call")}
                    </a>
                  )}
                </div>
              )}
            </section>
            <div className="grid grid-cols-2 gap-3">
              {REPORT_ROLES.includes(user?.role) && <Tile icon={ClipboardPen} label={t("wp02.tile.report")} testId="site-report" onClick={() => go(`${PORTAL.report}${query}`)} />}
              {team && <Tile icon={HardHat} label={t("wp02.tile.team")} testId="site-team" onClick={() => go(`${PORTAL.team}${query}`)} />}
              {REPORT_ROLES.includes(user?.role) && <Tile icon={AlertTriangle} label={t("wp16.tile")} testId="site-problem" onClick={() => go(quickLink("problem", projectId))} />}
            </div>
            {team && state.data.people && (
              <section className="rounded-2xl border border-border bg-card p-4" data-testid="site-people">
                <h2 className="mb-2 text-sm font-semibold text-muted-foreground">{t("wp02.site.today", { n: here.length })}</h2>
                {here.length ? here.map((p) => (
                  <p key={p.employee_id} className="flex justify-between gap-3 py-1 text-sm text-foreground"><span className="truncate">{personName(p)}</span><b>{t("wp02.h", { n: fmtHours(p.hours_on_project) })}</b></p>
                )) : <p className="text-sm text-muted-foreground">{t("wp02.site.nobody")}</p>}
              </section>
            )}
            <section data-testid="site-photos"><ProjectGallery projectId={projectId} role={user?.role} userId={user?.id} /></section>
          </div>
        )}
      </LoadState>
    </PortalLayout>
  );
}
