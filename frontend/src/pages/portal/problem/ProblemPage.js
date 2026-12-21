/**
 * RC90 WP-16 — „⚠️ Проблем“ (/portal/problem, FLOW-026, Р182): the object, a photo, a few words →
 * an alarm for the managers of the object. Below: the person's own signals and the answers.
 *
 * Without a connection nothing written is lost: the text and the object stay on the phone. With the
 * offline queue on (PWA-02) a problem WITHOUT photos waits there and goes by itself. A problem with
 * photos is never queued (the queue takes the text only): the screen says so and keeps everything.
 */
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router-dom";
import { AlertTriangle, Building2, Camera, Check, Send, X } from "lucide-react";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { isConnectivityError, offlineQueue, sendOrQueue } from "@/lib/offline";
import { idempotencyHeaders } from "@/lib/idempotency";
import { refusal } from "@/lib/alarms";
import { usePortalNav } from "@/lib/portal/navigation";
import { useLoad } from "@/lib/portal/useLoad";
import { fileProblem, PHOTO_TYPES, uploadFile } from "@/components/media/mediaApi";
import AlarmCard from "@/components/alarms/AlarmCard";
import PortalLayout from "../PortalLayout";
import { SiteTiles } from "../pickers";
import { BigButton, Empty, FIELD, FullStep, LoadState, Notice } from "../ui";
import { clearDraft, keyFor, readDraft, saveDraft } from "./problemDraft";

/** Mirror of backend services/field_problem.py REPORTERS; the server decides. */
export const REPORTERS = ["Worker", "Technician", "Driver", "SiteManager", "Admin", "Owner"];
export const MAX_PHOTOS = 8;

let seq = 0;
const preview = (file) => { try { return URL.createObjectURL(file); } catch { return ""; } };

function ProblemForm({ user, sites, wanted, onSent }) {
  const { t } = useTranslation();
  const old = useRef(readDraft(user.id));
  const [site, setSite] = useState(() => {
    const has = (id) => sites.some((s) => s.project_id === id);
    if (wanted && has(wanted)) return wanted;
    if (old.current && has(old.current.site)) return old.current.site;
    return sites.length === 1 ? sites[0].project_id : "";
  });
  const [text, setText] = useState(old.current?.text || "");
  // { key, name, fileId? , file?, url? } — a photo from the draft has only its id and its name
  const [photos, setPhotos] = useState(() => (old.current?.files || []).map((f) => ({ key: f.id, name: f.name, fileId: f.id })));
  const [tryKey, setTryKey] = useState(old.current?.key || null);
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);           // { tone, text, noPhoto }
  const input = useRef(null);
  const urls = useRef([]);
  useEffect(() => () => urls.current.forEach((u) => u && URL.revokeObjectURL(u)), []);
  useEffect(() => {
    saveDraft(user.id, { site, text, key: tryKey, files: photos.filter((p) => p.fileId).map((p) => ({ id: p.fileId, name: p.name })) });
  }, [user.id, site, text, photos, tryKey]);

  const add = (e) => {
    const files = Array.from(e.target.files || []);
    e.target.value = "";
    const bad = files.map((f) => fileProblem(f)).find(Boolean);
    const good = files.filter((f) => !fileProblem(f)).slice(0, Math.max(0, MAX_PHOTOS - photos.length));
    if (bad) setNotice({ tone: "error", text: bad });
    else if (good.length < files.length) setNotice({ tone: "warn", text: t("wp16.problem.maxPhotos", { n: MAX_PHOTOS }) });
    else setNotice(null);
    setPhotos((cur) => [...cur, ...good.map((file) => {
      const url = preview(file);
      urls.current.push(url);
      seq += 1;
      return { key: `new-${seq}`, name: file.name, file, url };
    })]);
  };

  const send = async (withPhotos = true) => {
    if (busy) return;
    if (!site) { setNotice({ tone: "warn", text: t("wp16.problem.needSite") }); return; }
    if (text.trim().length < 3) { setNotice({ tone: "warn", text: t("wp16.problem.needText") }); return; }
    setBusy(true);
    setNotice(null);
    let step = "photo";
    try {
      const ids = [];
      for (const p of withPhotos ? photos : []) {
        let id = p.fileId;
        if (!id) {
          // eslint-disable-next-line no-await-in-loop
          id = (await uploadFile(p.file, { category: "defect" })).id;
          setPhotos((cur) => cur.map((x) => (x.key === p.key ? { ...x, fileId: id } : x)));   // not sent twice
        }
        if (!ids.includes(id)) ids.push(id);
      }
      step = "problem";
      const body = { project_id: site, text: text.trim(), file_ids: ids };
      const key = keyFor(tryKey, body);
      setTryKey(key);
      saveDraft(user.id, { site, text, key, files: photos.filter((p) => ids.includes(p.fileId)).map((p) => ({ id: p.fileId, name: p.name })) });
      const post = () => API.post("/field-problems", body, idempotencyHeaders(key.value));
      const r = ids.length ? { queued: false, response: await post() }
        : await sendOrQueue({ opType: "field.problem", payload: { project_id: site, text: body.text }, projectId: site, send: post });
      clearDraft(user.id);
      onSent(r.queued ? "queued" : "sent", r.queued ? null : r.response.data);
    } catch (err) {
      const offline = isConnectivityError(err);
      const queue = offline && withPhotos && photos.length > 0 && offlineQueue.isEnabled();
      setNotice({ tone: "error", noPhoto: queue,
        text: offline ? t(step === "photo" ? "wp16.problem.offlinePhoto" : "wp16.problem.offline") : refusal(err, { offline: "", fallback: t("wp16.failed") }) });
      setBusy(false);
    }
  };

  const name = sites.find((s) => s.project_id === site)?.name;
  if (!sites.length) return <Empty testId="problem-no-sites">{t("wp16.problem.noSites")}</Empty>;
  return (
    <div className="space-y-4" data-testid="problem-form">
      <button type="button" onClick={() => setPicking(true)} data-testid="problem-site"
        className="flex min-h-[60px] w-full items-center gap-3 rounded-2xl border border-border bg-card px-4 py-3 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-ring">
        <Building2 className="h-6 w-6 shrink-0 text-primary" aria-hidden />
        <span className={`text-base font-semibold ${name ? "text-foreground" : "text-muted-foreground"}`}>{name || t("wp16.problem.pickSite")}</span>
      </button>
      <div>
        <input ref={input} type="file" className="hidden" accept={PHOTO_TYPES.join(",")} capture="environment" onChange={add} data-testid="problem-file" />
        <div className="grid grid-cols-3 gap-2">
          {photos.map((p) => (
            <div key={p.key} className="relative flex h-28 items-center justify-center overflow-hidden rounded-2xl border border-border bg-muted" data-testid="problem-photo">
              {p.url ? <img src={p.url} alt={p.name || t("wp16.photo")} className="h-full w-full object-cover" /> : <span className="flex flex-col items-center gap-1 px-2 text-center text-xs text-muted-foreground"><Check className="h-5 w-5 text-emerald-600" aria-hidden />{t("wp16.problem.photoKept")}</span>}
              <button type="button" disabled={busy} aria-label={t("wp16.problem.removePhoto")} onClick={() => setPhotos((cur) => cur.filter((x) => x.key !== p.key))}
                className="absolute right-1 top-1 flex h-11 w-11 items-start justify-end p-1"><span className="rounded-full bg-black/70 p-1 text-white"><X className="h-4 w-4" aria-hidden /></span></button>
            </div>
          ))}
          {photos.length < MAX_PHOTOS && (
            <button type="button" disabled={busy} onClick={() => input.current?.click()} data-testid="problem-add-photo"
              className={`flex h-28 flex-col items-center justify-center gap-1.5 rounded-2xl border border-dashed border-border bg-card font-semibold text-foreground focus:outline-none focus-visible:ring-2 focus-visible:ring-ring ${photos.length ? "text-xs" : "col-span-3 text-base"}`}>
              <Camera className="h-7 w-7 text-primary" aria-hidden />{t(photos.length ? "wp16.problem.morePhoto" : "wp16.problem.photo")}
            </button>
          )}
        </div>
      </div>
      <div>
        <label className="mb-1.5 block text-sm font-medium" htmlFor="problem-text">{t("wp16.problem.what")}</label>
        <textarea id="problem-text" rows={4} maxLength={2000} className={`${FIELD} h-auto py-2.5`} value={text} disabled={busy} onChange={(e) => setText(e.target.value)} data-testid="problem-text" />
      </div>
      {notice && <Notice tone={notice.tone} testId="problem-notice">{notice.text}</Notice>}
      {notice?.noPhoto && <BigButton tone="outline" onClick={() => send(false)} busy={busy} data-testid="problem-no-photo">{t("wp16.problem.withoutPhoto")}</BigButton>}
      <BigButton icon={Send} onClick={() => send()} busy={busy} data-testid="problem-send">{t("wp16.problem.send")}</BigButton>
      <FullStep open={picking} onClose={() => setPicking(false)} title={t("wp16.problem.pickSite")} testId="problem-sites">
        <SiteTiles sites={sites} chosen={site ? [site] : []} onTap={(s) => { setSite(s.project_id); setPicking(false); }} testId="problem-site" />
      </FullStep>
    </div>
  );
}

/** Addresses a field role can open; the office screens send it back to its panel. */
const fieldLink = (a) => /^\/(portal|tech)\//.test(a.link || "");

function Signals({ rows, wantedId, onChanged }) {
  const { go } = usePortalNav();
  return <div className="space-y-3">{rows.map((a) => (
    <AlarmCard key={a.id} alarm={a} highlight={a.id === wantedId} onChanged={onChanged} onOpen={fieldLink(a) ? go : undefined} />
  ))}</div>;
}

export default function ProblemPage() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const [params] = useSearchParams();
  const wantedId = params.get("alarm");
  const reporter = REPORTERS.includes(user?.role);
  const [sent, setSent] = useState(null);               // null | "sent" | "queued"
  const [round, setRound] = useState(0);
  const sites = useLoad(async () => (reporter
    ? ((await API.get("/field-problems/sites")).data.items || []).map((p) => ({ ...p, project_id: p.id })) : []), [reporter]);
  const mine = useLoad(async () => (await API.get("/alarms", { params: { mine: true, status: "", page_size: 20 } })).data.items || [], []);
  // what somebody else reported and the Owner gave to this person: he sees it here and closes it
  const given = useLoad(async () => (await API.get("/alarms", { params: { assigned: "me", status: "open", page_size: 20 } })).data.items || [], []);
  const wanted = useLoad(async () => (wantedId ? (await API.get(`/alarms/${encodeURIComponent(wantedId)}`)).data : false), [wantedId]);
  const again = () => { mine.reload(); given.reload(); if (wantedId) wanted.reload(); };
  const done = (how) => { setSent(how); mine.reload(); window.scrollTo?.(0, 0); };
  const toDo = (given.data || []).filter((a) => a.id !== wantedId);
  const rows = (mine.data || []).filter((a) => a.id !== wantedId && !toDo.some((x) => x.id === a.id));

  return (
    <PortalLayout title={t("wp16.problem.title")} testId="problem-page" onReload={again} loading={mine.loading}>
      {wantedId && (
        <section className="mb-6" data-testid="problem-wanted">
          {wanted.data ? <Signals rows={[wanted.data]} wantedId={wantedId} onChanged={again} />
            : wanted.error && <Notice tone="warn">{refusal(wanted.error.response?.status === 404 ? null : wanted.error, { offline: t(wanted.error.response ? "wp16.notFound" : "wp16.offline"), fallback: t("wp16.failed") })}</Notice>}
        </section>
      )}
      {toDo.length > 0 && (
        <section className="mb-8" data-testid="problem-given">
          <h2 className="mb-3 text-base font-bold text-foreground">{t("wp16.problem.given")}</h2>
          <Signals rows={toDo} onChanged={again} />
        </section>
      )}
      {reporter && (sent ? (
        <div className="rounded-2xl border border-emerald-500/40 bg-emerald-500/10 p-5 text-center" role="status" data-testid={`problem-${sent}`}>
          <Check className="mx-auto mb-2 h-9 w-9 text-emerald-600 dark:text-emerald-400" aria-hidden />
          <p className="text-lg font-bold text-foreground">{t(`wp16.problem.${sent}`)}</p>
          <p className="mb-4 mt-1 text-sm text-muted-foreground">{t(`wp16.problem.${sent}Text`)}</p>
          <BigButton tone="outline" icon={AlertTriangle} onClick={() => { setSent(null); setRound((n) => n + 1); }} data-testid="problem-again">{t("wp16.problem.again")}</BigButton>
        </div>
      ) : (
        <LoadState state={sites}>
          {sites.data && <ProblemForm key={round} user={user} sites={sites.data} wanted={params.get("project_id")} onSent={done} />}
        </LoadState>
      ))}
      {rows.length > 0 && (
        <section className="mt-8" data-testid="problem-mine">
          <h2 className="mb-3 text-base font-bold text-foreground">{t("wp16.problem.mine")}</h2>
          <Signals rows={rows} onChanged={again} />
        </section>
      )}
      {!reporter && !wantedId && !toDo.length && <Notice tone="warn" testId="problem-not-reporter">{t("wp16.problem.notReporter")}</Notice>}
    </PortalLayout>
  );
}
