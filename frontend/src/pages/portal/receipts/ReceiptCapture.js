// RC90 WP-08 — „📷 Снимай фактура“: one photo, one flow for everybody (Р196, Р197, Р198).
//
//   photo → File Registry (WP-10 MediaUploader; the original is kept first, CLAUDE §4)
//     → AI on (WP-09): a draft receipt + /ai/receipts/{id}/read → „⛽ Гориво?“ ✓ Да / ✗ Не
//       → the form filled in, every line to be checked by the person;
//     → AI off / failed: the same form, typed by hand (Р76, Р94);
//     → „Не се чете“: 📷 Пак · 📨 Изпрати така — Крум ще я провери · ⌨ by hand (Р194(2)).
//   „✓ Изпрати“ → POST/PUT /api/receipts → /submit. Nothing is written to pending_expenses.
import { useRef, useState } from "react";
import { toast } from "sonner";
import { useAuth } from "@/contexts/AuthContext";
import { MediaThumb, MediaUploader, errorCode } from "@/components/media";
import { apiErrorText, createIdempotencyHolder, createKeyHolder } from "@/lib/idempotency";
import { ONLINE_ONLY_MESSAGE } from "@/lib/offline/queue";
import ReceiptForm, { PayTiles } from "./ReceiptForm";
import { bodyOf, defaultPay, isOffice, newForm, problemOf, unreadableBody, withReading } from "./formState";
import { aiAvailable, createReceipt, getReceipt, linkPhoto, myReceipts, readReceipt, submitReceipt, updateReceipt } from "./receiptsApi";
import useReceiptLists from "./useReceiptLists";
import { BigButton, FIELD, KIND_ICON, Loading, Tile, cash, useText } from "./ui";

const offline = () => typeof navigator !== "undefined" && navigator.onLine === false;

export default function ReceiptCapture(props) {
  const { user } = useAuth();
  const lists = useReceiptLists(user);
  const [round, setRound] = useState(0);
  if (!lists) return <Loading />;
  return <Capture key={round} {...props} user={user} lists={lists} onAgain={() => setRound((r) => r + 1)} />;
}

function Capture({ user, lists, projectId = null, requestId = null, onDone, onCancel, onAgain }) {
  const t = useText();
  const role = user?.role;
  const { projects, vehicles, requests, balance, accounts } = lists;
  const startProject = projectId || (projects.length === 1 ? projects[0].id : null);
  const [form, setForm] = useState(() => newForm({ projectId: startProject, requestId, vehicles,
    paidWith: defaultPay({ role, requestId, balance }) }));
  const [step, setStep] = useState("snap");          // snap | reading | bad | kind | pick | form | done
  const [media, setMedia] = useState(null);
  const [twin, setTwin] = useState(null);            // an earlier receipt with the same photo
  const [sent, setSent] = useState(null);
  const [busy, setBusy] = useState(false);
  const [buyer, setBuyer] = useState("");            // the office enters a receipt of another person
  const draft = useRef(null);                        // the server draft of this capture
  const linked = useRef(null);
  const keys = useRef({ create: createIdempotencyHolder(), submit: createKeyHolder() }).current;
  // Р198: no kind question when goods is the only answer (worker; opened from a project / request)
  const goodsOnly = role === "Worker" || !!projectId || !!requestId;

  const link = async (receipt, mediaId) => {
    if (!mediaId || linked.current === mediaId) return;
    try { await linkPhoto(mediaId, receipt.id); linked.current = mediaId; } catch { /* tried again at the next save */ }
  };

  /** Creates the draft once; afterwards every save changes the same draft. */
  const store = async (body) => {
    let doc;
    if (draft.current) doc = await updateReceipt(draft.current.id, body);
    else {
      // the key belongs to this exact body: after a lost answer a changed form is a new request
      const first = buyer ? { ...body, buyer_user_id: buyer } : body;
      doc = await createReceipt(first, keys.create.keyFor("receipt", first));
      keys.create.done();
    }
    draft.current = doc;
    await link(doc, body.media_id || doc.media_id);
    return doc;
  };

  const manual = () => setStep(goodsOnly ? "form" : "pick");

  const onPhoto = async ([file]) => {
    setMedia(file);
    if (file.duplicate) {
      const same = await myReceipts().then((d) => (d.items || []).find((r) => r.media_id === file.id
        && r.id !== draft.current?.id && r.status !== "rejected")).catch(() => null);
      setTwin(same || null);
    }
    if (!(await aiAvailable())) {
      if (draft.current) await store({ media_id: file.id }).catch(() => null);
      manual();
      return;
    }
    setStep("reading");
    try {
      const doc = await store({ media_id: file.id, project_id: form.project_id, paid_with: form.paid_with });
      const read = await readReceipt(doc.id);
      const reading = read?.ai_reading;
      if (reading?.status === "read") {
        const next = withReading(form, reading, { requests, projects });
        setForm(goodsOnly ? { ...next, doc_kind: "goods" } : next);
        setStep(goodsOnly ? "form" : "kind");
      } else if (reading?.status === "unreadable") setStep("bad");
      else { toast.info(t("aiOff")); manual(); }
    } catch (err) {
      toast.error(apiErrorText(err, t("aiOff")));
      manual();
    }
  };

  const send = async (body) => {
    if (offline()) { toast.error(ONLINE_ONLY_MESSAGE); return; }     // R61-1: money is never queued
    setBusy(true);
    try {
      let doc;
      try { doc = await store(body); } catch (err) {
        // the answer of the previous „Изпрати“ was lost on the way: it is already sent
        const now = errorCode(err) === "RECEIPT_NOT_EDITABLE" && draft.current ? await getReceipt(draft.current.id) : null;
        if (!now || !["submitted", "approved"].includes(now.status)) throw err;
        keys.submit.settle();
        setSent(now);
        setStep("done");
        return;
      }
      const out = await submitReceipt(doc.id, keys.submit.get());
      keys.submit.settle();
      setSent(out);
      setStep("done");
    } catch (err) {
      keys.submit.settle(err);
      toast.error(apiErrorText(err, err.response ? t("error") : ONLINE_ONLY_MESSAGE));
    } finally { setBusy(false); }
  };

  const problem = problemOf(form, { role, isOwnerBuyer: !buyer, hasMedia: !!media });
  const uploader = (label, testId, extra = {}) => (
    <MediaUploader category="receipt" compact={false} showList={false} label={label} testId={testId}
      onUploaded={onPhoto} onError={(m) => toast.error(m)}
      className="[&_button]:h-28 [&_button]:w-full [&_button]:text-lg [&_button]:font-bold" {...extra} />
  );
  const kindTile = (k) => (
    <Tile key={k} icon={KIND_ICON[k]} label={t(`kind.${k}`)} testId={`pick-${k}`} className="min-h-[110px]"
      onClick={() => { setForm((f) => ({ ...f, doc_kind: k, doc_subkind: k === "goods" ? f.doc_subkind : null })); setStep("form"); }} />
  );

  return (
    <div className="mx-auto max-w-lg space-y-5 p-4" data-testid="receipt-capture">
      {lists.projectsFailed && <p className="text-sm text-destructive" role="alert">{t("projectsFailed")}</p>}

      {step === "snap" && (
        <>
          <h1 className="text-xl font-bold">📷 {t("snap")}</h1>
          {isOffice(role) && lists.people.length > 0 && (
            <label className="block space-y-1 text-sm">{t("buyer")}
              <select className={FIELD} value={buyer} data-testid="buyer"
                onChange={(e) => { setBuyer(e.target.value); setForm((f) => ({ ...f, paid_with: e.target.value ? null : defaultPay({ role, requestId, balance }) })); }}>
                <option value="">{t("me")}</option>
                {lists.people.filter((p) => p.id !== user?.id).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </label>
          )}
          {uploader(t("snap"), "snap")}
          {uploader(t("file"), "snap-file", { accept: "file", capture: false, className: "[&_button]:w-full [&_button]:h-14" })}
          {onCancel && <BigButton variant="outline" onClick={onCancel}>{t("cancel")}</BigButton>}
        </>
      )}

      {step !== "snap" && step !== "done" && media && (
        <div className="flex items-center gap-3">
          <MediaThumb item={media} className="h-20 w-20" alt={t("photo")} />
          {twin && (
            <p className="text-sm text-amber-600" role="alert" data-testid="twin">⚠ {t("twin", { amount: cash(twin.totals?.total, twin.currency), status: t(`status.${twin.status}`) })}</p>
          )}
        </div>
      )}

      {step === "reading" && (
        <div className="py-10 text-center" role="status" data-testid="reading"><Loading /><p className="text-lg">🤖 {t("reading")}</p></div>
      )}

      {step === "kind" && (
        <div className="space-y-4 text-center" data-testid="kind-question">
          <p className="text-6xl" aria-hidden="true">{KIND_ICON[form.doc_kind]}</p>
          <p className="text-2xl font-bold">{t(`kindAsk.${form.doc_kind}`)}</p>
          <div className="grid grid-cols-2 gap-3">
            <BigButton onClick={() => setStep("form")} data-testid="kind-yes">✓ {t("yes")}</BigButton>
            <BigButton variant="outline" onClick={() => setStep("pick")} data-testid="kind-no">✗ {t("no")}</BigButton>
          </div>
        </div>
      )}

      {step === "pick" && (
        <div className="space-y-3" data-testid="kind-pick">
          <h2 className="text-lg font-bold">{t("whatIsIt")}</h2>
          <div className="grid grid-cols-3 gap-2">{["goods", "fuel", "vehicle"].map(kindTile)}</div>
        </div>
      )}

      {step === "bad" && (
        <div className="space-y-4" data-testid="unreadable">
          <h2 className="text-xl font-bold">⚠️ {t("unreadable")}</h2>
          {uploader(t("again"), "snap-again")}
          <PayTiles value={form.paid_with} role={role} onChange={(v) => setForm((f) => ({ ...f, paid_with: v }))} />
          <BigButton busy={busy} disabled={!form.paid_with} onClick={() => send(unreadableBody(form, media.id))} data-testid="send-unreadable">📨 {t("sendAsIs")}</BigButton>
          <BigButton variant="outline" onClick={manual} data-testid="by-hand">⌨ {t("byHand")}</BigButton>
        </div>
      )}

      {step === "form" && (
        <>
          <ReceiptForm form={form} setForm={setForm} role={role} projects={projects} vehicles={vehicles}
            accounts={accounts} showAccount={isOffice(role)} />
          {problem && <p className="text-center text-sm text-amber-600" data-testid="problem">{t(problem)}</p>}
          <BigButton busy={busy} disabled={!!problem} data-testid="send"
            onClick={() => send(bodyOf(form, { role, mediaId: media?.id, text: t }))}>✓ {t("send")}</BigButton>
          <button type="button" className="w-full py-2 text-sm underline" onClick={() => setStep("bad")} data-testid="cannot-read">{t("cannotRead")}</button>
        </>
      )}

      {step === "done" && (
        <div className="space-y-4 py-8 text-center" data-testid="receipt-sent">
          <p className="text-6xl" aria-hidden="true">✅</p>
          <p className="text-xl font-bold">{t(sent?.status === "approved" ? "sentApproved" : sent?.unreadable ? "sentUnreadable" : "sent")}</p>
          {!sent?.unreadable && <p className="text-3xl font-bold">{cash(sent?.totals?.total, sent?.currency)}</p>}
          <BigButton variant="outline" onClick={onAgain} data-testid="another">📷 {t("another")}</BigButton>
          {onDone && <BigButton onClick={() => onDone(sent)} data-testid="finish">{t("done")}</BigButton>}
        </div>
      )}
    </div>
  );
}
