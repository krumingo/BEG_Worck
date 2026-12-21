/**
 * RC90 fix-03d — „Махни от телефона“ for a record the server refused, asked first. The refusal stays
 * with the office (console, „Отказани“) when the server holds it; the dialog says which it is.
 */
import { useState } from "react";
import { Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { offlineQueue } from "@/lib/offline";

export default function DiscardRecord({ row, className = "" }) {
  const { t } = useTranslation();
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const remove = async () => {
    setBusy(true);
    try { await offlineQueue.discard(row.local_id); setAsk(false); } finally { setBusy(false); }
  };
  return (
    <>
      <button type="button" onClick={() => setAsk(true)} data-testid={`offline-discard-${row.local_id}`}
        className={`inline-flex min-h-[44px] items-center justify-center gap-1.5 rounded-lg px-2 text-sm font-medium text-muted-foreground active:bg-muted ${className}`}>
        <Trash2 className="h-4 w-4" aria-hidden />{t("wp03.offline.discard")}
      </button>
      {ask && (
        <div className="fixed inset-0 z-[90] flex items-end justify-center bg-black/60 p-4 sm:items-center" role="dialog" aria-modal="true"
          aria-label={t("wp03.offline.discardTitle")} data-testid="offline-discard-dialog">
          <div className="w-full max-w-sm rounded-xl border border-border bg-card p-5 text-foreground shadow-xl">
            <h2 className="mb-2 font-semibold">{t("wp03.offline.discardTitle")}</h2>
            <p className="text-sm">{t("wp03.offline.discardText")}</p>
            <p className="mt-2 text-sm text-muted-foreground" data-testid="offline-discard-office">{t(row.on_server ? "wp03.offline.discardOffice" : "wp03.offline.discardNowhere")}</p>
            <div className="mt-4 flex justify-end gap-2">
              <button type="button" onClick={() => setAsk(false)} className="min-h-[44px] rounded-md px-3 text-sm active:bg-muted" data-testid="offline-discard-keep">{t("wp03.offline.discardKeep")}</button>
              <button type="button" onClick={remove} disabled={busy} data-testid="offline-discard-confirm"
                className="min-h-[44px] rounded-md bg-destructive px-3 text-sm font-semibold text-destructive-foreground disabled:opacity-50">{t("wp03.offline.discard")}</button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
