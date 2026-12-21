// RC90 WP-06 — one request in the office: Owner/Admin approve (where from, who brings it) or
// refuse with a reason (Р186), give an untaken line to a driver (Р188(4)), decide a rest
// (Р188(1)) and damaged goods (Р188(2)). SiteManager and Accountant read the same screen
// without the buttons — the server refuses them anyway (DECIDER_ONLY).
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Check, X } from "lucide-react";
import { useAuth } from "@/contexts/AuthContext";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { Textarea } from "@/components/ui/textarea";
import {
  bucketOf, fmtQty, isDecider, matchItems, openClaims, openRest, refusalLines, requestsApi, suggestItem,
} from "@/lib/portal/deliveries";
import { BigButton, Card, LoadState, Notice } from "../delivery/ui";
import { useLoad, useSend } from "../delivery/hooks";
import { History, LineRow, OwnerAnswer, StatusPill, StepBar, Warnings, whenLabel } from "./parts";

const FIELD = "h-11 w-full rounded-lg border border-input bg-card px-3 text-sm text-foreground";
const personName = (u) => [u.first_name, u.last_name].filter(Boolean).join(" ") || u.name || u.id;

export default function OfficeRequestSheet({ requestId, projectName, lists, onClose, onChanged }) {
  const { t } = useTranslation();
  return (
    <Sheet open={!!requestId} onOpenChange={(o) => { if (!o) onClose(); }}>
      <SheetContent side="right" aria-describedby={undefined} data-testid="office-request"
        className="w-full overflow-y-auto p-5 sm:max-w-xl">
        <SheetTitle className="sr-only">{t("wp06.request")}</SheetTitle>
        {requestId && <Body key={requestId} requestId={requestId} projectName={projectName} lists={lists} onChanged={onChanged} />}
      </SheetContent>
    </Sheet>
  );
}

function Body({ requestId, projectName, lists, onChanged }) {
  const { t } = useTranslation();
  const { user } = useAuth();
  const state = useLoad(() => requestsApi.one(requestId), [requestId]);
  const history = useLoad(() => requestsApi.history(requestId), [requestId]);
  const { run, busy, error } = useSend(t);
  const [errorAt, setErrorAt] = useState(null);
  const req = state.data;
  const decider = isDecider(user?.role);

  const act = async (at, url, body) => {
    setErrorAt(at);
    const r = await run(at, url, body);
    if (r) onChanged();
    // after a refusal too: somebody may have decided meanwhile
    await Promise.all([state.reload(), history.reload()]);
    return r;
  };
  const errorFor = (at) => (error && errorAt === at ? error : null);

  return (
    <LoadState state={state}>
      {req && (
        <div className="space-y-4">
          <div className="pr-8">
            <div className="mb-1 flex items-start justify-between gap-2">
              <span className="font-mono text-lg font-bold text-primary" data-testid="office-number">{req.request_number}</span>
              <StatusPill req={req} />
            </div>
            <p className="break-words text-base font-semibold text-foreground">{req.project_name || projectName}</p>
            <p className="mb-2 text-xs text-muted-foreground">
              {req.requested_by_name ? `${req.requested_by_name} · ` : ""}{t("wp06.for_when", { when: whenLabel(req, t) })}
            </p>
            <OwnerAnswer req={req} />
            <Warnings req={req} />
            <StepBar req={req} />
          </div>
          <Card testId="office-lines">
            <ul>
              {(req.lines || []).map((ln) => (
                <LineRow key={ln.id} line={ln}>
                  {decider && (
                    <LineDecisions req={req} line={ln} lists={lists} busy={busy} errorFor={errorFor}
                      act={(what, body) => act(`${what}-${ln.id}`, requestsApi.lineUrl(req.id, ln.id, what), body)} />
                  )}
                </LineRow>
              ))}
            </ul>
          </Card>
          {bucketOf(req) === "wait" && req.status !== "draft" && (decider
            ? <Decide req={req} lists={lists} busy={busy} errorFor={errorFor}
                act={(what, body) => act(what, requestsApi.url(req.id, what), body)} />
            : <Notice testId="owner-only">{t("wp06.answer.wait")}</Notice>)}
          <History state={history} />
        </div>
      )}
    </LoadState>
  );
}

/** The decisions of one line: a driver for an untaken line, the rest, the damaged goods. */
function LineDecisions({ line, lists, busy, act, errorFor }) {
  const { t } = useTranslation();
  const [driver, setDriver] = useState("");
  const [other, setOther] = useState(false);
  const [supplier, setSupplier] = useState({ id: "", name: "" });
  const rest = openRest(line);
  const claims = openClaims(line);
  const untaken = line.stage === "pick" && !line.assigned_driver_id;
  const problem = errorFor(`assign-${line.id}`) || errorFor(`rest-decision-${line.id}`) || errorFor(`claim-decision-${line.id}`);
  if (!rest && !claims.length && !untaken) return null;
  const small = "min-h-[44px] rounded-lg border border-border bg-card px-3 text-sm font-medium text-foreground disabled:opacity-50";
  return (
    <div className="mt-2 space-y-2">
      {untaken && (
        <div className="flex gap-2">
          <select value={driver} onChange={(e) => setDriver(e.target.value)} className={FIELD} aria-label={t("wp05.decide.driver")} data-testid={`driver-${line.id}`}>
            <option value="">{t("wp05.decide.driver")}</option>
            {lists.drivers.map((d) => <option key={d.id} value={d.id}>{personName(d)}</option>)}
          </select>
          <button type="button" className={small} disabled={!driver || !!busy} data-testid={`assign-${line.id}`}
            onClick={() => act("assign", { driver_id: driver })}>{t("wp06.office.assign")}</button>
        </div>
      )}
      {rest && (
        <div className="space-y-2" data-testid={`rest-actions-${line.id}`}>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={small} disabled={!!busy} data-testid={`rest-next-${line.id}`}
              onClick={() => act("rest-decision", { decision: "next" })}>{t("wp06.office.rest_next")}</button>
            <button type="button" className={small} disabled={!!busy} aria-expanded={other} data-testid={`rest-other-${line.id}`}
              onClick={() => setOther((o) => !o)}>{t("wp06.office.rest_other")}</button>
            <button type="button" className={small} disabled={!!busy} data-testid={`rest-drop-${line.id}`}
              onClick={() => act("rest-decision", { decision: "drop" })}>{t("wp06.office.rest_drop")}</button>
          </div>
          {other && (
            <div className="space-y-2">
              <SupplierFields value={supplier} onChange={setSupplier} suppliers={lists.suppliers} testId={`rest-supplier-${line.id}`} />
              <button type="button" className={small} disabled={!!busy || !(supplier.id || supplier.name.trim())} data-testid={`rest-other-go-${line.id}`}
                onClick={() => act("rest-decision", { decision: "other", source: supplierSource(supplier) })}>{t("wp06.office.rest_other_go")}</button>
            </div>
          )}
        </div>
      )}
      {claims.map((c) => (
        <div key={c.id} className="flex flex-wrap items-center gap-2" data-testid={`claim-actions-${c.id}`}>
          <span className="text-xs text-muted-foreground">{t("wp06.fact.claim", { qty: fmtQty(c.qty), unit: line.unit })}</span>
          <button type="button" className={small} disabled={!!busy} data-testid={`claim-return-${c.id}`}
            onClick={() => act("claim-decision", { claim_id: c.id, decision: "return" })}>{t("wp06.office.claim_return")}</button>
          <button type="button" className={small} disabled={!!busy} data-testid={`claim-scrap-${c.id}`}
            onClick={() => act("claim-decision", { claim_id: c.id, decision: "scrap" })}>{t("wp06.office.claim_scrap")}</button>
        </div>
      ))}
      {problem && <Notice tone="bad" testId={`line-error-${line.id}`}>{problem.text}</Notice>}
    </div>
  );
}

const supplierSource = (s) => ({ type: "supplier", supplier_id: s.id || null, supplier_name: s.id ? "" : s.name.trim() });

/** A supplier from the register, or — when he is not there — his name. */
function SupplierFields({ value, onChange, suppliers, testId }) {
  const { t } = useTranslation();
  return (
    <div className="space-y-2">
      <select value={value.id} onChange={(e) => onChange({ ...value, id: e.target.value })} className={FIELD} aria-label={t("wp05.decide.supplier")} data-testid={testId}>
        <option value="">{t("wp05.decide.supplier")}</option>
        {suppliers.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
      </select>
      {!value.id && <Input value={value.name} onChange={(e) => onChange({ ...value, name: e.target.value })} placeholder={t("wp06.office.supplier_name")}
        aria-label={t("wp06.office.supplier_name")} className="h-11" data-testid={`${testId}-name`} />}
    </div>
  );
}

/** Approve or refuse a waiting request. Every line must point at a nomenclature article: the
 * canonical warehouse takes no free text (FLOW-032). */
function Decide({ req, lists, busy, act, errorFor }) {
  const { t } = useTranslation();
  const [kind, setKind] = useState("warehouse");
  const [warehouse, setWarehouse] = useState("");
  const [supplier, setSupplier] = useState({ id: "", name: "" });
  const [mode, setMode] = useState("pool");
  const [driver, setDriver] = useState("");
  const [items, setItems] = useState({});
  const [refusing, setRefusing] = useState(false);
  const [reason, setReason] = useState("");
  const lines = req.lines || [];
  // one warehouse only → it is chosen already
  const wh = warehouse || (lists.warehouses.length === 1 ? lists.warehouses[0].id : "");
  const itemOf = (ln) => (items[ln.id] !== undefined ? items[ln.id] : ln.item_id || (suggestItem(lists.items, ln.material_name) || {}).item_id || "");
  const missing = lines.filter((ln) => !itemOf(ln));
  const ready = (kind === "warehouse" ? !!wh : !!(supplier.id || supplier.name.trim()))
    && (mode !== "driver" || !!driver) && !missing.length;
  const failed = errorFor("approve") || errorFor("reject");
  const badLines = failed ? refusalLines(failed.err) : [];
  const approve = () => act("approve", {
    source: kind === "warehouse" ? { type: "warehouse", warehouse_id: wh } : supplierSource(supplier),
    delivery_mode: mode, driver_id: mode === "driver" ? driver : null,
    items: Object.fromEntries(lines.map((ln) => [ln.id, itemOf(ln)])),
  });
  return (
    <Card testId="decide">
      <fieldset className="mb-4">
        <legend className="mb-2 text-sm font-semibold text-foreground">{t("wp06.office.items")}</legend>
        <ul className="space-y-3">
          {lines.map((ln) => (
            <li key={ln.id}>
              <p className="mb-1 break-words text-sm text-foreground">{ln.material_name} · {fmtQty(ln.qty_requested)} {ln.unit}</p>
              <ItemPick line={ln} value={itemOf(ln)} items={lists.items} bad={badLines.includes(ln.id)}
                onChange={(id) => setItems((m) => ({ ...m, [ln.id]: id }))} />
            </li>
          ))}
        </ul>
      </fieldset>

      <fieldset className="mb-4 space-y-2">
        <legend className="mb-2 text-sm font-semibold text-foreground">{t("wp05.decide.source")}</legend>
        <Choice value={kind} onChange={setKind} name="source" options={[
          ["warehouse", t("wp05.decide.source_warehouse")], ["supplier", t("wp05.decide.source_supplier")]]} />
        {kind === "warehouse" ? (
          <select value={wh} onChange={(e) => setWarehouse(e.target.value)} className={FIELD} aria-label={t("wp05.decide.warehouse")} data-testid="decide-warehouse">
            <option value="">{t("wp05.decide.warehouse")}</option>
            {lists.warehouses.map((w) => <option key={w.id} value={w.id}>{w.name || w.id}</option>)}
          </select>
        ) : <SupplierFields value={supplier} onChange={setSupplier} suppliers={lists.suppliers} testId="decide-supplier" />}
      </fieldset>

      <fieldset className="mb-4 space-y-2">
        <legend className="mb-2 text-sm font-semibold text-foreground">{t("wp05.decide.who")}</legend>
        <Choice value={mode} onChange={setMode} name="mode" options={[
          ["pool", t("wp05.decide.mode_pool")], ["driver", t("wp05.decide.mode_driver")], ["technician_self", t("wp05.decide.mode_self")]]} />
        {mode === "driver" && (
          <select value={driver} onChange={(e) => setDriver(e.target.value)} className={FIELD} aria-label={t("wp05.decide.driver")} data-testid="decide-driver">
            <option value="">{t("wp05.decide.driver")}</option>
            {lists.drivers.map((d) => <option key={d.id} value={d.id}>{personName(d)}</option>)}
          </select>
        )}
      </fieldset>

      {failed && <Notice tone="bad" testId="decide-error">{failed.text}</Notice>}
      {!refusing ? (
        <div className="grid gap-2 sm:grid-cols-2">
          <BigButton icon={Check} busy={busy === "approve"} disabled={!ready || !!busy} onClick={approve} data-testid="approve">{t("wp05.decide.approve")}</BigButton>
          <BigButton tone="plain" icon={X} disabled={!!busy} onClick={() => setRefusing(true)} data-testid="refuse">{t("wp05.decide.reject")}</BigButton>
        </div>
      ) : (
        <div className="space-y-2">
          <Textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={2} autoFocus aria-label={t("wp05.decide.reason")}
            placeholder={t("wp05.decide.reason_hint")} data-testid="refuse-reason" />
          <div className="grid gap-2 sm:grid-cols-2">
            <BigButton icon={X} busy={busy === "reject"} disabled={!reason.trim() || !!busy} onClick={() => act("reject", { reason: reason.trim() })} data-testid="refuse-send">{t("wp05.decide.reject")}</BigButton>
            <BigButton tone="plain" disabled={!!busy} onClick={() => setRefusing(false)}>{t("wp06.back")}</BigButton>
          </div>
        </div>
      )}
    </Card>
  );
}

function Choice({ value, onChange, options, name }) {
  return (
    <div className="flex flex-wrap gap-2">
      {options.map(([v, label]) => (
        <button key={v} type="button" aria-pressed={value === v} onClick={() => onChange(v)} data-testid={`${name}-${v}`}
          className={`min-h-[44px] rounded-lg border px-3 text-sm font-medium ${value === v ? "border-primary bg-primary/15 text-primary" : "border-border bg-card text-foreground"}`}>{label}</button>
      ))}
    </div>
  );
}

/** The nomenclature article of a line: found by name among the articles in stock and the ones
 * of earlier requests; one that is in neither is given by its code. */
function ItemPick({ line, value, items, onChange, bad }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState(line.material_name || "");
  const [code, setCode] = useState("");
  const chosen = items.find((i) => i.item_id === value);
  useEffect(() => { if (bad) setOpen(true); }, [bad]);
  if (value && !open) {
    return (
      <div className="flex items-center gap-2 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-sm" data-testid={`item-${line.id}`} data-item={value}>
        <Check className="h-4 w-4 shrink-0 text-emerald-300" />
        <span className="min-w-0 flex-1 break-words text-foreground">{(chosen && chosen.name) || value}</span>
        <button type="button" onClick={() => setOpen(true)} className="min-h-[36px] shrink-0 text-xs text-primary underline" data-testid={`item-change-${line.id}`}>{t("wp06.office.change")}</button>
      </div>
    );
  }
  const found = matchItems(items, text);
  const pick = (id) => { onChange(id); setOpen(false); };
  return (
    <div className={`space-y-2 rounded-lg border p-2 ${bad ? "border-red-500/60" : "border-border"}`} data-testid={`item-pick-${line.id}`}>
      <Input value={text} onChange={(e) => setText(e.target.value)} aria-label={t("wp06.office.find_item")} placeholder={t("wp06.office.find_item")}
        className="h-11" data-testid={`item-search-${line.id}`} />
      {found.length > 0 ? (
        <ul className="space-y-1">
          {found.map((i) => (
            <li key={i.item_id}>
              <button type="button" onClick={() => pick(i.item_id)} data-testid={`item-option-${line.id}-${i.item_id}`}
                className="min-h-[40px] w-full break-words rounded-md px-2 text-left text-sm text-foreground hover:bg-accent">{i.name}{i.unit ? ` · ${i.unit}` : ""}</button>
            </li>
          ))}
        </ul>
      ) : <p className="px-1 text-xs text-amber-300" data-testid={`item-none-${line.id}`}>{t("wp06.office.no_item")}</p>}
      <div className="flex gap-2">
        <Input value={code} onChange={(e) => setCode(e.target.value)} placeholder={t("wp06.office.item_code")} aria-label={t("wp06.office.item_code")}
          className="h-11" data-testid={`item-code-${line.id}`} />
        <button type="button" disabled={!code.trim()} onClick={() => pick(code.trim())} data-testid={`item-code-ok-${line.id}`}
          className="min-h-[44px] rounded-lg border border-border px-3 text-sm disabled:opacity-50">{t("wp06.office.use")}</button>
      </div>
    </div>
  );
}
