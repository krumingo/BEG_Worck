/**
 * RC90 WP-02 — the answer of /portal/* for an address whose package is not merged yet
 * (lowest rank in the router: the package's own <Route> wins as soon as it exists). It says
 * plainly that the screen is missing instead of a blank page or a silent jump.
 */
import { Construction } from "lucide-react";
import { useTranslation } from "react-i18next";
import PortalLayout from "./PortalLayout";

export default function NotReadyPage() {
  const { t } = useTranslation();
  return (
    <PortalLayout title={t("wp02.notReady.title")} testId="portal-not-ready">
      <div className="flex flex-col items-center gap-3 rounded-2xl border border-dashed border-border px-4 py-12 text-center">
        <Construction className="h-10 w-10 text-amber-500" aria-hidden />
        <p className="text-sm text-muted-foreground">{t("wp02.notReady.text")}</p>
      </div>
    </PortalLayout>
  );
}
