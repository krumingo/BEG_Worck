import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Check, Loader2 } from "lucide-react";
import API from "@/lib/api";
import { apiErrorText, createKeyHolder, idempotencyHeaders } from "@/lib/idempotency";
import { MAX_SIZE_MB, errorText, uploadFile } from "@/components/media/mediaApi";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";

/**
 * RC90 WP-12 / BOT4-20 — FLOW-003 „Interim Approval Receipt“: the office accepts an offer only
 * with the PDF the client signed (the client's own link is the other way). The file goes up
 * WITHOUT a link to the project: it shows prices, and a project file is seen by the whole
 * project team (R20). The server checks tenant, archive state and type.
 */
export function signedPdfProblem(file, t) {
  if (!file) return t("wp12.offerAccept.fileRequired");
  if (file.type !== "application/pdf") return t("wp12.offerAccept.pdfOnly");
  if (file.size > MAX_SIZE_MB * 1024 * 1024) return t("wp12.offerAccept.tooBig", { mb: MAX_SIZE_MB });
  return null;
}

export default function OfferAcceptDialog({ offer, open, onOpenChange, onAccepted }) {
  const { t } = useTranslation();
  const keyHolder = useMemo(() => createKeyHolder(), []);
  const [file, setFile] = useState(null);
  const [fileId, setFileId] = useState(null);   // uploaded already — a retry sends the same file
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (open) { setFile(null); setFileId(null); setError(""); }
  }, [open]);

  const pick = (e) => { setFile(e.target.files?.[0] || null); setFileId(null); setError(""); };

  const submit = async () => {
    const problem = signedPdfProblem(file, t);
    if (problem) { setError(problem); return; }
    setBusy(true);
    setError("");
    let id = fileId;
    if (!id) {
      try {
        const up = await uploadFile(file);
        id = up.file_id || up.id;
        setFileId(id);
      } catch (err) {
        setError(errorText(err, t("wp12.offerAccept.uploadFailed")));
        setBusy(false);
        return;
      }
    }
    let failure = null;
    try {
      await API.post(`/offers/${offer.id}/accept`,
        { approval_method: "signed_pdf", evidence_file_id: id }, idempotencyHeaders(keyHolder.get()));
    } catch (err) {
      failure = err;
      setError(apiErrorText(err, t("toast.errorOccurred")));
    }
    keyHolder.settle(failure);
    setBusy(false);
    if (!failure) {
      onOpenChange(false);
      onAccepted?.();
    }
  };

  return (
    <Dialog open={open} onOpenChange={(v) => !busy && onOpenChange(v)}>
      <DialogContent className="sm:max-w-[480px] bg-card border-border" data-testid="offer-accept-dialog">
        <DialogHeader>
          <DialogTitle>{t("wp12.offerAccept.title", { no: offer?.offer_no, version: offer?.version || 1 })}</DialogTitle>
          <DialogDescription>{t("wp12.offerAccept.hint")}</DialogDescription>
        </DialogHeader>
        <div className="space-y-2">
          <Label htmlFor="offer-accept-file">{t("wp12.offerAccept.file")} *</Label>
          <Input id="offer-accept-file" type="file" accept="application/pdf" onChange={pick} disabled={busy}
            data-testid="offer-accept-file" />
          <p className="text-xs text-muted-foreground">{t("wp12.offerAccept.linkHint")}</p>
          {error && <p className="text-sm text-red-400" role="alert" data-testid="offer-accept-error">{error}</p>}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>{t("common.cancel")}</Button>
          <Button onClick={submit} disabled={busy || !file} data-testid="offer-accept-submit">
            {busy ? <Loader2 className="w-4 h-4 animate-spin mr-1" /> : <Check className="w-4 h-4 mr-1" />}
            {t("common.accept")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
