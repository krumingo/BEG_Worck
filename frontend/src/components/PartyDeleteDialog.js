// RC90 WP-15 (fix-15b, FLOW-032) — delete of a counterparty / a client. The server refuses a
// record with history (409 PARTY_HAS_HISTORY) and says what it is named in; the dialog then
// shows that text and offers the archive that already exists (`archive_field` := false).
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter,
  AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import API from "@/lib/api";
import { apiErrorText } from "@/lib/idempotency";
import { toast } from "sonner";

export default function PartyDeleteDialog({ open, onOpenChange, url, title, description, deletedText, onDone }) {
  const { t } = useTranslation();
  const [blocked, setBlocked] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => { setBlocked(null); }, [open, url]);

  const send = async (call, doneText) => {
    setBusy(true);
    try {
      const res = await call();
      // MASTER_DATA_MODE=enforce: the server archives a used record by itself
      toast.success(res?.data?.archived ? t("wp15.party.archived") : doneText);
      onOpenChange(false);
      onDone();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (detail?.error_code === "PARTY_HAS_HISTORY") setBlocked(detail);
      else toast.error(apiErrorText(err, t("common.error")));
    } finally {
      setBusy(false);
    }
  };

  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{blocked ? t("wp15.party.blocked") : title}</AlertDialogTitle>
          <AlertDialogDescription data-testid="party-delete-text">
            {blocked ? blocked.message : description}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{t("common.cancel")}</AlertDialogCancel>
          {!blocked && (
            <Button variant="destructive" disabled={busy} data-testid="party-delete"
              onClick={() => send(() => API.delete(url), deletedText)}>
              {t("common.delete")}
            </Button>
          )}
          {blocked?.can_archive && (
            <Button disabled={busy} data-testid="party-archive"
              onClick={() => send(() => API.put(url, { [blocked.archive_field]: false }), t("wp15.party.archived"))}>
              {t("wp15.party.archive")}
            </Button>
          )}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
