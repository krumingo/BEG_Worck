// RC90 WP-06 — "＋ Нова заявка" (Р181, Р186): object, several items, "за кога". The number and the
// status "чака одобрение" come from the server at once; there is no draft from the phone.
import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { CheckCircle2, Plus, Send, X } from "lucide-react";
import { useAuth } from "@/contexts/AuthContext";
import { Input } from "@/components/ui/input";
import { buildRequest, canCreateRequest, myProjects, NEEDED_WHEN, requestsApi, UNITS } from "@/lib/portal/deliveries";
import { BigButton, LoadState, Notice, PortalScreen } from "../delivery/ui";
import { useLoad, useSend } from "../delivery/hooks";
import RequestPhotos from "./RequestPhotos";

const MAX_CHIPS = 8;
let rowSeq = 0;
const blank = () => ({ key: `r${++rowSeq}`, name: "", qty: "", unit: UNITS[0] });

function Chip({ on, children, ...rest }) {
  return <button type="button" aria-pressed={on} {...rest}
    className={`min-h-[44px] rounded-xl border px-4 py-2 text-left text-sm font-medium ${on ? "border-primary bg-primary/15 text-primary" : "border-border bg-card text-foreground"}`}>{children}</button>;
}

export default function NewRequestScreen() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const projects = useLoad(() => myProjects(), []);
  const [projectId, setProjectId] = useState(params.get("project_id") || "");
  const [when, setWhen] = useState("today");
  const [lines, setLines] = useState(() => [blank()]);
  const [problem, setProblem] = useState(null);
  const [sent, setSent] = useState(null);
  const { run, busy, error } = useSend(t);

  const list = (projects.data || []).filter((p) => !["Archived", "Cancelled"].includes(p.status));
  // one object only → it is chosen already
  const chosen = projectId || (list.length === 1 ? list[0].id : "");
  const setLine = (key, patch) => { setProblem(null); setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l))); };

  const submit = async () => {
    const built = buildRequest({ projectId: chosen, neededWhen: when, lines });
    if (built.problem) { setProblem(built); return; }
    setProblem(null);
    const r = await run("send", requestsApi.createUrl, built.body);
    if (r) setSent(r);
  };

  if (!canCreateRequest(user?.role)) {
    return <PortalScreen title={t("wp06.new.title")} back="/portal/requests" testId="new-request-screen">
      <Notice tone="warn" testId="create-forbidden">{t("wp06.new.forbidden")}</Notice></PortalScreen>;
  }
  if (sent) {
    return (
      <PortalScreen title={t("wp06.new.sent_title")} testId="request-sent">
        <div className="mb-6 flex flex-col items-center gap-3 rounded-2xl border border-emerald-500/40 bg-emerald-500/10 p-6 text-center">
          <CheckCircle2 className="h-12 w-12 text-emerald-400" />
          <p className="font-mono text-2xl font-bold text-foreground" data-testid="sent-number">{sent.request_number}</p>
          <p className="text-sm text-emerald-300">{t(`wp05.status.${sent.status}`, sent.status)}</p>
        </div>
        <div className="mb-4"><RequestPhotos requestId={sent.id} /></div>
        <BigButton onClick={() => navigate("/portal/requests")} data-testid="to-my-requests">{t("wp06.my.title")}</BigButton>
        <BigButton tone="plain" className="mt-3" icon={Plus} data-testid="one-more"
          onClick={() => { setSent(null); setLines([blank()]); }}>{t("wp06.my.new")}</BigButton>
      </PortalScreen>
    );
  }
  return (
    <PortalScreen title={t("wp06.new.title")} back="/portal/requests" testId="new-request-screen">
      {["trip", "waste"].includes(params.get("kind")) && <Notice tone="warn" testId="kind-note">{t("wp06.new.only_material")}</Notice>}
      <LoadState state={projects}>
        <section className="mb-5">
          <h2 className="mb-2 text-sm font-semibold text-muted-foreground">{t("wp06.new.project")}</h2>
          {list.length === 0 && <Notice tone="warn" testId="no-projects">{t("wp06.new.no_projects")}</Notice>}
          {list.length > MAX_CHIPS ? (
            <select value={chosen} onChange={(e) => { setProjectId(e.target.value); setProblem(null); }} data-testid="project-select" aria-label={t("wp06.new.project")}
              className="h-12 w-full rounded-xl border border-border bg-card px-3 text-base text-foreground">
              <option value="">{t("wp06.new.pick_project")}</option>
              {list.map((p) => <option key={p.id} value={p.id}>{[p.code, p.name].filter(Boolean).join(" · ")}</option>)}
            </select>
          ) : (
            <div className="flex flex-wrap gap-2" data-testid="project-chips">
              {list.map((p) => <Chip key={p.id} on={chosen === p.id} data-testid={`project-${p.id}`}
                onClick={() => { setProjectId(p.id); setProblem(null); }}>{p.name || p.code}</Chip>)}
            </div>
          )}
          {problem?.problem === "project" && <p className="mt-2 text-sm text-red-300" role="alert">{t("wp06.new.need_project")}</p>}
        </section>

        <section className="mb-5">
          <h2 className="mb-2 text-sm font-semibold text-muted-foreground">{t("wp06.new.items")}</h2>
          <ul className="space-y-3">
            {lines.map((l, i) => {
              const bad = problem && problem.line === i ? problem.problem : null;
              return (
                <li key={l.key} className="rounded-2xl border border-border bg-card p-3" data-testid={`row-${i}`}>
                  <div className="flex items-center gap-2">
                    <Input value={l.name} maxLength={80} placeholder={t("wp06.new.item_hint")} aria-label={t("wp06.new.item")} data-testid={`name-${i}`}
                      onChange={(e) => setLine(l.key, { name: e.target.value })} className="h-12 flex-1 text-base" />
                    {lines.length > 1 && (
                      <button type="button" aria-label={t("wp06.new.remove")} data-testid={`remove-${i}`} onClick={() => { setProblem(null); setLines((ls) => ls.filter((x) => x.key !== l.key)); }}
                        className="flex h-12 w-11 shrink-0 items-center justify-center rounded-xl text-muted-foreground"><X className="h-5 w-5" /></button>
                    )}
                  </div>
                  <div className="mt-2 grid grid-cols-2 gap-2">
                    <Input value={l.qty} inputMode="decimal" placeholder={t("wp06.new.qty")} aria-label={t("wp06.new.qty")} data-testid={`qty-${i}`}
                      onChange={(e) => setLine(l.key, { qty: e.target.value })} className="h-12 text-base" />
                    <select value={l.unit} onChange={(e) => setLine(l.key, { unit: e.target.value })} aria-label={t("wp06.new.unit")} data-testid={`unit-${i}`}
                      className="h-12 rounded-md border border-input bg-card px-3 text-base text-foreground">
                      {UNITS.map((u) => <option key={u} value={u}>{t(`wp06.unit.${u}`, u)}</option>)}
                    </select>
                  </div>
                  {bad && <p className="mt-2 text-sm text-red-300" role="alert" data-testid={`problem-${i}`}>{t(`wp06.new.need_${bad}`)}</p>}
                </li>
              );
            })}
          </ul>
          <BigButton tone="plain" icon={Plus} className="mt-3 h-12" onClick={() => setLines((ls) => [...ls, blank()])} data-testid="add-row">{t("wp06.new.add")}</BigButton>
        </section>

        <section className="mb-6">
          <h2 className="mb-2 text-sm font-semibold text-muted-foreground">{t("wp06.new.when")}</h2>
          <div className="flex flex-wrap gap-2">
            {NEEDED_WHEN.map((w) => <Chip key={w} on={when === w} onClick={() => setWhen(w)} data-testid={`when-${w}`}>{t(`wp06.when_cap.${w}`)}</Chip>)}
          </div>
        </section>

        {error && <Notice tone="bad" testId="send-error">{error.text}</Notice>}
        <BigButton icon={Send} busy={busy === "send"} onClick={submit} data-testid="send-request">{t("wp06.new.send")}</BigButton>
      </LoadState>
    </PortalScreen>
  );
}
