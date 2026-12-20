import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { MapPin, Phone, KeyRound, User } from "lucide-react";
import API from "@/lib/api";
import { Button } from "@/components/ui/button";

/**
 * RC90 WP-12 (Р184, FLOW-001): the project on the field — address, how to get in,
 * „📍 Навигация“ (coordinates first, else the address) and the site contact with
 * „Обади се“. The server decides who sees the name and phone (GET /projects/{id}/site-card):
 * the worker gets ``contact_hidden`` and never the data.
 */
export function SiteCardView({ card, t }) {
  if (!card) return null;
  const contact = card.contact;
  return (
    <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4 space-y-3" data-testid="project-site-card">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-2">
          <MapPin className="w-4 h-4 text-blue-400" />
          <span className="text-sm font-semibold text-white">{t("wp12.site.title")}</span>
        </div>
        {card.navigation_url && (
          <Button asChild size="sm" className="bg-blue-600 hover:bg-blue-700 text-white text-xs" data-testid="site-navigate">
            <a href={card.navigation_url} target="_blank" rel="noopener noreferrer">{t("wp12.site.navigate")}</a>
          </Button>
        )}
      </div>
      <div className="text-sm text-gray-200" data-testid="site-address">
        {card.address_text || <span className="text-gray-500">{t("wp12.site.noAddress")}</span>}
      </div>
      {card.access_notes && (
        <div className="flex items-start gap-2 text-xs text-gray-300" data-testid="site-access">
          <KeyRound className="w-3.5 h-3.5 mt-0.5 text-amber-400 flex-shrink-0" />
          <span><span className="text-gray-500">{t("wp12.site.access")}: </span>{card.access_notes}</span>
        </div>
      )}
      {card.contact_hidden ? (
        <p className="text-xs text-gray-500" data-testid="site-contact-hidden">{t("wp12.site.contactHidden")}</p>
      ) : contact ? (
        <div className="flex items-center justify-between gap-2 flex-wrap" data-testid="site-contact">
          <div className="flex items-center gap-2 text-sm text-gray-200">
            <User className="w-3.5 h-3.5 text-emerald-400" />
            <span className="text-gray-500 text-xs">
              {contact.source === "owner" ? t("wp12.site.ownerContact") : t("wp12.site.contact")}:
            </span>
            <span>{contact.name}</span>
            {contact.phone && <span className="text-gray-400">{contact.phone}</span>}
          </div>
          {contact.tel_url && (
            <Button asChild size="sm" variant="outline" className="text-xs" data-testid="site-call">
              <a href={contact.tel_url}><Phone className="w-3.5 h-3.5 mr-1" />{t("wp12.site.call")}</a>
            </Button>
          )}
        </div>
      ) : null}
    </div>
  );
}

export default function ProjectSiteCard({ projectId, refreshKey }) {
  const { t } = useTranslation();
  const [card, setCard] = useState(null);
  useEffect(() => {
    let alive = true;
    if (!projectId) return undefined;
    API.get(`/projects/${projectId}/site-card`)
      .then((r) => { if (alive) setCard(r.data); })
      .catch(() => { if (alive) setCard(null); });
    return () => { alive = false; };
  }, [projectId, refreshKey]);
  return <SiteCardView card={card} t={t} />;
}
