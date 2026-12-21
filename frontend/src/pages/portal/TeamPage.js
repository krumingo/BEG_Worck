/**
 * RC90 WP-02 — „Екип“ (Р183): the technician reports the people of his object, one by one or
 * several at once. „Еднакво за всички“ = the same works for everybody; „Всеки на своя“ = each
 * person his own. Every line is stamped „отчетен от техник <име>“ by the server and goes to
 * „Проверка“. Who has a report today comes from the reports themselves (Р189).
 */
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Building2, Check, Send, UserPlus, Users } from "lucide-react";
import { toast } from "sonner";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/contexts/AuthContext";
import { availablePeople, createLaborWriter, dayHours, mySites, refusal, refusalCode, refusalText, sitePeople } from "@/lib/portal/api";
import { usePortalNav } from "@/lib/portal/navigation";
import { isConnectivityError } from "@/lib/offline";
import { LABOR, teamOf } from "@/lib/offline/laborReports";
import { SLOT } from "@/lib/portal/offlineData";
import { TEAM_REPORT_ROLES } from "@/lib/portal/registry";
import { buildTeamCalls, emptyItem, fmtHours, over8People, personName } from "@/lib/portal/rules";
import { useLoad } from "@/lib/portal/useLoad";
import KeptData, { useKept } from "./KeptData";
import OfflineReports, { FixNotice, useOfflineFix } from "./OfflineReports";
import PausedField, { usePauseReason } from "./PausedField";
import PortalLayout from "./PortalLayout";
import { SitePicker } from "./pickers";
import { BigButton, BottomSheet, Empty, FIELD, LoadState, Notice, Over8Sheet, ReasonSheet } from "./ui";
import WorkRows from "./WorkRows";

const toPerson = (e) => ({ worker_id: e.employee_id, worker_name: personName(e), has_report: !!e.has_report, hours: e.total_hours || 0 });

export default function TeamPage() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const { go } = usePortalNav();
  const [params] = useSearchParams();
  const sites = useLoad(() => mySites(), []);
  const [siteId, setSiteId] = useState(params.get("project_id"));
  const people = useLoad(async () => (siteId ? (await sitePeople(siteId)).map(toPerson) : null), [siteId]);
  const [picking, setPicking] = useState(false);
  const [adding, setAdding] = useState(false);
  const [extra, setExtra] = useState([]);            // people added by hand for this report
  const [chosen, setChosen] = useState([]);
  const [same, setSame] = useState(true);
  const [works, setWorks] = useState([emptyItem()]);
  const [perPerson, setPerPerson] = useState({});
  const [step, setStep] = useState("people");        // people | works
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState(null);
  const [panel, setPanel] = useState(false);         // the company still wants the presence first
  const [over8, setOver8] = useState(null);
  const [late, setLate] = useState({ open: false, reason: "", over8: false });   // a corrected report of a past day
  const sent = useRef(new Set());                    // the calls of this report already accepted
  const writer = useRef(null);
  if (!writer.current) writer.current = createLaborWriter();

  // One object → no choice to make.
  useEffect(() => {
    if (!siteId && (sites.data || []).length === 1) setSiteId(sites.data[0].project_id);
  }, [sites.data, siteId]);

  const site = (sites.data || []).find((s) => s.project_id === siteId);
  const fix = useOfflineFix(LABOR.team, (payload) => {                                   // „Поправи“ (fix-03c)
    const s = teamOf(payload);
    setSiteId(s.siteId); setExtra(s.people); setChosen(s.people.map((p) => p.worker_id));
    setSame(s.same); setWorks(s.works); setPerPerson(s.perPerson); setStep("works");
    setProblem(null); setPanel(false); sent.current = new Set();
    pause.setValue(payload.pause_reason || "");
  });
  const pause = usePauseReason(sites.data, [siteId], fix.day);                          // Р203
  // people from the phone: who has a report today is not known (fix-03d)
  const fromPhone = useKept([SLOT.people(siteId)]) !== null;
  const known = people.data || [];
  const list = [...known, ...extra.filter((e) => !known.some((p) => p.worker_id === e.worker_id))]
    .filter((p) => p.worker_id !== user?.id);
  const missing = list.filter((p) => !p.has_report);
  const picked = list.filter((p) => chosen.includes(p.worker_id));
  const resetWork = () => {
    setStep("people"); setChosen([]); setWorks([emptyItem()]); setPerPerson({}); setSame(true);
    setProblem(null); setPanel(false); sent.current = new Set();
  };
  const chooseSite = ([id]) => {
    setPicking(false);
    if (id !== siteId) { setSiteId(id); setExtra([]); resetWork(); pause.clear(); }
  };
  const toggle = (id) => setChosen((c) => (c.includes(id) ? c.filter((x) => x !== id) : [...c, id]));
  const startWorks = () => { setProblem(null); setStep("works"); };

  const send = async (confirmed = false, lateReason = null) => {
    const built = buildTeamCalls({ projectId: siteId, people: picked, same, works, perPerson });
    if (built.problem) {
      const text = t(`wp02.problem.${built.problem}`, { site: site?.name || "", activity: "" });
      setProblem(built.worker ? `${built.worker}: ${text}` : text);
      return;
    }
    if (!pause.ok) { setProblem(t("wp02.paused.need")); return; }
    setProblem(null); setPanel(false); setBusy(true);
    try {
      if (!confirmed) {
        const hours = await dayHours(picked.map((p) => p.worker_id), fix.past ? fix.day : undefined).catch(() => ({}));
        const over = over8People(picked, built.totals, hours);
        if (over.length) { setOver8(over); return; }
      }
      if (fix.past && lateReason === null) { setOver8(null); setLate({ open: true, reason: fix.reason, over8: confirmed }); return; }
      let queued = false;
      for (let i = 0; i < built.calls.length; i += 1) {
        const mark = JSON.stringify(built.calls[i]);
        if (!sent.current.has(mark)) {
          // eslint-disable-next-line no-await-in-loop
          const res = await writer.current.teamReport({ ...built.calls[i], over8: confirmed, pauseReason: pause.reason,
            ...(fix.past ? { date: fix.day, reason: lateReason, late: !["Admin", "Owner"].includes(user?.role) } : {}) }, i);
          queued = queued || !!res.queued;
          sent.current.add(mark);
        }
      }
      setOver8(null); setLate({ open: false, reason: "", over8: false });
      await fix.done();
      toast.success(queued ? t("wp03.offline.saved") : t(fix.past ? "wp03.offline.sentLate" : "wp02.team.sent", { n: picked.length }));
      resetWork(); pause.clear();
      if (!queued) people.reload();
    } catch (err) {
      setLate((l) => ({ ...l, open: false }));
      const code = refusalCode(err);
      if (code === "OVER_8_CONFIRM_REQUIRED") {
        const d = refusal(err);
        setOver8([{ worker_id: d.worker_id, name: personName(list.find((p) => p.worker_id === d.worker_id) || {}), total: d.total_hours }]);
      } else if (pause.refused(err)) {
        setOver8(null); setProblem(t("wp02.paused.need"));
      } else {
        setOver8(null);
        setPanel(code === "PRESENCE_REQUIRED_ON_OBJECT");
        // Part of the report may be saved already — say so; „Изпрати“ then sends only the rest.
        const partly = sent.current.size ? `${t("wp02.team.partly", { n: sent.current.size, all: built.calls.length })} ` : "";
        setProblem(`${partly}${refusalText(err, t)}`);
      }
    } finally { setBusy(false); }
  };

  const own = (id) => perPerson[id] || [emptyItem()];
  const setOwn = (id) => (items) => setPerPerson((m) => ({ ...m, [id]: items }));

  return (
    <PortalLayout title={t("wp02.screen.team")} roles={TEAM_REPORT_ROLES} onReload={siteId ? people.reload : sites.reload} loading={people.loading} testId="portal-team">
      <OfflineReports fixing={fix.id} onSent={people.reload} />
      <FixNotice fix={fix} />
      <KeptData slots={[SLOT.sites, SLOT.people(siteId)]} onBack={() => { sites.reload(); people.reload(); }}>
        {fromPhone && <p data-testid="team-unknown">{t("wp03.offline.teamUnknown")}</p>}
      </KeptData>
      <LoadState state={sites}>
        <BigButton tone="outline" icon={Building2} className="mb-4" onClick={() => setPicking(true)} data-testid="team-site">
          <span className="truncate">{site ? site.name : t("wp02.sites.pickOne")}</span>
        </BigButton>
        {sites.data && !sites.data.length && <Empty testId="no-sites">{t("wp02.sites.none")}</Empty>}
        {siteId && step === "people" && (
          <LoadState state={people}>
            {missing.length > 1 && (
              <BigButton icon={Users} className="mb-3" onClick={() => { setChosen(missing.map((p) => p.worker_id)); startWorks(); }} data-testid="team-all-missing">
                {t(fromPhone ? "wp03.offline.teamAll" : "wp02.team.allMissing", { n: missing.length })}
              </BigButton>
            )}
            {!list.length && <Empty testId="no-people">{t("wp02.team.none")}</Empty>}
            <div className="space-y-2">
              {list.map((p) => {
                const on = chosen.includes(p.worker_id);
                return (
                  <button key={p.worker_id} type="button" aria-pressed={on} onClick={() => toggle(p.worker_id)} data-testid={`person-${p.worker_id}`}
                    className={`flex min-h-[56px] w-full items-center gap-3 rounded-2xl border px-4 py-2.5 text-left active:scale-[0.99] ${on ? "border-primary bg-primary/10" : "border-border bg-card"}`}>
                    <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full border ${on ? "border-primary bg-primary text-primary-foreground" : "border-border"}`}>{on && <Check className="h-4 w-4" aria-hidden />}</span>
                    <span className="min-w-0 flex-1 truncate text-base font-medium text-foreground">{personName(p)}</span>
                    {!fromPhone && <span className={`shrink-0 text-sm ${p.has_report ? "text-emerald-600 dark:text-emerald-400" : "text-amber-600 dark:text-amber-400"}`}>
                      {p.has_report ? t("wp02.h", { n: fmtHours(p.hours) }) : t("wp02.team.noReport")}
                    </span>}
                  </button>
                );
              })}
            </div>
            <BigButton tone="outline" icon={UserPlus} className="mt-3" onClick={() => setAdding(true)} data-testid="team-add">{t("wp02.team.add")}</BigButton>
            {picked.length > 0 && (
              <div className="sticky bottom-2 mt-3">
                <BigButton onClick={startWorks} data-testid="team-next">{t("wp02.team.report", { n: picked.length })}</BigButton>
              </div>
            )}
          </LoadState>
        )}
        {siteId && step === "works" && (
          <div className="space-y-4" data-testid="team-works">
            <button type="button" onClick={() => setStep("people")} data-testid="team-people-back"
              className="min-h-[44px] w-full rounded-xl border border-border bg-card px-4 py-2 text-left text-sm text-foreground">
              <Users className="mr-2 inline h-4 w-4 text-primary" aria-hidden />{picked.map(personName).join(", ")}
            </button>
            {picked.length > 1 && (
              <div className="grid grid-cols-2 gap-2">
                {[[true, "same"], [false, "own"]].map(([v, key]) => (
                  <button key={key} type="button" aria-pressed={same === v} onClick={() => setSame(v)} data-testid={`team-${key}`}
                    className={`min-h-[48px] rounded-xl border px-2 text-sm font-semibold ${same === v ? "border-primary bg-primary/10 text-primary" : "border-border bg-card text-muted-foreground"}`}>{t(`wp02.team.${key}`)}</button>
                ))}
              </div>
            )}
            {same ? (
              <WorkRows projectId={siteId} siteName={site?.name} items={works} onChange={setWorks} photos={site?.can_upload_photo !== false} />
            ) : picked.map((p) => (
              <section key={p.worker_id} className="rounded-2xl border border-border bg-card p-3.5" data-testid={`own-${p.worker_id}`}>
                <h2 className="mb-2 text-base font-bold text-foreground">{personName(p)}</h2>
                <WorkRows projectId={siteId} siteName={site?.name} items={own(p.worker_id)} onChange={setOwn(p.worker_id)} photos={site?.can_upload_photo !== false} testId={`own-${p.worker_id}`} />
              </section>
            ))}
            <PausedField pause={pause} />
            {problem && <Notice tone="error" testId="team-problem">{problem}</Notice>}
            {panel && <BigButton tone="outline" onClick={() => go("/tech?panel=1")} data-testid="team-presence">{t("wp02.team.presence")}</BigButton>}
            <BigButton icon={Send} onClick={() => send(false)} busy={busy && !over8} disabled={!picked.length} data-testid="team-send">{t("wp02.send")}</BigButton>
          </div>
        )}
      </LoadState>
      <SitePicker open={picking} sites={sites.data || []} chosen={siteId ? [siteId] : []} onDone={chooseSite} onClose={() => setPicking(false)} />
      <AddPerson open={adding} projectId={siteId} skip={[user?.id, ...list.map((p) => p.worker_id)]} onClose={() => setAdding(false)}
        onPick={(p) => { setExtra((x) => [...x, p]); setChosen((c) => [...c, p.worker_id]); setAdding(false); }} />
      <Over8Sheet open={over8 !== null} people={over8 || []} busy={busy} onConfirm={() => send(true, late.reason.trim() || null)} onClose={() => setOver8(null)} />
      <ReasonSheet open={late.open} title={t("wp03.offline.lateTitle")} label={t("wp02.late.label")} action={t("wp02.late.send")} value={late.reason} busy={busy}
        onChange={(reason) => setLate((l) => ({ ...l, reason }))} onConfirm={() => send(late.over8, late.reason.trim())}
        onClose={() => setLate({ open: false, reason: "", over8: false })} />
    </PortalLayout>
  );
}

function AddPerson({ open, projectId, skip, onPick, onClose }) {
  const { t } = useTranslation();
  const [rows, setRows] = useState(null);
  const [q, setQ] = useState("");
  const [offline, setOffline] = useState(false);
  useEffect(() => {
    if (!open || !projectId) return undefined;
    let alive = true;
    setRows(null); setQ(""); setOffline(false);
    availablePeople(projectId).then((r) => { if (alive) setRows(r); })
      .catch((err) => { if (alive) { setRows([]); setOffline(isConnectivityError(err)); } });
    return () => { alive = false; };
  }, [open, projectId]);
  const s = q.trim().toLowerCase();
  const shown = (rows || []).filter((p) => p.worker_name && !skip.includes(p.worker_id) && (!s || p.worker_name.toLowerCase().includes(s)));
  return (
    <BottomSheet open={open} onClose={onClose} title={t("wp02.team.add")} testId="add-person">
      <input className={`${FIELD} mb-3`} value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("wp02.search")} aria-label={t("wp02.search")} />
      {offline && <Notice tone="warn" testId="add-person-offline">{t("wp03.offline.addPerson")}</Notice>}
      <div className="grid gap-2">
        {shown.slice(0, 50).map((p) => (
          <button key={p.worker_id} type="button" data-testid={`add-${p.worker_id}`}
            onClick={() => onPick({ worker_id: p.worker_id, worker_name: p.worker_name, has_report: false, hours: 0 })}
            className="min-h-[48px] rounded-xl border border-border bg-card px-4 py-2 text-left text-base text-foreground active:bg-muted">{p.worker_name}</button>
        ))}
      </div>
    </BottomSheet>
  );
}
