/** RC90 WP-02 — „Проекти“: my objects as big tiles, tap = the object's card (Р199, Р184). */
import { useTranslation } from "react-i18next";
import { mySites } from "@/lib/portal/api";
import { usePortalNav } from "@/lib/portal/navigation";
import { SLOT } from "@/lib/portal/offlineData";
import { PORTAL } from "@/lib/portal/registry";
import { useLoad } from "@/lib/portal/useLoad";
import KeptData from "./KeptData";
import PortalLayout from "./PortalLayout";
import { SiteTiles } from "./pickers";
import { LoadState } from "./ui";

export default function SelectSitePage() {
  const { t } = useTranslation();
  const { go } = usePortalNav();
  const state = useLoad(() => mySites(), []);
  return (
    <PortalLayout title={t("wp02.screen.projects")} onReload={state.reload} loading={state.loading} testId="portal-projects">
      <KeptData slots={[SLOT.sites]} onBack={state.reload} />
      <LoadState state={state}>
        <SiteTiles sites={state.data || []} onTap={(s) => go(PORTAL.project(s.project_id))} />
      </LoadState>
    </PortalLayout>
  );
}
