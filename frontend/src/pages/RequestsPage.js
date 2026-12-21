// RC90 WP-06 — the office "Заявки" (Р186): чакат / в процес / доставени by object, what waits for
// a decision, and the decision itself in the side sheet. The server returns the requests the
// person may see (Owner/Admin/Accountant all, SiteManager the objects they are on).
import { useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ClipboardList, PackageCheck, Plus, RefreshCw } from "lucide-react";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  bucketOf, canAcceptRole, canCreateRequest, catalogue, countRequests, groupByProject, hasProblem, isDecider,
  OVERVIEW_ROLES, requestsApi,
} from "@/lib/portal/deliveries";
import { Empty, LoadState, Pill } from "./portal/delivery/ui";
import { useLoad } from "./portal/delivery/hooks";
import OfficeRequestSheet from "./portal/requests/OfficeRequestSheet";
import { RequestCard } from "./portal/requests/parts";

export const TABS = Object.freeze(["wait", "progress", "done", "problem", "refused", "all"]);
export const inTab = (req, tab) => tab === "all" || (tab === "problem" ? hasProblem(req) : bucketOf(req) === tab);

const rowsOf = (r) => { const d = r && r.data; return Array.isArray(d) ? d : (d && (d.items || d.data)) || []; };
const FROM = { state: { from: "/requests" } };   // the back bar returns here
const none = () => [];

/** A register that comes in pages (/warehouses, /counterparties: at most 100 rows each) → all
 * of it, so no supplier is missing from the list. */
async function allPages(url) {
  const out = [];
  for (let page = 1; page <= 20; page += 1) {
    const r = await API.get(url, { params: { page, page_size: 100 } });
    out.push(...rowsOf(r));
    if (page >= ((r.data && r.data.total_pages) || 1)) break;
  }
  return out;
}

/** What the decision needs; only the people who decide load it. */
async function loadLists() {
  const [warehouses, users, suppliers, stock] = await Promise.all([
    allPages("/warehouses").catch(none), API.get("/users").then(rowsOf).catch(none),
    allPages("/counterparties").catch(none), API.get("/warehouse-stock").then(rowsOf).catch(none)]);
  return { warehouses: warehouses.filter((w) => w.type !== "project"), suppliers, stock,
    drivers: users.filter((u) => u.role === "Driver" && u.is_active !== false) };
}

export default function RequestsPage() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const tab = TABS.includes(params.get("tab")) ? params.get("tab") : "wait";
  const open = params.get("id");
  const [search, setSearch] = useState("");
  const decider = isDecider(user?.role);
  const state = useLoad(async () => {
    const [requests, overview] = await Promise.all([
      requestsApi.list(),
      // the list stops at 200 requests; the counters of /overview do not
      OVERVIEW_ROLES.includes(user?.role) ? requestsApi.overview().catch(() => null) : null]);
    return { requests, counts: (overview && overview.counts) || null };
  }, [user?.role]);
  const listState = useLoad(() => (decider ? loadLists() : Promise.resolve(null)), [decider]);
  const { requests = [], counts } = state.data || {};
  const lists = useMemo(() => {
    const l = listState.data || {};
    return { warehouses: l.warehouses || [], drivers: l.drivers || [], suppliers: l.suppliers || [], items: catalogue(l.stock, requests) };
  }, [listState.data, requests]);

  const own = countRequests(requests);
  const c = counts || own;
  const badge = { wait: c.wait, progress: c.in_progress, done: c.done, problem: requests.filter(hasProblem).length, refused: c.rejected };
  const word = search.trim().toLowerCase();
  const groups = groupByProject(requests.filter((r) => inTab(r, tab) && (!word
    || [r.request_number, r.project_name, r.project_code, r.requested_by_name, ...(r.lines || []).map((ln) => ln.material_name)]
      .some((v) => String(v || "").toLowerCase().includes(word)))));
  const whole = Object.fromEntries(groupByProject(requests).map((g) => [g.project_id, g]));
  const go = (patch) => { const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) { if (v) p.set(k, v); else p.delete(k); } setParams(p, { replace: true }); };
  const current = requests.find((r) => r.id === open);

  return (
    <div className="mx-auto w-full max-w-5xl p-4 sm:p-6" data-testid="requests-page">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-bold text-foreground">{t("wp06.office.title")}</h1>
        <div className="flex flex-wrap gap-2">
          {canAcceptRole(user?.role) && <Button variant="outline" className="h-11 gap-2" onClick={() => navigate("/portal/delivery", FROM)} data-testid="office-deliveries">
            <PackageCheck className="h-4 w-4" />{t("wp06.accept.title")}</Button>}
          {canCreateRequest(user?.role) && <Button className="h-11 gap-2" onClick={() => navigate("/portal/requests/new", FROM)} data-testid="office-new">
            <Plus className="h-4 w-4" />{t("wp06.my.new")}</Button>}
          <Button variant="outline" className="h-11 w-11 p-0" aria-label={t("wp06.refresh")} onClick={state.reload} data-testid="office-refresh">
            <RefreshCw className={`h-4 w-4 ${state.loading ? "animate-spin motion-reduce:animate-none" : ""}`} /></Button>
        </div>
      </div>
      <div className="mb-4 flex gap-2 overflow-x-auto pb-1" role="group" aria-label={t("wp06.office.title")}>
        {TABS.map((k) => (
          <button key={k} type="button" aria-pressed={tab === k} onClick={() => go({ tab: k })} data-testid={`office-tab-${k}`}
            className={`flex min-h-[44px] shrink-0 items-center gap-2 rounded-lg border px-3 text-sm font-medium ${tab === k ? "border-primary bg-primary/15 text-primary" : "border-border bg-card text-muted-foreground"}`}>
            {t(`wp06.office.tab_${k}`)}{badge[k] > 0 && <Pill tone={k === "problem" ? "warn" : k === "wait" ? "info" : "neutral"}>{badge[k]}</Pill>}
          </button>
        ))}
      </div>
      <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder={t("wp06.office.search")} aria-label={t("wp06.office.search")}
        className="mb-4 h-11 max-w-md" data-testid="office-search" />
      <LoadState state={state}>
        {groups.length === 0 && <Empty icon={ClipboardList} testId="office-empty">{word ? t("wp06.office.not_found") : t(`wp06.office.empty_${tab}`)}</Empty>}
        <div className="space-y-6">
          {groups.map((g) => {
            const all = whole[g.project_id];
            return (
              <section key={g.project_id} data-testid={`object-${g.project_id}`}>
                <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
                  <h2 className="min-w-0 break-words text-base font-semibold text-foreground">{[g.code, g.name].filter(Boolean).join(" · ")}</h2>
                  <span className="text-sm text-muted-foreground" data-testid={`arrived-${g.project_id}`}>{t("wp06.office.arrived", { a: all.arrived, n: all.lines })}</span>
                </div>
                <div className="mb-3 h-1.5 overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-emerald-500" style={{ width: `${all.lines ? Math.round((all.arrived / all.lines) * 100) : 0}%` }} /></div>
                <div className="grid gap-3 md:grid-cols-2">{g.requests.map((r) => <RequestCard key={r.id} req={r} showAuthor onOpen={() => go({ id: r.id })} />)}</div>
              </section>
            );
          })}
        </div>
      </LoadState>
      <OfficeRequestSheet requestId={open} projectName={(current && current.project_name) || ""} lists={lists}
        onClose={() => go({ id: null })} onChanged={state.reload} />
    </div>
  );
}
