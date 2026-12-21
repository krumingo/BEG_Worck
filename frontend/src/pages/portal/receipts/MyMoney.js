// RC90 WP-08 — „Пари за покупки“: the person's own accountable account (Р194(1), Р198 „парите —
// едно голямо число“). „✓ Получих“ confirms the money; the system itself never pays.
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { apiErrorText } from "@/lib/idempotency";
import AccountableReport, { useNames } from "./AccountableReport";
import { confirmReceived, myAccountable } from "./receiptsApi";
import { BigButton, Loading, cash, useText } from "./ui";

export default function MyMoney({ onNew }) {
  const t = useText();
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(null);
  const names = useNames();
  const load = useCallback(() => {
    setFailed(false);
    return myAccountable().then(setData).catch(() => { setFailed(true); setData({ report: null }); });
  }, []);
  useEffect(() => { load(); }, [load]);

  const received = async (h) => {
    setBusy(h.transfer_id);
    try {
      await confirmReceived(h.transfer_id);
      toast.success(t("receivedOk"));
      await load();
    } catch (err) { toast.error(apiErrorText(err, t("error"))); } finally { setBusy(null); }
  };

  if (!data) return <Loading />;
  const rep = data.report;
  return (
    <div className="mx-auto max-w-lg space-y-4 p-4" data-testid="my-money">
      <h1 className="text-xl font-bold">💵 {t("money")}</h1>
      {failed && <p className="text-sm text-destructive" role="alert">{t("loadFailed")} <button type="button" className="underline" onClick={load}>{t("retry")}</button></p>}
      {!failed && !rep && <p className="py-8 text-center text-sm text-muted-foreground" data-testid="no-account">{t("noMoney")}</p>}
      {rep && (
        <>
          {(rep.pending_handovers || []).map((h) => (
            <div key={h.transfer_id} className="space-y-2 rounded-2xl border border-primary bg-primary/10 p-4" data-testid={`handover-${h.transfer_id}`}>
              <p className="text-center text-2xl font-bold">{cash(h.amount, rep.currency)}</p>
              <p className="text-center text-xs text-muted-foreground">{h.date} {h.note}</p>
              <BigButton busy={busy === h.transfer_id} onClick={() => received(h)} data-testid={`received-${h.transfer_id}`}>✓ {t("received")}</BigButton>
            </div>
          ))}
          {onNew && <BigButton onClick={onNew} variant="outline">📷 {t("snap")}</BigButton>}
          <AccountableReport report={rep} projectName={names} own />
        </>
      )}
    </div>
  );
}
