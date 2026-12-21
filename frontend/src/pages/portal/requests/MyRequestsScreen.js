// RC90 WP-06 — "Моите заявки" (mockup §1.6): "＋ Нова заявка", active and finished requests, and
// the owner's answer on every card (Р181, Р186).
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ClipboardList, Plus } from "lucide-react";
import { useAuth } from "@/contexts/AuthContext";
import { canCreateRequest, isActiveRequest, requestsApi } from "@/lib/portal/deliveries";
import { BigButton, Empty, LoadState, PortalScreen } from "../delivery/ui";
import { useLoad } from "../delivery/hooks";
import { RequestCard } from "./parts";

export default function MyRequestsScreen({ back }) {
  const { t } = useTranslation();
  const { user } = useAuth();
  const navigate = useNavigate();
  const state = useLoad(() => requestsApi.mine(), []);
  const rows = state.data || [];
  const active = rows.filter(isActiveRequest);
  const finished = rows.filter((r) => !isActiveRequest(r));
  const open = (r) => navigate(`/portal/requests/${r.id}`);
  return (
    <PortalScreen title={t("wp06.my.title")} back={back} onReload={state.reload} loading={state.loading} testId="my-requests">
      {canCreateRequest(user?.role) && (
        <BigButton icon={Plus} className="mb-5" onClick={() => navigate("/portal/requests/new")} data-testid="new-request">{t("wp06.my.new")}</BigButton>
      )}
      <LoadState state={state}>
        {rows.length === 0 && <Empty icon={ClipboardList} testId="no-requests">{t("wp06.my.empty")}</Empty>}
        {active.length > 0 && (
          <section className="mb-6" data-testid="requests-active">
            <h2 className="mb-2 text-sm font-semibold text-muted-foreground">{t("wp06.my.active", { n: active.length })}</h2>
            <div className="space-y-3">{active.map((r) => <RequestCard key={r.id} req={r} onOpen={open} />)}</div>
          </section>
        )}
        {finished.length > 0 && (
          <section data-testid="requests-finished">
            <h2 className="mb-2 text-sm font-semibold text-muted-foreground">{t("wp06.my.finished", { n: finished.length })}</h2>
            <div className="space-y-3">{finished.map((r) => <RequestCard key={r.id} req={r} onOpen={open} />)}</div>
          </section>
        )}
      </LoadState>
    </PortalScreen>
  );
}
