/**
 * Е1 „График“ (Р170, FLOW-027) — the project schedule as a Gantt chart.
 *
 * Left: task / type / hours / crew / start / finish. Right: bars by days or weeks, arrows for
 * the links, the critical path in red, weekends and Bulgarian holidays shaded. The manager
 * (``can_edit`` from the server) drags a bar to move it and its right edge to stretch it;
 * every change goes to the server, which recalculates the whole plan (CPM) and answers with
 * the new dates. Everyone else only reads. No chart library — plain SVG.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { toast } from "sonner";
import { ArrowLeft, CalendarDays, Flag, Layers, RefreshCw, Save, Shuffle, Wand2, X } from "lucide-react";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { newIdempotencyKey } from "@/lib/idempotency";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  MONTHS_BG, addDays, apiMessage, arrowPath, barGeometry, buildTimeline, dateAtX, formatBG,
  holidaySetOf, workdaysBetween, xOf,
} from "@/lib/scheduleGantt";

const ROW = 34;
const HEADER = 46;
const ZOOM = { days: 28, weeks: 10 };
const CATALOG_EDIT_ROLES = ["Owner", "Admin"];

const NORM_LABEL = {
  offer: "норма от офертата",
  worker_rate: "труд € ÷ ставката на назначените",
  company_rate: "труд € ÷ средната ставка за фирмата",
  missing: "няма норма — 1 ден: редът няма часове, а няма ставка или цена на труда",
};

// Р176: where the rate of a task comes from (visible to everyone; the €/h only with the finance right)
const BASIS_LABEL = { assigned: "ставка на назначените", company: "средна за фирмата" };

/** „ставка на назначените · 18 €/ч“ — the amount only when the server sent it (finance). */
export function rateText(task) {
  const basis = BASIS_LABEL[task.norm_basis];
  if (!basis) return "";
  return task.rate_eur_h != null ? `${basis} · ${task.rate_eur_h} €/ч` : basis;
}

export function assigneeNames(task) {
  return (task.assignees || []).map((a) => a.name).join(", ");
}

const QTY_LABEL = {
  missing: "няма количество в офертата — 1 ден",
  invalid: "невалидно количество в офертата — 1 ден",
};

/** A bar without real hours: no norm, or an empty / invalid quantity on the offer line. */
export function lacksHours(task) {
  return task.norm_source === "missing" || task.qty_status === "missing" || task.qty_status === "invalid";
}

function typeName(types, id) {
  return types.find((t) => t.id === id)?.name || "—";
}

// ═══════════════════════════════════════════════════════════════════ Gantt (SVG)
export function GanttChart({ tasks, holidays, zoom, canEdit, onMove, onStretch, onSelect, selectedId }) {
  const dayWidth = ZOOM[zoom] || ZOOM.days;
  const { origin, days } = useMemo(() => buildTimeline(tasks, holidays), [tasks, holidays]);
  const [drag, setDrag] = useState(null);
  const dragRef = useRef(null);
  dragRef.current = drag;

  useEffect(() => {
    if (!drag) return undefined;
    const move = (e) => setDrag((d) => (d ? { ...d, dx: e.clientX - d.startX } : d));
    const up = () => {
      const d = dragRef.current;
      setDrag(null);
      if (!d) return;
      const steps = Math.round(d.dx / dayWidth);
      if (steps === 0) {
        onSelect(d.task.id);
        return;
      }
      if (d.mode === "move") {
        onMove(d.task, addDays(d.task.current_start, steps));
      } else {
        const g = barGeometry(d.task, origin, dayWidth);
        onStretch(d.task, dateAtX(g.x + g.w + steps * dayWidth - 1, origin, dayWidth));
      }
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    return () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
  }, [drag, dayWidth, onMove, onStretch, onSelect, origin]);

  if (!origin) return null;
  const width = days.length * dayWidth;
  const height = HEADER + tasks.length * ROW;
  const geo = {};
  tasks.forEach((t, i) => {
    if (!t.current_start) return;
    geo[t.id] = { ...barGeometry(t, origin, dayWidth), y: HEADER + i * ROW };
  });
  const critical = new Set(tasks.filter((t) => t.critical).map((t) => t.id));
  const today = new Date().toISOString().slice(0, 10);
  const todayX = days.length && today >= days[0].iso && today <= days[days.length - 1].iso
    ? xOf(today, origin, dayWidth) + dayWidth / 2 : null;

  const startDrag = (e, task, mode) => {
    if (!canEdit) {
      onSelect(task.id);
      return;
    }
    e.preventDefault();
    e.stopPropagation();
    setDrag({ task, mode, startX: e.clientX, dx: 0 });
  };

  return (
    <svg width={width} height={height} data-testid="gantt-svg" className="select-none block">
      <defs>
        <marker id="gantt-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">
          <path d="M0,0 L8,4 L0,8 z" fill="#94a3b8" />
        </marker>
        <marker id="gantt-arrow-crit" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">
          <path d="M0,0 L8,4 L0,8 z" fill="#ef4444" />
        </marker>
        <pattern id="gantt-missing" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <rect width="3" height="6" fill="rgba(245,158,11,0.55)" />
        </pattern>
      </defs>
      {/* non-working days */}
      {days.map((d, i) => (d.weekend || d.holiday) && (
        <rect key={`nw-${d.iso}`} x={i * dayWidth} y={HEADER} width={dayWidth} height={height - HEADER}
          fill={d.holiday ? "rgba(239,68,68,0.10)" : "rgba(148,163,184,0.08)"}>
          {d.holiday && <title>{`${formatBG(d.iso)} — ${d.holiday}`}</title>}
        </rect>
      ))}
      {/* header: months, then days or weeks */}
      {days.map((d, i) => (d.monthStart || i === 0) && (
        <text key={`m-${d.iso}`} x={i * dayWidth + 3} y={14} fontSize="11" fill="#cbd5e1">
          {`${MONTHS_BG[Number(d.iso.slice(5, 7)) - 1]} ${d.iso.slice(0, 4)}`}
        </text>
      ))}
      {days.map((d, i) => {
        if (zoom === "days") {
          return (
            <text key={`d-${d.iso}`} x={i * dayWidth + dayWidth / 2} y={36} fontSize="10" textAnchor="middle"
              fill={d.holiday ? "#f87171" : d.weekend ? "#64748b" : "#cbd5e1"}>{d.label}</text>
          );
        }
        return d.weekStart ? (
          <text key={`w-${d.iso}`} x={i * dayWidth + 2} y={36} fontSize="10" fill="#cbd5e1">
            {`${d.iso.slice(8, 10)}.${d.iso.slice(5, 7)}`}
          </text>
        ) : null;
      })}
      {days.map((d, i) => d.weekStart && (
        <line key={`wl-${d.iso}`} x1={i * dayWidth} x2={i * dayWidth} y1={20} y2={height} stroke="rgba(148,163,184,0.18)" />
      ))}
      <line x1={0} x2={width} y1={HEADER - 0.5} y2={HEADER - 0.5} stroke="rgba(148,163,184,0.35)" />
      {/* rows */}
      {tasks.map((t, i) => (
        <rect key={`row-${t.id}`} x={0} y={HEADER + i * ROW} width={width} height={ROW}
          fill={t.id === selectedId ? "rgba(59,130,246,0.10)" : "transparent"} />
      ))}
      {/* links */}
      {tasks.map((t) => (t.predecessors || []).map((dep) => {
        const p = geo[dep.predecessor_id];
        const s = geo[t.id];
        if (!p || !s) return null;
        const crit = critical.has(dep.predecessor_id) && critical.has(t.id);
        return (
          <path key={`a-${dep.predecessor_id}-${t.id}`} d={arrowPath(p, s, dep, ROW)} fill="none"
            stroke={crit ? "#ef4444" : "#94a3b8"} strokeWidth={crit ? 1.6 : 1}
            markerEnd={`url(#${crit ? "gantt-arrow-crit" : "gantt-arrow"})`} data-testid="gantt-link" />
        );
      }))}
      {/* bars */}
      {tasks.map((t) => {
        const g = geo[t.id];
        if (!g) return null;
        const d = drag && drag.task.id === t.id ? drag : null;
        const dx = d ? Math.round(d.dx / dayWidth) * dayWidth : 0;
        const x = d && d.mode === "move" ? g.x + dx : g.x;
        const w = d && d.mode === "stretch" ? Math.max(dayWidth, g.w + dx) : g.w;
        const fill = t.critical ? "#ef4444" : "#3b82f6";
        return (
          <g key={`b-${t.id}`} data-testid={`gantt-bar-${t.id}`} data-critical={t.critical ? "1" : "0"}>
            <rect x={x} y={g.y + 7} width={w} height={ROW - 14} rx={4} fill={fill} opacity={d ? 0.7 : 0.9}
              style={{ cursor: canEdit ? "grab" : "pointer" }}
              onPointerDown={(e) => startDrag(e, t, "move")}>
              <title>{`${t.line?.activity_name || ""}\n${formatBG(t.current_start)} – ${formatBG(t.current_finish)} · ${t.duration_days} р.д.${t.critical ? " · критичен път" : ` · резерв ${t.total_float_days} р.д.`}${assigneeNames(t) ? `\nХора: ${assigneeNames(t)}` : ""}${rateText(t) ? `\n${rateText(t)}` : ""}`}</title>
            </rect>
            {lacksHours(t) && (
              <rect x={x} y={g.y + 7} width={w} height={ROW - 14} rx={4} fill="url(#gantt-missing)" pointerEvents="none" />
            )}
            {canEdit && (
              <rect x={x + w - 6} y={g.y + 7} width={6} height={ROW - 14} fill="rgba(255,255,255,0.35)"
                style={{ cursor: "ew-resize" }} onPointerDown={(e) => startDrag(e, t, "stretch")}
                data-testid={`gantt-stretch-${t.id}`} />
            )}
          </g>
        );
      })}
      {todayX !== null && (
        <line x1={todayX} x2={todayX} y1={20} y2={height} stroke="#f59e0b" strokeDasharray="3 3" />
      )}
    </svg>
  );
}

// ═══════════════════════════════════════════════════════════════════ task editor
/** Р176: pick one or more people for a task (active users of the company, from the server). */
export function PeoplePicker({ people, value, onChange, disabled }) {
  const [q, setQ] = useState("");
  const chosen = new Set(value);
  const shown = people.filter((p) => !q || p.name.toLowerCase().includes(q.toLowerCase()));
  const toggle = (id) => onChange(chosen.has(id) ? value.filter((x) => x !== id) : [...value, id]);
  return (
    <div className="space-y-1" data-testid="people-picker">
      <Input className="h-7 text-xs" placeholder="Търси човек" value={q} disabled={disabled}
        onChange={(e) => setQ(e.target.value)} />
      <div className="max-h-32 overflow-auto rounded-md border border-border p-1">
        {shown.map((p) => (
          <label key={p.id} className="flex items-center gap-2 px-1 py-0.5 text-xs">
            <input type="checkbox" disabled={disabled} checked={chosen.has(p.id)}
              onChange={() => toggle(p.id)} data-testid={`person-${p.id}`} />
            <span className="truncate">{p.name}</span>
          </label>
        ))}
        {!shown.length && <div className="px-1 text-xs text-muted-foreground">Няма хора</div>}
      </div>
    </div>
  );
}

function TaskEditor({ task, tasks, types, people, canEdit, onSave, onClose, busy }) {
  const [form, setForm] = useState(null);
  useEffect(() => {
    setForm({
      assignee_ids: [...(task.assignee_ids || [])],
      work_type_id: task.work_type_id,
      crew_size: task.crew_size,
      zone: task.zone || "",
      pinned_start: task.pinned_start || "",
      duration_days: task.duration_source === "manual" ? task.duration_days : "",
      predecessors: (task.predecessors || []).map((d) => ({ ...d })),
    });
  }, [task]);
  if (!form) return null;
  const others = tasks.filter((t) => t.id !== task.id && t.active !== false);
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));
  const setDep = (i, k, v) => setForm((f) => ({
    ...f, predecessors: f.predecessors.map((d, j) => (j === i ? { ...d, [k]: v } : d)),
  }));

  const save = () => {
    const body = {};
    if (form.work_type_id !== task.work_type_id) body.work_type_id = form.work_type_id;
    const assigned = form.assignee_ids;
    if (JSON.stringify(assigned) !== JSON.stringify(task.assignee_ids || [])) body.assignee_ids = assigned;
    // with people assigned the crew IS their number (the server refuses crew_size then)
    if (!assigned.length && Number(form.crew_size) !== task.crew_size) body.crew_size = Number(form.crew_size);
    if ((form.zone || null) !== (task.zone || null)) body.zone = form.zone || null;
    if ((form.pinned_start || null) !== (task.pinned_start || null)) body.pinned_start = form.pinned_start || null;
    const dur = form.duration_days === "" ? null : Number(form.duration_days);
    const curDur = task.duration_source === "manual" ? task.duration_days : null;
    if (dur !== curDur) body.duration_days = dur;
    const deps = form.predecessors.filter((d) => d.predecessor_id).map((d) => ({
      predecessor_id: d.predecessor_id,
      type: d.type || "FS",
      lag_days: Number(d.lag_days || 0),
      overlap_percent: d.overlap_percent === "" || d.overlap_percent == null ? null : Number(d.overlap_percent),
    }));
    if (JSON.stringify(deps) !== JSON.stringify((task.predecessors || []).map((d) => ({
      predecessor_id: d.predecessor_id, type: d.type || "FS", lag_days: Number(d.lag_days || 0),
      overlap_percent: d.overlap_percent ?? null,
    })))) body.predecessors = deps;
    if (!Object.keys(body).length) {
      toast.info("Няма промяна");
      return;
    }
    onSave(task, body);
  };

  const field = "h-8 text-xs";
  return (
    <div className="rounded-lg border border-border bg-card p-4 space-y-3" data-testid="task-editor">
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="text-sm font-semibold">{task.line?.activity_name || "—"}</div>
          <div className="text-xs text-muted-foreground">
            {task.line?.offer_no} · {task.line?.qty} {task.line?.unit} · {task.planned_hours ?? "—"} ч ·{" "}
            {QTY_LABEL[task.qty_status] || NORM_LABEL[task.norm_source] || ""}
            {rateText(task) && <span data-testid="editor-rate"> · {rateText(task)}</span>}
          </div>
          {assigneeNames(task) && (
            <div className="text-xs text-muted-foreground" data-testid="editor-assignees">Хора: {assigneeNames(task)}</div>
          )}
        </div>
        <Button variant="ghost" size="sm" onClick={onClose} aria-label="Затвори"><X className="w-4 h-4" /></Button>
      </div>
      <div className="grid grid-cols-2 md:grid-cols-5 gap-2 text-xs">
        <label className="space-y-1">
          <span className="text-muted-foreground">Тип работа</span>
          <select className="w-full h-8 rounded-md border border-border bg-background px-2" disabled={!canEdit}
            value={form.work_type_id || ""} onChange={(e) => set("work_type_id", e.target.value)} data-testid="editor-type">
            {types.filter((t) => t.is_active !== false || t.id === task.work_type_id).map((t) => (
              <option key={t.id} value={t.id}>{t.name}</option>
            ))}
          </select>
        </label>
        <label className="space-y-1">
          <span className="text-muted-foreground">Брой хора{form.assignee_ids.length ? " (= назначените)" : ""}</span>
          <Input className={field} type="number" min={1} max={200} disabled={!canEdit || form.assignee_ids.length > 0}
            value={form.assignee_ids.length || form.crew_size}
            onChange={(e) => set("crew_size", e.target.value)} data-testid="editor-crew" />
        </label>
        <label className="space-y-1">
          <span className="text-muted-foreground">Зона</span>
          <Input className={field} disabled={!canEdit} value={form.zone} placeholder="напр. Ет. 1"
            onChange={(e) => set("zone", e.target.value)} />
        </label>
        <label className="space-y-1">
          <span className="text-muted-foreground">Начало не по-рано от</span>
          <Input className={field} type="date" disabled={!canEdit} value={form.pinned_start}
            onChange={(e) => set("pinned_start", e.target.value)} />
        </label>
        <label className="space-y-1">
          <span className="text-muted-foreground">Продължителност (р.д.)</span>
          <Input className={field} type="number" min={1} disabled={!canEdit} value={form.duration_days}
            placeholder={`изчислена: ${task.computed_duration_days ?? task.duration_days}`}
            onChange={(e) => set("duration_days", e.target.value)} />
        </label>
      </div>
      {canEdit && people && (
        <div className="space-y-1 text-xs max-w-md">
          <div className="text-muted-foreground">
            Хора — ставката е на назначените; без назначени — средната за фирмата
          </div>
          <PeoplePicker people={people} value={form.assignee_ids} disabled={busy}
            onChange={(ids) => set("assignee_ids", ids)} />
        </div>
      )}
      <div className="space-y-2">
        <div className="text-xs text-muted-foreground">
          Зависимости {task.deps_source === "auto" ? "(автоматични по поредността на типовете)" : "(ръчни)"}
        </div>
        {form.predecessors.map((d, i) => (
          <div key={i} className="flex flex-wrap items-center gap-2 text-xs">
            <select className="h-8 rounded-md border border-border bg-background px-2 max-w-[18rem]" disabled={!canEdit}
              value={d.predecessor_id} onChange={(e) => setDep(i, "predecessor_id", e.target.value)}>
              <option value="">— изберете —</option>
              {others.map((t) => <option key={t.id} value={t.id}>{t.line?.activity_name || t.id}</option>)}
            </select>
            <select className="h-8 rounded-md border border-border bg-background px-2" disabled={!canEdit}
              value={d.type || "FS"} onChange={(e) => setDep(i, "type", e.target.value)}>
              <option value="FS">FS — след края</option>
              <option value="SS">SS — заедно с началото</option>
            </select>
            <Input className="h-8 w-24 text-xs" type="number" disabled={!canEdit} value={d.lag_days ?? 0}
              title="отместване в работни дни (отрицателно = застъпване)" onChange={(e) => setDep(i, "lag_days", e.target.value)} />
            <span className="text-muted-foreground">р.д.</span>
            <Input className="h-8 w-20 text-xs" type="number" min={0} max={100} disabled={!canEdit}
              value={d.overlap_percent ?? ""} placeholder="%" title="застъпване в % от предходната"
              onChange={(e) => setDep(i, "overlap_percent", e.target.value)} />
            <span className="text-muted-foreground">% застъпване</span>
            {canEdit && (
              <Button variant="ghost" size="sm" onClick={() => setForm((f) => ({
                ...f, predecessors: f.predecessors.filter((_, j) => j !== i),
              }))}><X className="w-3 h-3" /></Button>
            )}
          </div>
        ))}
        {canEdit && (
          <Button variant="outline" size="sm" className="text-xs" onClick={() => setForm((f) => ({
            ...f, predecessors: [...f.predecessors, { predecessor_id: "", type: "FS", lag_days: 0, overlap_percent: null }],
          }))}>+ Зависимост</Button>
        )}
      </div>
      {canEdit && (
        <div className="flex justify-end">
          <Button size="sm" onClick={save} disabled={busy} data-testid="editor-save"><Save className="w-4 h-4 mr-1" />Запиши</Button>
        </div>
      )}
    </div>
  );
}

// ═══════════════════════════════════════════════════════════════════ work types
function WorkTypesPanel({ types, seeded, canEdit, onSave, onCreate, onClose, busy }) {
  const [rows, setRows] = useState([]);
  const [fresh, setFresh] = useState({ name: "", sequence_rank: 50 });
  useEffect(() => {
    setRows(types.map((t) => ({ ...t, _ov: t.default_overlap?.value ?? 0, _kind: t.default_overlap?.kind || "percent" })));
  }, [types]);
  const set = (id, k, v) => setRows((rs) => rs.map((r) => (r.id === id ? { ...r, [k]: v } : r)));
  const save = (r) => {
    const orig = types.find((t) => t.id === r.id) || {};
    const body = {};
    if (r.name !== orig.name) body.name = r.name;
    if (Number(r.sequence_rank) !== orig.sequence_rank) body.sequence_rank = Number(r.sequence_rank);
    if (r._kind !== orig.default_overlap?.kind || Number(r._ov) !== Number(orig.default_overlap?.value)) {
      body.default_overlap = { kind: r._kind, value: Number(r._ov) };
    }
    if (r.auto_link !== orig.auto_link) body.auto_link = r.auto_link;
    if (r.is_active !== orig.is_active) body.is_active = r.is_active;
    if (!Object.keys(body).length) {
      toast.info("Няма промяна");
      return;
    }
    onSave(r.id, body);
  };
  const cell = "h-7 text-xs";
  return (
    <div className="rounded-lg border border-border bg-card p-4 space-y-3" data-testid="work-types-panel">
      <div className="flex items-center justify-between">
        <div>
          <div className="text-sm font-semibold">Типове работа</div>
          <div className="text-xs text-muted-foreground">
            Поредност (по-малкото е по-рано) и застъпване с предходния. Ставката за нормата е на назначените хора или средната за фирмата (профилите на служителите).
            {!seeded && " Каталогът още е по подразбиране — записва се при първата промяна."}
            {canEdit ? " Промените влизат в графика при „Обнови от офертите“ или „Подреди автоматично“." : " Само собственик/админ променя каталога."}
          </div>
        </div>
        <Button variant="ghost" size="sm" onClick={onClose} aria-label="Затвори"><X className="w-4 h-4" /></Button>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="text-muted-foreground">
            <tr className="text-left">
              <th className="py-1 pr-2">Тип</th><th className="pr-2">Поредност</th><th className="pr-2">Застъпване</th>
<th className="pr-2">Във веригата</th><th className="pr-2">Активен</th><th />
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className="border-t border-border/50">
                <td className="py-1 pr-2"><Input className={cell} disabled={!canEdit} value={r.name} onChange={(e) => set(r.id, "name", e.target.value)} /></td>
                <td className="pr-2 w-20"><Input className={cell} type="number" disabled={!canEdit} value={r.sequence_rank} onChange={(e) => set(r.id, "sequence_rank", e.target.value)} /></td>
                <td className="pr-2 whitespace-nowrap">
                  <Input className={`${cell} w-16 inline-block`} type="number" min={0} disabled={!canEdit} value={r._ov} onChange={(e) => set(r.id, "_ov", e.target.value)} />
                  <select className="h-7 ml-1 rounded-md border border-border bg-background px-1" disabled={!canEdit} value={r._kind} onChange={(e) => set(r.id, "_kind", e.target.value)}>
                    <option value="percent">%</option><option value="days">дни</option>
                  </select>
                </td>
                <td className="pr-2 text-center"><input type="checkbox" disabled={!canEdit} checked={!!r.auto_link} onChange={(e) => set(r.id, "auto_link", e.target.checked)} /></td>
                <td className="pr-2 text-center"><input type="checkbox" disabled={!canEdit} checked={r.is_active !== false} onChange={(e) => set(r.id, "is_active", e.target.checked)} /></td>
                <td>{canEdit && <Button size="sm" variant="outline" className="h-7 text-xs" disabled={busy} onClick={() => save(r)}>Запиши</Button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {canEdit && (
        <div className="flex items-center gap-2 text-xs">
          <Input className="h-8 text-xs max-w-xs" placeholder="Нов тип, напр. Арматура" value={fresh.name} onChange={(e) => setFresh((f) => ({ ...f, name: e.target.value }))} />
          <Input className="h-8 text-xs w-24" type="number" value={fresh.sequence_rank} onChange={(e) => setFresh((f) => ({ ...f, sequence_rank: e.target.value }))} />
          <Button size="sm" variant="outline" className="text-xs" disabled={busy || !fresh.name.trim()}
            onClick={() => onCreate({ name: fresh.name.trim(), sequence_rank: Number(fresh.sequence_rank) })}>+ Добави</Button>
        </div>
      )}
    </div>
  );
}

// ═══════════════════════════════════════════════════════════════════ page
export default function ProjectSchedulePage() {
  const { projectId } = useParams();
  const navigate = useNavigate();
  const { user } = useAuth();
  const [data, setData] = useState(null);
  const [project, setProject] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [zoom, setZoom] = useState("days");
  const [selectedId, setSelectedId] = useState(null);
  const [showTypes, setShowTypes] = useState(false);
  const [startDate, setStartDate] = useState("");
  const [baselineReason, setBaselineReason] = useState(null);

  const load = useCallback(async () => {
    try {
      const [s, p] = await Promise.all([
        API.get(`/projects/${projectId}/schedule`),
        API.get(`/projects/${projectId}`).catch(() => ({ data: null })),
      ]);
      setData(s.data);
      setProject(p.data);
      setStartDate((prev) => prev || s.data?.schedule?.project_start || new Date().toISOString().slice(0, 10));
      setError(null);
    } catch (err) {
      setError(apiMessage(err, "Графикът не може да се зареди"));
    }
  }, [projectId]);

  useEffect(() => { load(); }, [load]);

  const send = useCallback(async (method, url, body, okMsg) => {
    setBusy(true);
    try {
      const res = await API.request({ method, url, data: body, headers: { "Idempotency-Key": newIdempotencyKey() } });
      if (okMsg) toast.success(okMsg);
      await load();
      return res.data;
    } catch (err) {
      toast.error(apiMessage(err));
      if (err?.response?.status === 409) await load();
      return null;
    } finally {
      setBusy(false);
    }
  }, [load]);

  const schedule = data?.schedule;
  const canEdit = !!data?.can_edit;
  const types = data?.work_types || [];
  const holidays = data?.calendar?.holidays || [];
  const holidaySet = useMemo(() => holidaySetOf(holidays), [holidays]);
  const tasks = useMemo(() => (data?.tasks || []).filter((t) => t.active !== false), [data]);
  const inactive = (data?.tasks || []).length - tasks.length;
  const rev = schedule?.revision;
  const plan = schedule?.current_plan || {};
  const selected = tasks.find((t) => t.id === selectedId) || null;
  const latest = schedule?.latest_baseline;

  const patchTask = useCallback((task, body) => send("patch", `/projects/${projectId}/schedule/tasks/${task.id}`,
    { ...body, expected_revision: rev }, "Графикът е преизчислен"), [send, projectId, rev]);
  const onMove = useCallback((task, newStart) => patchTask(task, { pinned_start: newStart }), [patchTask]);
  const onStretch = useCallback((task, newEnd) => {
    const n = Math.max(1, workdaysBetween(task.current_start, newEnd, holidaySet));
    return patchTask(task, { duration_days: n });
  }, [patchTask, holidaySet]);

  if (error) {
    return (
      <div className="p-6 space-y-3">
        <Button variant="ghost" size="sm" onClick={() => navigate(`/projects/${projectId}`)}><ArrowLeft className="w-4 h-4 mr-1" />Обект</Button>
        <div className="text-sm text-red-400" data-testid="schedule-error">{error}</div>
      </div>
    );
  }
  if (!data) return <div className="p-6 text-sm text-muted-foreground">Зареждане…</div>;

  return (
    <div className="p-4 md:p-6 space-y-4" data-testid="project-schedule-page">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <Button variant="ghost" size="sm" onClick={() => navigate(`/projects/${projectId}`)}><ArrowLeft className="w-4 h-4" /></Button>
          <div>
            <h1 className="text-lg font-semibold flex items-center gap-2">
              <CalendarDays className="w-5 h-5" />{project?.code ? `${project.code} ` : ""}{project?.name || "Обект"} ▸ График
            </h1>
            <div className="flex flex-wrap gap-2 mt-1">
              {latest
                ? <Badge variant="outline" data-testid="baseline-badge">Базов план R{latest.version_no} · {formatBG(latest.created_at?.slice(0, 10))}</Badge>
                : <Badge variant="outline" className="text-muted-foreground">Няма базов план</Badge>}
              <Badge variant="outline" className="text-muted-foreground" title="Прогнозата идва с ежедневните промени (Е3)">Прогноза — Е3</Badge>
              {!canEdit && <Badge variant="outline" className="text-muted-foreground">Само за четене</Badge>}
            </div>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex rounded-md border border-border overflow-hidden text-xs">
            {[["days", "Дни"], ["weeks", "Седмици"]].map(([k, label]) => (
              <button key={k} type="button" onClick={() => setZoom(k)}
                className={`px-3 py-1.5 ${zoom === k ? "bg-primary text-primary-foreground" : "bg-transparent"}`}>{label}</button>
            ))}
          </div>
          <Button variant="outline" size="sm" className="text-xs" onClick={() => setShowTypes((v) => !v)} data-testid="toggle-work-types">
            <Layers className="w-4 h-4 mr-1" />Типове работа
          </Button>
          {canEdit && schedule && (
            <>
              <Button variant="outline" size="sm" className="text-xs" disabled={busy}
                onClick={() => send("post", `/projects/${projectId}/schedule/generate`, { expected_revision: rev }, "Графикът е обновен от приетите оферти")}>
                <RefreshCw className="w-4 h-4 mr-1" />Обнови от офертите
              </Button>
              <Button variant="outline" size="sm" className="text-xs" disabled={busy}
                onClick={() => {
                  if (window.confirm("Всички ръчни зависимости, начала и продължителности ще се върнат към автоматичния ред. Продължаваме?")) {
                    send("post", `/projects/${projectId}/schedule/auto-order`, { expected_revision: rev }, "Подредено по технологичната поредност");
                  }
                }}>
                <Shuffle className="w-4 h-4 mr-1" />Подреди автоматично
              </Button>
              <Button size="sm" className="text-xs" disabled={busy} onClick={() => setBaselineReason("")} data-testid="save-baseline">
                <Flag className="w-4 h-4 mr-1" />Запиши като базов план
              </Button>
            </>
          )}
        </div>
      </div>

      {baselineReason !== null && (
        <div className="rounded-lg border border-border bg-card p-4 space-y-2" data-testid="baseline-form">
          <div className="text-sm font-semibold">Запиши като базов план</div>
          <div className="text-xs text-muted-foreground">Базовият план е снимка на текущия план. Не се променя — следващият е нова версия.</div>
          <Input className="text-sm" placeholder="Причина, напр. договорен график" value={baselineReason}
            onChange={(e) => setBaselineReason(e.target.value)} data-testid="baseline-reason" />
          <div className="flex gap-2 justify-end">
            <Button variant="ghost" size="sm" onClick={() => setBaselineReason(null)}>Откажи</Button>
            <Button size="sm" disabled={busy || !baselineReason.trim()} data-testid="baseline-confirm"
              onClick={async () => {
                const ok = await send("post", `/projects/${projectId}/schedule/baselines`, { reason: baselineReason.trim(), expected_revision: rev }, "Базовият план е записан");
                if (ok) setBaselineReason(null);
              }}>Запиши</Button>
          </div>
        </div>
      )}

      {showTypes && (
        <WorkTypesPanel types={types} seeded={data.catalog_seeded} busy={busy}
          canEdit={CATALOG_EDIT_ROLES.includes(user?.role)}
          onClose={() => setShowTypes(false)}
          onSave={(id, body) => send("patch", `/schedule/work-types/${id}`, body, "Типът е записан")}
          onCreate={(body) => send("post", "/schedule/work-types", body, "Типът е добавен")} />
      )}

      {!schedule && (
        <div className="rounded-lg border border-border bg-card p-6 space-y-3" data-testid="schedule-empty">
          <div className="text-sm">Обектът още няма график.</div>
          {data.accepted_offers === 0 ? (
            <div className="text-sm text-amber-400" data-testid="no-accepted-offer">
              Няма приета оферта. Графикът се генерира само от приета оферта.
            </div>
          ) : canEdit ? (
            <div className="flex flex-wrap items-end gap-2">
              <label className="text-xs space-y-1">
                <span className="text-muted-foreground block">Начало на обекта</span>
                <Input type="date" className="h-8 text-xs" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
              </label>
              <Button size="sm" disabled={busy || !startDate} data-testid="generate-schedule"
                onClick={() => send("post", `/projects/${projectId}/schedule/generate`, { project_start: startDate }, "Графикът е генериран")}>
                <Wand2 className="w-4 h-4 mr-1" />Генерирай от приетата оферта
              </Button>
            </div>
          ) : (
            <div className="text-xs text-muted-foreground">Графикът се генерира от управителя на обекта.</div>
          )}
        </div>
      )}

      {schedule && (
        <>
          <div className="flex flex-wrap gap-4 text-xs text-muted-foreground" data-testid="plan-summary">
            <span>Начало: <b className="text-foreground">{formatBG(plan.start)}</b></span>
            <span>Край: <b className="text-foreground">{formatBG(plan.finish)}</b></span>
            <span>{plan.duration_workdays} работни дни</span>
            <span>{plan.task_count} задачи · {plan.total_planned_hours} ч</span>
            <span className="text-red-400">{plan.critical_count} на критичния път</span>
            {plan.norm_missing_count > 0 && <span className="text-amber-400">{plan.norm_missing_count} без норма (щриховани)</span>}
            {plan.qty_invalid_count > 0 && <span className="text-amber-400" data-testid="qty-invalid">{plan.qty_invalid_count} с липсващо/невалидно количество (щриховани)</span>}
            {inactive > 0 && <span>{inactive} изключени (офертата не е приета)</span>}
          </div>
          {plan.norm_missing_count > 0 && (
            <div className="flex flex-wrap items-center gap-2 rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-300" data-testid="norm-missing-banner">
              <span>
                <b>{plan.norm_missing_count} от {plan.task_count} задачи нямат норма</b> — стоят по 1 ден и са щриховани.
                Редът на офертата няма часове на единица и нормата не може да се изведе: тя е цена на труда ÷ ставка €/ч —
                на назначените хора, а без тях средната за фирмата от профилите на служителите. Няма такава ставка или редът няма цена на труда.
                {canEdit && " Назначете хора на задачата (със ставка в профила) или задайте продължителност ръчно."}
              </span>
            </div>
          )}
          <div className="flex flex-wrap gap-4 text-xs text-muted-foreground">
            {canEdit && (
              <span className="flex items-center gap-1">
                Начало на обекта:
                <Input type="date" className="h-7 text-xs w-36" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
                {startDate !== schedule.project_start && (
                  <Button size="sm" variant="outline" className="h-7 text-xs" disabled={busy}
                    onClick={() => send("patch", `/projects/${projectId}/schedule`, { project_start: startDate, expected_revision: rev }, "Началото е преместено")}>Премести</Button>
                )}
              </span>
            )}
            {data.calendar?.outside_covered_years && <span className="text-amber-400">Извън 2026–2027 празниците не са въведени — само съботи и недели</span>}
          </div>

          <div className="rounded-lg border border-border bg-card overflow-auto max-h-[72vh]" data-testid="gantt">
            <div className="flex min-w-max">
              <div className="sticky left-0 z-10 bg-card border-r border-border w-[34rem] shrink-0">
                <div className="grid grid-cols-[1fr_7rem_3.5rem_3rem_4.5rem_4.5rem] items-end text-[11px] text-muted-foreground px-2 border-b border-border"
                  style={{ height: HEADER }}>
                  <span className="pb-1">Задача</span><span className="pb-1">Тип</span><span className="pb-1 text-right">ч</span>
                  <span className="pb-1 text-right">Хора</span><span className="pb-1 text-right">Начало</span><span className="pb-1 text-right">Край</span>
                </div>
                {tasks.map((t) => (
                  <button type="button" key={t.id} onClick={() => setSelectedId(t.id)} data-testid={`task-row-${t.id}`}
                    className={`grid grid-cols-[1fr_7rem_3.5rem_3rem_4.5rem_4.5rem] items-center w-full text-left text-xs px-2 border-b border-border/40 ${t.id === selectedId ? "bg-blue-500/10" : ""}`}
                    style={{ height: ROW }}>
                    <span className={`truncate ${t.critical ? "text-red-400" : ""}`} title={t.line?.activity_name}>{t.line?.activity_name || "—"}</span>
                    <span className="truncate text-muted-foreground">{typeName(types, t.work_type_id)}</span>
                    <span className="text-right">{t.planned_hours ?? <span className="text-amber-400" title={QTY_LABEL[t.qty_status] || NORM_LABEL.missing}>{QTY_LABEL[t.qty_status] ? "к-во?" : "без норма"}</span>}</span>
                    <span className="text-right">{t.crew_size}</span>
                    <span className="text-right">{formatBG(t.current_start).slice(0, 5)}</span>
                    <span className="text-right">{formatBG(t.current_finish).slice(0, 5)}</span>
                  </button>
                ))}
              </div>
              <div>
                <GanttChart tasks={tasks} holidays={holidays} zoom={zoom} canEdit={canEdit && !busy}
                  onMove={onMove} onStretch={onStretch} onSelect={setSelectedId} selectedId={selectedId} />
              </div>
            </div>
          </div>
          <div className="text-[11px] text-muted-foreground">
            Синьо — задача, червено — критичен път, щриховано — няма норма. Сиво — съботи и недели, розово — официални празници.
            {canEdit && " Влачете лентата, за да я преместите; влачете десния ѝ край, за да я удължите. Кликнете задача за подробности."}
          </div>
          {selected && (
            <TaskEditor task={selected} tasks={tasks} types={types} people={data.people} canEdit={canEdit} busy={busy}
              onClose={() => setSelectedId(null)} onSave={patchTask} />
          )}
        </>
      )}
    </div>
  );
}
