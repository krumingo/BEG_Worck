// RC90 WP-06 — one request on the phone: the owner's answer, every line and the history (Р186).
// Read only: the decisions are on the office "Заявки" screen, the taking on "Свободни".
import { useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Truck } from "lucide-react";
import { useAuth } from "@/contexts/AuthContext";
import { bucketOf, canAcceptRole, deliveryLink, knownProjects, projectLabel, requestsApi } from "@/lib/portal/deliveries";
import { BigButton, Card, LoadState, PortalScreen } from "../delivery/ui";
import { useLoad } from "../delivery/hooks";
import RequestPhotos from "./RequestPhotos";
import { History, LineRow, OwnerAnswer, StatusPill, StepBar, Warnings, whenLabel } from "./parts";

const homeOf = (role) => (role === "Driver" ? "/portal/driver/pool" : "/portal/requests");

export default function RequestScreen() {
  const { t } = useTranslation();
  const { requestId } = useParams();
  const { user } = useAuth();
  const navigate = useNavigate();
  const state = useLoad(async () => {
    // GET /{id} has no object name; the list of my requests has it, the phone may remember it.
    const [req, rows] = await Promise.all([requestsApi.one(requestId), requestsApi.list().catch(() => [])]);
    const row = rows.find((r) => r.id === requestId);
    return { ...req, project_name: req.project_name || (row || {}).project_name || "" };
  }, [requestId]);
  const history = useLoad(() => requestsApi.history(requestId), [requestId]);
  const req = state.data;
  const arrived = ((req && req.lines) || []).some((ln) => ln.stage === "arrived");
  return (
    <PortalScreen title={(req && req.request_number) || t("wp06.request")} back={homeOf(user?.role)} testId="request-screen"
      onReload={() => { state.reload(); history.reload(); }} loading={state.loading}>
      <LoadState state={state}>
        {req && (
          <div className="space-y-4">
            <Card testId="request-head">
              <div className="mb-1 flex items-start justify-between gap-2">
                <span className="min-w-0 break-words text-base font-semibold text-foreground">{projectLabel(req.project_id, knownProjects(), t, req)}</span>
                <StatusPill req={req} />
              </div>
              <p className="mb-2 text-xs text-muted-foreground">{req.requested_by_name ? `${req.requested_by_name} · ` : ""}{t("wp06.for_when", { when: whenLabel(req, t) })}</p>
              <OwnerAnswer req={req} />
              <Warnings req={req} />
              <StepBar req={req} />
            </Card>
            <Card testId="request-lines"><ul>{(req.lines || []).map((ln) => <LineRow key={ln.id} line={ln} />)}</ul>
              {bucketOf(req) === "progress" && ((req.summary || {}).open_rests > 0 || (req.summary || {}).open_claims > 0) &&
                <p className="mt-2 text-sm text-amber-300" data-testid="owner-decides">{t("wp06.owner_decides")}</p>}
            </Card>
            {arrived && canAcceptRole(user?.role) && (
              <BigButton icon={Truck} onClick={() => navigate(deliveryLink({ request: requestId }), { state: { from: `/portal/requests/${requestId}` } })} data-testid="go-accept">{t("wp06.accept.go")}</BigButton>
            )}
            <RequestPhotos requestId={requestId} />
            <History state={history} />
          </div>
        )}
      </LoadState>
    </PortalScreen>
  );
}
