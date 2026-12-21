/**
 * AdvanceApprovals — advances/loans above the firm's limit (Р118, BOT3-06): what still waits for
 * the second person and what is approved and can be given now. Nothing here is a given advance:
 * the money moves only when POST /advances is sent again with the approved request.
 * Reads GET /payment-approvals (finance roles); no approvals -> renders nothing.
 */
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import API from "@/lib/api";
import { apiErrorText, idempotencyHeaders } from "@/lib/idempotency";
import { Button } from "@/components/ui/button";

const ADVANCE_ACTION = "hr.advance.create";

export default function AdvanceApprovals({ refreshKey, onGiven, formatCurrency }) {
  const { t } = useTranslation();
  const [items, setItems] = useState([]);
  const [busy, setBusy] = useState(null);

  const load = useCallback(async () => {
    try {
      const [approved, pending] = await Promise.all(["approved", "pending"].map(
        (status) => API.get("/payment-approvals", { params: { status } })));
      setItems([...(approved.data || []), ...(pending.data || [])].filter((a) => a.action === ADVANCE_ACTION));
    } catch { setItems([]); }          // the finance module is off: no approvals to show
  }, []);
  useEffect(() => { load(); }, [load, refreshKey]);

  const give = async (appr) => {
    setBusy(appr.id);
    try {
      // the exact approved request; an approval is used once, so its id is the key of the payment
      await API.post("/advances", { ...appr.request, approval_id: appr.id },
        idempotencyHeaders(`advance-approved-${appr.id}`));
      if (onGiven) await onGiven();
    } catch (err) {
      alert(apiErrorText(err, t("toast.saveFailed")));
    } finally {
      setBusy(null);
      load();
    }
  };

  if (!items.length) return null;
  return (
    <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 mb-6 space-y-2" data-testid="advance-approvals">
      <p className="text-sm font-semibold text-amber-400">{t("wp04.advance.approvalsTitle")}</p>
      <p className="text-xs text-muted-foreground">{t("wp04.advance.approvalsHint")}</p>
      {items.map((a) => (
        <div key={a.id} className="flex flex-wrap items-center gap-3 text-sm" data-testid={`advance-approval-${a.id}`}>
          <span className="font-medium text-foreground">{a.subject?.recipient_name || "—"}</span>
          <span className="font-mono">{formatCurrency(a.amount)}</span>
          {a.status === "approved" ? (
            <Button size="sm" className="h-7 text-xs" disabled={!!busy} onClick={() => give(a)} data-testid={`advance-give-${a.id}`}>
              {t("wp04.advance.giveApproved")}
            </Button>
          ) : (
            <span className="text-xs text-amber-400">{t("wp04.pay.waitingApproval")}</span>
          )}
        </div>
      ))}
    </div>
  );
}
