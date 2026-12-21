// RC90 WP-08 — correcting a saved receipt: the person's draft / returned one („Изпрати
// отново“) and, for the office, a sent one — also the sums of an unreadable photo (Р194(2)).
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useAuth } from "@/contexts/AuthContext";
import { MediaThumb } from "@/components/media";
import { apiErrorText, createKeyHolder } from "@/lib/idempotency";
import ReceiptForm from "./ReceiptForm";
import { GROSS, NET, bodyOf, formFromReceipt, isOffice, problemOf, withReading } from "./formState";
import { getReceipt, linkPhoto, submitReceipt, updateReceipt } from "./receiptsApi";
import useReceiptLists from "./useReceiptLists";
import { BigButton, FullSheet, Loading, useText } from "./ui";

export const photoOf = (doc) => (doc?.media_url
  ? { url: doc.media_url, mime_type: /\.pdf$/i.test(doc.media_url) ? "application/pdf" : "image/jpeg" } : null);

export default function ReceiptEdit({ receiptId, onBack, onSaved }) {
  const t = useText();
  const { user } = useAuth();
  const role = user?.role;
  const lists = useReceiptLists(user);
  const [doc, setDoc] = useState(null);
  const [form, setForm] = useState(null);
  const [busy, setBusy] = useState(false);
  const key = useRef(createKeyHolder()).current;

  useEffect(() => {
    let live = true;
    getReceipt(receiptId).then((d) => {
      if (!live) return;
      setDoc(d);
      // the worker sees one price — what he paid (Р198); a cash receipt is read the same way
      const saved = formFromReceipt(d, role === "Worker" || d.document_type === "cash_receipt" ? GROSS : NET);
      // read by the AI but never filled in: the reading is the proposal, what a person typed stays
      const read = !d.lines?.length && d.ai_reading?.status === "read" ? withReading(saved, d.ai_reading) : null;
      setForm(read ? { ...read, doc_kind: d.doc_kind && d.doc_kind !== "goods" ? d.doc_kind : read.doc_kind,
        supplier_name: saved.supplier_name || read.supplier_name, receipt_no: saved.receipt_no || read.receipt_no,
        receipt_date: saved.receipt_date || read.receipt_date, currency: saved.currency || read.currency,
        document_type: d.document_type || read.document_type } : saved);
    }).catch((err) => { toast.error(apiErrorText(err, t("error"))); onBack(); });
    return () => { live = false; };
  }, [receiptId]);  // eslint-disable-line react-hooks/exhaustive-deps

  if (!doc || !form || !lists) return <FullSheet title={t("receipt")} onBack={onBack} testId="receipt-edit"><Loading /></FullSheet>;
  const sent = doc.status === "submitted";
  const mine = doc.buyer_user_id === user?.id;
  const problem = problemOf(form, { role, isOwnerBuyer: mine && !sent, hasMedia: !!doc.media_id });

  const save = async () => {
    setBusy(true);
    try {
      let out = await updateReceipt(doc.id, bodyOf(form, { role, text: t }));
      if (!sent) {
        if (doc.media_id && mine) await linkPhoto(doc.media_id, doc.id).catch(() => null);
        out = await submitReceipt(doc.id, key.get());
        key.settle();
      }
      toast.success(t(sent ? "saved" : "sent"));
      onSaved(out);
    } catch (err) {
      key.settle(err);
      toast.error(apiErrorText(err, t("error")));
    } finally { setBusy(false); }
  };

  return (
    <FullSheet title={t("receipt")} onBack={onBack} testId="receipt-edit"
      footer={<>
        {problem && <p className="mb-2 text-center text-sm text-amber-600" data-testid="problem">{t(problem)}</p>}
        <BigButton busy={busy} disabled={!!problem} onClick={save} data-testid="edit-save">✓ {t(sent ? "save" : "sendAgain")}</BigButton>
      </>}>
      {doc.return_reason && <p className="rounded-xl bg-red-500/10 p-3 text-sm" data-testid="return-reason">↩ {doc.return_reason}</p>}
      {photoOf(doc) && <MediaThumb item={photoOf(doc)} className={isOffice(role) ? "h-80 w-full [&_img]:object-contain" : "h-40 w-full [&_img]:object-contain"} alt={t("photo")} />}
      {/* hinted by WP-09 only: the person sees which receipts were read by the AI */}
      {doc.ai_reading?.status === "read" && <p className="text-xs text-muted-foreground">🤖 {t("readByAi")}</p>}
      <ReceiptForm form={form} setForm={setForm} role={role} projects={lists.projects} vehicles={lists.vehicles}
        accounts={lists.accounts} showAccount={isOffice(role)} />
    </FullSheet>
  );
}
