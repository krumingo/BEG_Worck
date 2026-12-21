// RC90 WP-06 — "Доставки" for the technician (mockup §2.5; Р180, Р186): what was unloaded on my
// objects waits for a count, article by article: ✓ Има го / ✗ Няма го. Only this makes goods
// "докарано". A shortfall becomes a rest for the owner. The driver has no way in here.
import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Check, CheckCheck, CheckCircle2, PackageCheck, Truck, X } from "lucide-react";
import { useAuth } from "@/contexts/AuthContext";
import { MediaUploader } from "@/components/media";
import { Textarea } from "@/components/ui/textarea";
import {
  buildAcceptance, canAccept, canAcceptRole, fileIdOf, fmtQty, knownProjects, myProjects, projectLabel, r4,
  rememberProjects, requestsApi, tripsApi, wantedCards,
} from "@/lib/portal/deliveries";
import { BigButton, BottomSheet, Card, Empty, LineName, LoadState, Notice, Pill, PortalScreen, QtyPicker } from "./ui";
import { useFieldUser, useLoad, useSend } from "./hooks";

const keyOf = (card, ln) => `${ln.request_id || card.request_id}:${ln.line_id || ln.id}`;
const cardId = (c) => (c.trip_id ? `${c.trip_id}-${c.project_id}` : c.request_id);

/** To accept + on the way, with the object names; "техникът сам" cards get their request's source. */
async function loadDeliveries(link) {
  const [cards, requests, projects] = await Promise.all([
    tripsApi.toAccept(), requestsApi.list().catch(() => []), myProjects().catch(() => []),
  ]);
  rememberProjects(projects);
  rememberProjects(requests);
  const byId = Object.fromEntries(requests.map((r) => [r.id, r]));
  const moving = requests
    .map((r) => ({ ...r, moving: (r.lines || []).filter((ln) => ln.stage === "road") }))
    .filter((r) => r.moving.length);
  return { link, cards: cards.map((c) => (c.trip_id ? c : { ...c, source: (byId[c.request_id] || {}).source })), moving };
}

export default function DeliveriesScreen({ back }) {
  const { t } = useTranslation();
  const { user } = useAuth();
  if (user && !canAcceptRole(user.role)) {
    return (
      <PortalScreen title={t("wp06.accept.title")} back={back} testId="deliveries-forbidden">
        <Notice tone="warn">{user.role === "Driver" ? t("wp06.err.DRIVER_CANNOT_ACCEPT") : t("wp06.err.forbidden")}</Notice>
      </PortalScreen>
    );
  }
  return <Deliveries back={back} />;
}

function Deliveries({ back }) {
  const { t } = useTranslation();
  // a notice or a request points at one delivery: ?trip=<id>&project=<id> or ?request=<id>
  const [params] = useSearchParams();
  const link = ["trip", "project", "request"].map((k) => params.get(k) || "").join("|");
  const state = useLoad(() => loadDeliveries(link), [link]);
  const [open, setOpen] = useState(null);
  const [linked, setLinked] = useState({ ids: [], gone: false });
  const shown = useRef("||");
  const [done, setDone] = useState(null);
  const names = knownProjects();
  const { cards = [], moving = [] } = state.data || {};
  const place = (c) => projectLabel(c.project_id, names, t, c);
  const loaded = state.data;
  useEffect(() => {
    // once per link, with data read for that link: after "Приех" the sheet does not open again
    if (!loaded || loaded.link !== link || shown.current === link) return;
    shown.current = link;
    const [trip, project, request] = link.split("|");
    const found = trip || request ? wantedCards(loaded.cards, { trip, project, request }) : [];
    setLinked({ ids: found.map(cardId), gone: !!(trip || request) && !found.length });
    setDone(null);
    setOpen(found.length === 1 ? found[0] : null);   // a trip for several objects → the person picks
  }, [loaded, link]);
  const first = (c) => (linked.ids.includes(cardId(c)) ? 0 : 1);
  const ordered = [...cards].sort((a, b) => first(a) - first(b));
  return (
    <PortalScreen title={t("wp06.accept.title")} back={back} onReload={state.reload} loading={state.loading} testId="deliveries">
      <LoadState state={state}>
        {done && (
          <Notice tone={done.short ? "warn" : "ok"} testId="accepted-note">
            <span className="flex items-center gap-2">
              <CheckCircle2 className="h-5 w-5 shrink-0" />{done.short ? t("wp06.accept.done_short") : t("wp06.accept.done")}
            </span>
          </Notice>
        )}
        {linked.gone && !done && <Notice testId="delivery-gone">{t("wp06.accept.gone")}</Notice>}
        {cards.length === 0 && <Empty icon={PackageCheck} testId="nothing-to-accept">{t("wp06.accept.empty")}</Empty>}
        <div className="mt-3 space-y-3">
          {ordered.map((c) => (
            <Card key={cardId(c)} testId={`accept-${cardId(c)}`} className={first(c) ? "" : "ring-2 ring-primary"}>
              <div className="mb-1 flex items-start justify-between gap-2">
                <span className="min-w-0 break-words text-base font-semibold text-foreground">{place(c)}</span>
                <Pill tone="warn">{c.lines.length}</Pill>
              </div>
              <p className="mb-2 text-sm text-muted-foreground">
                {c.trip_id
                  ? t("wp06.accept.by_driver", { name: c.driver_name || "", number: c.trip_number || "" })
                  : t("wp06.accept.by_self", { number: c.request_number || "" })}
              </p>
              <ul className="mb-3 text-sm text-muted-foreground">
                {c.lines.map((ln) => (
                  <li key={keyOf(c, ln)} className="break-words">{ln.material_name} · {fmtQty(ln.qty_loaded)} {ln.unit}</li>
                ))}
              </ul>
              <BigButton icon={PackageCheck} onClick={() => { setDone(null); setOpen(c); }} data-testid={`open-${cardId(c)}`}>
                {t("wp06.accept.open")}
              </BigButton>
            </Card>
          ))}
        </div>
        {moving.length > 0 && (
          <section className="mt-6" data-testid="on-the-way">
            <h2 className="mb-2 flex items-center gap-2 text-sm font-semibold text-muted-foreground">
              <Truck className="h-4 w-4" />{t("wp06.accept.on_way")}
            </h2>
            <div className="space-y-3">
              {moving.map((r) => (
                <Card key={r.id}>
                  <p className="break-words text-[15px] font-semibold text-foreground">
                    {place(r)} <span className="font-mono text-xs text-primary">{r.request_number}</span>
                  </p>
                  <ul className="text-sm text-muted-foreground">
                    {r.moving.map((ln) => (
                      <li key={ln.id} className="break-words">{ln.material_name} · {fmtQty(ln.qty_loaded)} {ln.unit}</li>
                    ))}
                  </ul>
                </Card>
              ))}
            </div>
          </section>
        )}
      </LoadState>
      <AcceptSheet card={open} place={open ? place(open) : ""} onClose={() => setOpen(null)}
        onDone={(short) => { setOpen(null); setDone({ short }); state.reload(); }} />
    </PortalScreen>
  );
}

const MARK = "flex min-h-[56px] items-center justify-center gap-2 rounded-xl border text-[15px] font-semibold ";
const OFF = "border-border bg-card text-foreground";

function AcceptSheet({ card, place, onClose, onDone }) {
  const { t } = useTranslation();
  const { user, known } = useFieldUser();
  const { run, busy, error, clearError } = useSend(t);
  const [marks, setMarks] = useState({});
  const [note, setNote] = useState("");
  const [files, setFiles] = useState([]);
  useEffect(() => { setMarks({}); setNote(""); setFiles([]); clearError(); }, [card, clearError]);
  const counted = useMemo(() => ((card && card.lines) || []).map((ln) => {
    const m = marks[keyOf(card, ln)];
    return { ...ln, counted: m && m.has === false ? 0 : m && m.qty != null ? m.qty : ln.qty_loaded };
  }), [card, marks]);
  if (!card) return null;

  const allowed = canAccept(user, counted, { source: card.source });
  const mark = (ln, patch) => {
    clearError();
    setMarks((m) => ({ ...m, [keyOf(card, ln)]: { ...m[keyOf(card, ln)], ...patch } }));
  };
  const markAll = () => {
    clearError();
    setMarks(Object.fromEntries(card.lines.map((ln) => [keyOf(card, ln), { has: true, qty: r4(ln.qty_loaded) }])));
  };
  const built = buildAcceptance(card, marks, { note, fileIds: files });
  const short = counted.some((ln) => r4(ln.counted) < r4(ln.qty_loaded));
  // A trip may carry goods for several objects and the file rights look at the first one: the
  // photo goes to the request, which always belongs to this object.
  const photoRequest = (card.lines[0] || {}).request_id || card.request_id;
  const accept = async () => {
    const url = card.trip_id
      ? tripsApi.stopUrl(card.trip_id, card.project_id, "accept")
      : requestsApi.url(card.request_id, "accept");
    const r = await run("accept", url, built.body);
    if (r) onDone(short);
  };
  return (
    <BottomSheet open onClose={onClose} title={`${t("wp06.accept.sheet")} · ${place}`} testId="accept-sheet">
      <ul className="mb-4 space-y-3">
        {card.lines.map((ln) => {
          const id = ln.line_id || ln.id;
          const m = marks[keyOf(card, ln)] || {};
          const loaded = r4(ln.qty_loaded);
          const yes = m.has === true;
          const no = m.has === false;
          return (
            <li key={keyOf(card, ln)} className="rounded-2xl border border-border p-3" data-testid={`count-${id}`}>
              <LineName line={ln} qty={loaded} />
              <div className="mt-2 grid grid-cols-2 gap-2">
                <button type="button" aria-pressed={yes} onClick={() => mark(ln, { has: true, qty: yes ? m.qty : loaded })}
                  data-testid={`has-${id}`} className={MARK + (yes ? "border-emerald-500 bg-emerald-500/15 text-emerald-300" : OFF)}>
                  <Check className="h-5 w-5" />{t("wp06.accept.has")}
                </button>
                <button type="button" aria-pressed={no} onClick={() => mark(ln, { has: false, qty: 0 })}
                  data-testid={`hasnt-${id}`} className={MARK + (no ? "border-red-500 bg-red-500/15 text-red-300" : OFF)}>
                  <X className="h-5 w-5" />{t("wp06.accept.hasnt")}
                </button>
              </div>
              {yes && (
                <div className="mt-2">
                  <QtyPicker label={t("wp06.accept.counted")} value={m.qty ?? loaded} max={loaded} unit={ln.unit}
                    onChange={(qty) => mark(ln, { qty })} testId={`counted-${id}`} />
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {card.lines.length > 1 && (
        <BigButton tone="plain" className="mb-4" icon={CheckCheck} onClick={markAll} data-testid="all-here">
          {t("wp06.accept.all_here")}
        </BigButton>
      )}
      <Textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} placeholder={t("wp06.accept.note")}
        aria-label={t("wp06.accept.note")} className="mb-3 text-base" data-testid="accept-note" />
      <MediaUploader contextType="materialRequest" contextId={photoRequest} category="delivery" multiple compact={false}
        className="mb-4 [&>button]:w-full" testId="accept-photo" label={t("wp06.load.photo")}
        onUploaded={(rows) => setFiles((f) => [...new Set([...f, ...rows.map(fileIdOf).filter(Boolean)])])} />
      {short && !built.problem && <Notice tone="warn" testId="short-note">{t("wp06.accept.short")}</Notice>}
      {known && !allowed && <Notice tone="warn" testId="rights-off">{t("wp06.err.rights_accept")}</Notice>}
      {error && <Notice tone="bad" testId="accept-error">{error.text}</Notice>}
      <BigButton className="mt-3" icon={Check} busy={busy === "accept"} onClick={accept} data-testid="accept-btn"
        disabled={!!built.problem || !known || !allowed || !!busy}>{t("wp06.accept.confirm")}</BigButton>
    </BottomSheet>
  );
}
