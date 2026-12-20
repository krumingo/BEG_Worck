/**
 * Е1 „График“ (Р170, FLOW-027) — the project schedule as a Gantt chart.
 *
 * Left (Р177): № | Задача | Хора | Дни | Чов.дни | Начало | Край | Предх. | ✕ — the whole
 * name wraps and the row grows; the bar on the right stays on the same row (the rows are
 * measured and the chart follows them). Right: bars by days or weeks, arrows for the links,
 * the critical path in red, weekends and Bulgarian holidays shaded, the deadline as a red
 * dashed line. The manager (``can_edit`` from the server) edits the cells in place, drags a
 * bar to move it and its right edge to stretch it; every change is one request with the
 * revision, and the server recalculates the whole plan (CPM). Everyone else only reads. No
 * chart library — plain SVG.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { toast } from "sonner";
import {
  ArrowLeft, CalendarDays, Columns3, Flag, Layers, Maximize2, Minimize2, PanelLeftClose, PanelLeftOpen, Plus,
  RefreshCw, RotateCcw, Save, Shuffle, Wand2, X,
} from "lucide-react";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { newIdempotencyKey } from "@/lib/idempotency";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  MONTHS_BG, addDays, apiMessage, arrowPath, barGeometry, buildTimeline, dateAtX, deadlineX,
  formatBG, formatPredecessors, holidaySetOf, parsePredecessors, workdaysBetween, xOf,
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

/** The name of a task: the offer line's, or — for a task added by hand — its own (Р177). */
export function taskName(task) {
  return task?.line?.activity_name || task?.name || "—";
}

const isManual = (task) => task?.source?.kind === "manual";

function typeName(types, id) {
  return types.find((t) => t.id === id)?.name || "—";
}

/** dd.mm */
const shortBG = (iso) => formatBG(iso).slice(0, 5);

// ═══════════════════════════════════════════════════════════════════ Gantt (SVG)
/** The top and height of each row: measured heights (a wrapped name makes a row taller), ROW at least. */
export function rowLayout(heights, count) {
  const rows = [];
  let top = HEADER;
  for (let i = 0; i < count; i += 1) {
    const h = Math.max(ROW, Math.round((heights && heights[i]) || 0));
    rows.push({ top, h });
    top += h;
  }
  return { rows, height: top };
}

export function GanttChart({ tasks, holidays, zoom, canEdit, onMove, onStretch, onSelect, selectedId,
  rowHeights, deadline }) {
  const dayWidth = ZOOM[zoom] || ZOOM.days;
  const { origin, days } = useMemo(() => buildTimeline(tasks, holidays, 7, undefined, deadline ? [deadline] : []),
    [tasks, holidays, deadline]);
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
  const { rows, height } = rowLayout(rowHeights, tasks.length);
  const geo = {};
  tasks.forEach((t, i) => {
    if (!t.current_start) return;
    // the bar sits in the middle of its (maybe taller) row; ``y`` is a ROW-high slot
    geo[t.id] = { ...barGeometry(t, origin, dayWidth), y: rows[i].top + (rows[i].h - ROW) / 2 };
  });
  const deadlineLeft = deadline ? deadlineX(deadline, origin, dayWidth) : null;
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
        <rect key={`row-${t.id}`} x={0} y={rows[i].top} width={width} height={rows[i].h}
          fill={t.id === selectedId ? "rgba(59,130,246,0.10)" : "transparent"}
          stroke="rgba(148,163,184,0.10)" data-testid={`gantt-row-${t.id}`} />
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
          <g key={`b-${t.id}`} data-testid={`gantt-bar-${t.id}`} data-critical={t.critical ? "1" : "0"} data-y={g.y}>
            <rect x={x} y={g.y + 7} width={w} height={ROW - 14} rx={4} fill={fill} opacity={d ? 0.7 : 0.9}
              style={{ cursor: canEdit ? "grab" : "pointer" }}
              onPointerDown={(e) => startDrag(e, t, "move")}>
              <title>{`${taskName(t)}\n${formatBG(t.current_start)} – ${formatBG(t.current_finish)} · ${t.duration_days} р.д.${t.critical ? " · критичен път" : ` · резерв ${t.total_float_days} р.д.`}${assigneeNames(t) ? `\nХора: ${assigneeNames(t)}` : ""}${rateText(t) ? `\n${rateText(t)}` : ""}`}</title>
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
      {deadlineLeft !== null && (
        <g data-testid="deadline-line" data-x={deadlineLeft}>
          <line x1={deadlineLeft} x2={deadlineLeft} y1={18} y2={height} stroke="#ef4444" strokeWidth={1.5}
            strokeDasharray="5 4" />
          <text x={deadlineLeft + 3} y={27} fontSize="10" fill="#f87171">{`Краен срок ${shortBG(deadline)}`}</text>
        </g>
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
          <div className="text-sm font-semibold">{task.row_no ? `№${task.row_no} ` : ""}{taskName(task)}</div>
          <div className="text-xs text-muted-foreground">
            {isManual(task) ? "ръчна задача (извън офертата)" : <>
              {task.line?.offer_no} · {task.line?.qty} {task.line?.unit} · {task.planned_hours ?? "—"} ч ·{" "}
              {QTY_LABEL[task.qty_status] || NORM_LABEL[task.norm_source] || ""}</>}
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
              {others.map((t) => <option key={t.id} value={t.id}>{t.row_no ? `№${t.row_no} ` : ""}{taskName(t)}</option>)}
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

// ═══════════════════════════════════════════════════════════ table, edited in place (Р177)
/**
 * One cell that turns into an input on click (only when ``canEdit``). Enter or leaving the
 * field saves; Esc cancels. A date opens the calendar at once (``showPicker``) and saves as
 * soon as a whole date is chosen. ``onCommit(text)`` may answer an error text: it is shown
 * under the cell, the field stays open and nothing is sent.
 */
export function EditCell({ value, display, type = "text", canEdit, onCommit, testid, className = "",
  entered = false, title, inputMode }) {
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState(null);
  const ref = useRef(null);
  const done = useRef(false);

  useEffect(() => {
    if (!editing || !ref.current) return;
    ref.current.focus();
    if (type === "date") {
      try { ref.current.showPicker?.(); } catch (e) { /* the browser opens it on its own */ }
    } else if (ref.current.select) {
      ref.current.select();
    }
  }, [editing, type]);

  const shown = display ?? (value === null || value === undefined || value === "" ? "—" : String(value));
  const tone = entered ? "text-sky-400 font-semibold" : "";
  if (!editing) {
    return (
      <span data-cell-edit={canEdit ? "1" : undefined}
        className={`${className} ${tone} ${canEdit ? "cursor-text rounded hover:bg-muted/40" : ""}`}
        title={title} data-testid={testid} data-entered={entered ? "1" : "0"}
        onClick={canEdit ? (e) => { e.stopPropagation(); done.current = false; setError(null); setEditing(true); } : undefined}>
        {shown}
      </span>
    );
  }
  const commit = async (raw) => {
    if (done.current) return;
    const text = String(raw ?? "").trim();
    if (text === String(value ?? "")) {
      setEditing(false);
      return;
    }
    done.current = true;
    const err = await onCommit(text);
    if (err) {
      done.current = false;
      setError(err);
      return;
    }
    setError(null);
    setEditing(false);
  };
  return (
    <span data-cell-edit="1" className={`${className} block`} onClick={(e) => e.stopPropagation()}>
      <input ref={ref} type={type} defaultValue={value ?? ""} inputMode={inputMode}
        className="w-full h-6 rounded border border-sky-500 bg-background px-1 text-xs"
        data-testid={`${testid}-input`}
        onChange={(e) => {
          // the calendar: a whole date picked → save at once
          if (type === "date" && /^\d{4}-\d{2}-\d{2}$/.test(e.target.value) && e.target.value >= "2000-01-01") {
            commit(e.target.value);
          }
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") commit(e.currentTarget.value);
          if (e.key === "Escape") { e.stopPropagation(); setError(null); setEditing(false); }
        }}
        onBlur={(e) => commit(e.currentTarget.value)} />
      {error && <span className="block text-[10px] leading-tight text-red-400" data-testid={`${testid}-error`}>{error}</span>}
    </span>
  );
}

/** A whole number of working days, 1–2000; else the error text. */
export function readDays(text) {
  if (!/^\d{1,4}$/.test(text) || Number(text) < 1 || Number(text) > 2000) return { error: "Дни: цяло число от 1 до 2000" };
  return { value: Number(text) };
}

/** Person-days: a number above 0 („12,5“ too); else the error text. */
export function readPersonDays(text) {
  const n = Number(String(text).replace(",", "."));
  if (!text || !Number.isFinite(n) || n <= 0 || n > 100000) return { error: "Човекодни: число над 0" };
  return { value: Math.round(n * 100) / 100 };
}

// ═══════════════════════════════════════════ columns, collapsing, full screen (Р178)
/** The columns that may be hidden; № and Задача always stay. Widths in rem. */
export const COLUMNS = [
  { key: "crew", label: "Хора", rem: 3.25 },
  { key: "days", label: "Дни", rem: 3.25 },
  { key: "pdays", label: "Чов.дни", rem: 3.75 },
  { key: "start", label: "Начало", rem: 4.75 },
  { key: "finish", label: "Край", rem: 4.75 },
  { key: "preds", label: "Предх.", rem: 5.5 },
  { key: "remove", label: "✕", rem: 1.5 },
];
const NO_REM = 2;
const NAME_REM = 15;
/** The collapsed table: № and Задача only. */
export const COLLAPSED_REM = 16;
export const MIN_TABLE_PX = 12 * 16;
const MAX_TABLE_SHARE = 0.7;
const DEFAULT_LAYOUT = { collapsed: false, hidden: [], width: null, collapsedWidth: null };

export function layoutKey(user) {
  return `grafik.layout.${user?.id || "anon"}`;
}

/** The layout remembered for this user in this browser; anything broken → the default. */
export function readLayout(key) {
  try {
    const raw = JSON.parse(window.localStorage.getItem(key) || "null");
    if (!raw || typeof raw !== "object") return DEFAULT_LAYOUT;
    const known = new Set(COLUMNS.map((c) => c.key));
    const num = (v) => (Number.isFinite(v) && v >= MIN_TABLE_PX ? v : null);
    return {
      collapsed: raw.collapsed === true,
      hidden: Array.isArray(raw.hidden) ? raw.hidden.filter((k) => known.has(k)) : [],
      width: num(raw.width),
      collapsedWidth: num(raw.collapsedWidth),
    };
  } catch (e) {
    return DEFAULT_LAYOUT;
  }
}

function writeLayout(key, layout) {
  try { window.localStorage.setItem(key, JSON.stringify(layout)); } catch (e) { /* private mode: not remembered */ }
}

/** The columns shown now (in order). */
export function visibleColumns(layout) {
  if (layout.collapsed) return [];
  return COLUMNS.filter((c) => !layout.hidden.includes(c.key));
}

/** The natural width of the table (rem) for the columns shown: № + Задача + the rest, gaps and padding. */
export function naturalRem(layout) {
  if (layout.collapsed) return COLLAPSED_REM;
  const cols = visibleColumns(layout);
  return NO_REM + NAME_REM + cols.reduce((a, c) => a + c.rem, 0) + 0.25 * (cols.length + 1) + 1;
}

/** The table's width as CSS: dragged (px) or natural (rem). */
export function tableWidth(layout) {
  const px = layout.collapsed ? layout.collapsedWidth : layout.width;
  return px ? `${Math.round(px)}px` : `${naturalRem(layout)}rem`;
}

/** The grid template: № fixed, Задача takes the rest of the (maybe dragged) width, the others fixed. */
export function gridTemplate(cols) {
  return [`${NO_REM}rem`, "minmax(6rem,1fr)", ...cols.map((c) => `${c.rem}rem`)].join(" ");
}

export function useScheduleLayout(user) {
  const key = layoutKey(user);
  const [layout, setLayout] = useState(() => readLayout(key));
  useEffect(() => { setLayout(readLayout(key)); }, [key]);
  const update = useCallback((patch) => setLayout((cur) => {
    const next = { ...cur, ...(typeof patch === "function" ? patch(cur) : patch) };
    writeLayout(key, next);
    return next;
  }), [key]);
  return [layout, update];
}

/** „Колони“: a check box per column; № and Задача are always shown. Not a portal — works in full screen. */
export function ColumnsMenu({ layout, onChange }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="relative">
      <Button variant="outline" size="sm" className="text-xs" onClick={() => setOpen((v) => !v)} data-testid="columns-menu-toggle">
        <Columns3 className="w-4 h-4 mr-1" />Колони
      </Button>
      {open && (
        <div className="absolute right-0 z-40 mt-1 w-44 rounded-md border border-border bg-card p-2 text-xs shadow-lg" data-testid="columns-menu">
          <div className="mb-1 text-muted-foreground">№ и Задача са винаги видими</div>
          {COLUMNS.map((c) => (
            <label key={c.key} className="flex items-center gap-2 py-0.5">
              <input type="checkbox" checked={!layout.hidden.includes(c.key)} data-testid={`col-toggle-${c.key}`}
                onChange={(e) => onChange((cur) => ({
                  collapsed: false,
                  hidden: e.target.checked ? cur.hidden.filter((k) => k !== c.key) : [...cur.hidden, c.key],
                  width: null,
                }))} />
              {c.label === "✕" ? "✕ (махане)" : c.label}
            </label>
          ))}
          <div className="mt-1 flex justify-end">
            <Button variant="ghost" size="sm" className="h-6 text-xs" onClick={() => setOpen(false)}>Затвори</Button>
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * Full screen for the schedule only (Р178): the Fullscreen API on ``ref``; without it a CSS
 * cover (fixed inset-0). Esc or the same button returns. ``mode``: null | "native" | "css".
 */
export function useFullScreen(ref) {
  const [mode, setMode] = useState(null);
  useEffect(() => {
    const onChange = () => {
      const on = !!ref.current && document.fullscreenElement === ref.current;
      setMode((m) => (on ? "native" : m === "native" ? null : m));
    };
    document.addEventListener("fullscreenchange", onChange);
    return () => document.removeEventListener("fullscreenchange", onChange);
  }, [ref]);
  useEffect(() => {
    if (mode !== "css") return undefined;
    const onKey = (e) => { if (e.key === "Escape") setMode(null); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [mode]);
  const enter = useCallback(async () => {
    const el = ref.current;
    if (el && typeof el.requestFullscreen === "function") {
      try {
        await el.requestFullscreen();
        setMode("native");
        return;
      } catch (e) { /* refused (e.g. inside a frame): the CSS cover */ }
    }
    setMode("css");
  }, [ref]);
  const exit = useCallback(async () => {
    if (mode === "native" && document.fullscreenElement && typeof document.exitFullscreen === "function") {
      try { await document.exitFullscreen(); } catch (e) { /* already out */ }
    }
    setMode(null);
  }, [mode]);
  return { mode, enter, exit };
}

/** The border between the table and the bars: drag it (12rem … 70 % of the width). */
function TableSplitter({ panelRef, containerRef, onResize }) {
  const start = (e) => {
    e.preventDefault();
    const x0 = e.clientX;
    const w0 = panelRef.current?.getBoundingClientRect?.().width || 0;
    const base = w0 > 0 ? w0 : Number.parseFloat(getComputedStyle(panelRef.current).width) || COLLAPSED_REM * 16;
    const total = containerRef.current?.getBoundingClientRect?.().width || 0;
    const max = total > 0 ? Math.max(MIN_TABLE_PX, total * MAX_TABLE_SHARE) : Infinity;
    let last = null;
    const move = (ev) => {
      last = Math.min(max, Math.max(MIN_TABLE_PX, base + (ev.clientX - x0)));
      onResize(last, false);
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      if (last !== null) onResize(last, true);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };
  return (
    <div role="separator" aria-orientation="vertical" title="Влачете, за да смените ширината на таблицата"
      className="absolute top-0 right-0 h-full w-1.5 cursor-col-resize bg-border/40 hover:bg-sky-500/60 z-20"
      onPointerDown={start} data-testid="table-splitter" />
  );
}

const HEAD_RIGHT = new Set(["crew", "days", "pdays", "start", "finish", "remove"]);
const HEAD_TITLE = {
  pdays: "човекодни = дни × хора",
  preds: "1 = след края на №1; 2НН+3 = 3 дни след началото на №2; 1КН-2 = 2 дни застъпване",
};

export function ScheduleTable({ tasks, types, canEdit, busy, selectedId, onSelect, onPatch, onRemove, rowRefs,
  columns = COLUMNS }) {
  const idOf = useMemo(() => Object.fromEntries(tasks.map((t) => [t.row_no, t.id])), [tasks]);
  const noOf = useMemo(() => Object.fromEntries(tasks.map((t) => [t.id, t.row_no])), [tasks]);
  const edit = canEdit && !busy;
  // a request that failed answers null: the cell stays open with a short note
  const send = async (task, body) => ((await onPatch(task, body)) ? null : "Не е записано");
  const template = gridTemplate(columns);
  return (
    <div data-testid="schedule-table">
      <div className="grid gap-x-1 items-end text-[11px] text-muted-foreground px-2 border-b border-border"
        style={{ height: HEADER, gridTemplateColumns: template }}>
        <span className="pb-1">№</span><span className="pb-1">Задача</span>
        {columns.map((c) => (
          <span key={c.key} className={`pb-1 ${HEAD_RIGHT.has(c.key) ? "text-right" : ""}`} title={HEAD_TITLE[c.key]}
            data-testid={`col-head-${c.key}`}>{c.key === "remove" ? "" : c.label}</span>
        ))}
      </div>
      {tasks.map((t, i) => {
        const assigned = (t.assignees || []).length > 0;
        return (
          <div key={t.id} ref={(el) => { rowRefs.current[i] = el; }} data-testid={`task-row-${t.id}`}
            onClick={(e) => { if (!e.target.closest("[data-cell-edit]")) onSelect(t.id); }}
            className={`grid gap-x-1 items-center text-xs px-2 py-1 border-b border-border/40 cursor-pointer ${t.id === selectedId ? "bg-blue-500/10" : ""}`}
            style={{ minHeight: ROW, gridTemplateColumns: template }}>
            <span className="text-muted-foreground tabular-nums" data-testid={`row-no-${t.id}`}>{t.row_no}</span>
            <span className={`min-w-0 whitespace-normal break-words leading-snug ${t.critical ? "text-red-400" : ""}`}>
              {isManual(t)
                ? <EditCell value={t.name} canEdit={edit} testid={`cell-name-${t.id}`}
                    onCommit={(v) => (v.length > 200 || !v ? "Името е задължително (до 200 знака)" : send(t, { name: v }))} />
                : <span data-testid={`cell-name-${t.id}`}>{taskName(t)}</span>}
              {isManual(t) && <span className="ml-1 text-[10px] text-muted-foreground">ръчна</span>}
              {lacksHours(t) && (
                <span className="ml-1 text-[10px] text-amber-400" title={QTY_LABEL[t.qty_status] || NORM_LABEL.missing}>
                  {QTY_LABEL[t.qty_status] ? "к-во?" : "без норма"}
                </span>
              )}
              <span className="block text-[10px] text-muted-foreground">{typeName(types, t.work_type_id)}</span>
            </span>
            {columns.map((c) => ({
              crew: (<span key="crew" className="text-right">
              {assigned
                ? <span title={assigneeNames(t)} data-testid={`cell-crew-${t.id}`}>{t.crew_size}</span>
                : <EditCell value={t.crew_size} inputMode="numeric" canEdit={edit} testid={`cell-crew-${t.id}`}
                    onCommit={(v) => (/^\d{1,3}$/.test(v) && Number(v) >= 1 && Number(v) <= 200
                      ? send(t, { crew_size: Number(v) }) : "Хора: цяло число 1–200")} />}
            </span>),
              days: (<span key="days" className="text-right">
              <EditCell value={t.duration_days} inputMode="numeric" canEdit={edit} testid={`cell-days-${t.id}`}
                entered={t.effort_input === "days"} title="работни дни"
                onCommit={(v) => { const r = readDays(v); return r.error || send(t, { duration_days: r.value }); }} />
            </span>),
              pdays: (<span key="pdays" className="text-right">
              <EditCell value={t.person_days} inputMode="decimal" canEdit={edit} testid={`cell-pdays-${t.id}`}
                entered={t.effort_input === "person_days"} title="човекодни = дни × хора"
                onCommit={(v) => { const r = readPersonDays(v); return r.error || send(t, { person_days: r.value }); }} />
            </span>),
              start: (<span key="start" className="text-right">
              <EditCell value={t.current_start} display={shortBG(t.current_start)} type="date" canEdit={edit}
                testid={`cell-start-${t.id}`} entered={!!t.pinned_start}
                onCommit={(v) => send(t, { pinned_start: v })} />
            </span>),
              finish: (<span key="finish" className="text-right">
              <EditCell value={t.current_finish} display={shortBG(t.current_finish)} type="date" canEdit={edit}
                testid={`cell-finish-${t.id}`}
                onCommit={(v) => (v < t.current_start ? `Краят е преди началото (${shortBG(t.current_start)})`
                  : send(t, { finish_date: v }))} />
            </span>),
              preds: (<span key="preds">
              <EditCell value={formatPredecessors(t.predecessors, noOf)} canEdit={edit} testid={`cell-preds-${t.id}`}
                entered={t.deps_source === "manual"}
                onCommit={(v) => { const r = parsePredecessors(v, idOf, t.id); return r.error || send(t, { predecessors: r.deps }); }} />
            </span>),
              remove: (<span key="remove" className="text-right">
              {edit && (
                <button type="button" data-cell-edit="1" className="text-muted-foreground hover:text-red-400"
                  title="Махни от графика (не се трие — връща се от „Махнати задачи“)"
                  data-testid={`remove-${t.id}`} onClick={(e) => { e.stopPropagation(); onRemove(t); }}>✕</button>
              )}
            </span>),
            })[c.key])}
          </div>
        );
      })}
    </div>
  );
}

/** „+ Нова задача“ — a task outside the offer (Р177). */
export function NewTaskForm({ types, tasks, busy, onCreate, onClose }) {
  const [f, setF] = useState({ name: "", work_type_id: "", effort: "duration_days", amount: "", crew: "1", preds: "" });
  const [error, setError] = useState(null);
  const set = (k, v) => setF((x) => ({ ...x, [k]: v }));
  const idOf = Object.fromEntries(tasks.map((t) => [t.row_no, t.id]));
  const submit = async () => {
    const name = f.name.trim();
    if (!name || name.length > 200) { setError("Името е задължително (до 200 знака)"); return; }
    const body = { name };
    if (f.work_type_id) body.work_type_id = f.work_type_id;
    if (f.amount !== "") {
      const r = f.effort === "duration_days" ? readDays(f.amount) : readPersonDays(f.amount);
      if (r.error) { setError(r.error); return; }
      body[f.effort] = r.value;
    }
    if (!/^\d{1,3}$/.test(f.crew) || Number(f.crew) < 1) { setError("Хора: цяло число 1–200"); return; }
    body.crew_size = Number(f.crew);
    const p = parsePredecessors(f.preds, idOf, null);
    if (p.error) { setError(p.error); return; }
    if (p.deps.length) body.predecessors = p.deps;
    setError(null);
    if (await onCreate(body)) onClose();
  };
  const field = "h-8 text-xs";
  return (
    <div className="rounded-lg border border-border bg-card p-3 space-y-2" data-testid="new-task-form">
      <div className="text-sm font-semibold">Нова задача (извън офертата)</div>
      <div className="grid grid-cols-2 md:grid-cols-6 gap-2 text-xs items-end">
        <label className="space-y-1 md:col-span-2">
          <span className="text-muted-foreground">Име</span>
          <Input className={field} maxLength={200} value={f.name} onChange={(e) => set("name", e.target.value)}
            placeholder="напр. Скеле — монтаж" data-testid="new-task-name" />
        </label>
        <label className="space-y-1">
          <span className="text-muted-foreground">Тип</span>
          <select className="w-full h-8 rounded-md border border-border bg-background px-2" value={f.work_type_id}
            onChange={(e) => set("work_type_id", e.target.value)} data-testid="new-task-type">
            <option value="">Общи работи (извън веригата)</option>
            {types.filter((t) => t.is_active !== false).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
          </select>
        </label>
        <label className="space-y-1">
          <span className="text-muted-foreground">
            <select className="bg-transparent" value={f.effort} onChange={(e) => set("effort", e.target.value)} data-testid="new-task-effort">
              <option value="duration_days">Дни</option><option value="person_days">Човекодни</option>
            </select>
          </span>
          <Input className={field} value={f.amount} onChange={(e) => set("amount", e.target.value)} data-testid="new-task-amount" />
        </label>
        <label className="space-y-1">
          <span className="text-muted-foreground">Хора</span>
          <Input className={field} type="number" min={1} value={f.crew} onChange={(e) => set("crew", e.target.value)} data-testid="new-task-crew" />
        </label>
        <label className="space-y-1">
          <span className="text-muted-foreground">Предх.</span>
          <Input className={field} value={f.preds} placeholder="напр. 1; 2НН+3" onChange={(e) => set("preds", e.target.value)} data-testid="new-task-preds" />
        </label>
      </div>
      {error && <div className="text-xs text-red-400" data-testid="new-task-error">{error}</div>}
      <div className="flex justify-end gap-2">
        <Button variant="ghost" size="sm" onClick={onClose}>Откажи</Button>
        <Button size="sm" disabled={busy} onClick={submit} data-testid="new-task-save">Добави</Button>
      </div>
    </div>
  );
}

/** Measure the rows of the table so the bars stay on them (a wrapped name makes a row taller). */
function useRowHeights(count) {
  const rowRefs = useRef([]);
  const [heights, setHeights] = useState([]);
  const measure = useCallback(() => {
    const next = Array.from({ length: count }, (_, i) => rowRefs.current[i]?.getBoundingClientRect?.().height || 0);
    setHeights((prev) => (prev.length === next.length && prev.every((h, i) => Math.abs(h - next[i]) < 0.5) ? prev : next));
  }, [count]);
  useLayoutEffect(() => { measure(); });
  useEffect(() => {
    if (typeof ResizeObserver === "undefined") return undefined;
    const ro = new ResizeObserver(() => measure());
    rowRefs.current.slice(0, count).forEach((el) => el && ro.observe(el));
    return () => ro.disconnect();
  }, [count, measure]);
  return { rowRefs, heights };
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
  const [showNew, setShowNew] = useState(false);
  const [deadlineDraft, setDeadlineDraft] = useState(null);
  // Р178: columns / collapsed / width remembered per user; full screen for the schedule only
  const [layout, setLayout] = useScheduleLayout(user);
  const [dragWidth, setDragWidth] = useState(null);
  const workspaceRef = useRef(null);
  const ganttRef = useRef(null);
  const panelRef = useRef(null);
  const full = useFullScreen(workspaceRef);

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
  // the table's order is the server's: № by the offer's order, the tasks added by hand last
  const tasks = useMemo(() => (data?.tasks || []).filter((t) => t.active !== false), [data]);
  const removed = useMemo(() => (data?.tasks || []).filter((t) => t.active === false && t.inactive_reason === "manual_removed"), [data]);
  const inactive = (data?.tasks || []).filter((t) => t.active === false && t.inactive_reason !== "manual_removed").length;
  const { rowRefs, heights } = useRowHeights(tasks.length);
  const deadline = data?.deadline || null;
  const rev = schedule?.revision;
  const plan = schedule?.current_plan || {};
  const selected = tasks.find((t) => t.id === selectedId) || null;
  const latest = schedule?.latest_baseline;

  const patchTask = useCallback((task, body) => send("patch", `/projects/${projectId}/schedule/tasks/${task.id}`,
    { ...body, expected_revision: rev }, "Графикът е преизчислен"), [send, projectId, rev]);
  const createTask = useCallback((body) => send("post", `/projects/${projectId}/schedule/tasks`,
    { ...body, expected_revision: rev }, "Задачата е добавена"), [send, projectId, rev]);
  const removeTask = useCallback((task) => {
    // ✕ never deletes: the task leaves the plan with a reason and comes back from „Махнати задачи“
    const reason = window.prompt(`Защо махате „${taskName(task)}“ от графика? (задачата не се трие)`);
    if (reason === null) return null;
    if (!reason.trim()) {
      toast.error("Посочете причина");
      return null;
    }
    return send("post", `/projects/${projectId}/schedule/tasks/${task.id}/deactivate`,
      { reason: reason.trim(), expected_revision: rev }, "Задачата е махната от графика");
  }, [send, projectId, rev]);
  const restoreTask = useCallback((task) => send("post", `/projects/${projectId}/schedule/tasks/${task.id}/restore`,
    { expected_revision: rev }, "Задачата е върната"), [send, projectId, rev]);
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

          <div ref={workspaceRef} data-testid="schedule-workspace" data-fullscreen={full.mode || "off"}
            className={full.mode
              ? `${full.mode === "css" ? "fixed inset-0 z-50" : "h-full w-full"} bg-background p-3 flex flex-col gap-2 overflow-hidden`
              : "space-y-3"}>
            <div className="flex flex-wrap items-center gap-2 shrink-0" data-testid="schedule-toolbar">
              <div className="flex rounded-md border border-border overflow-hidden text-xs">
                {[["days", "Дни"], ["weeks", "Седмици"]].map(([k, label]) => (
                  <button key={k} type="button" onClick={() => setZoom(k)}
                    className={`px-3 py-1.5 ${zoom === k ? "bg-primary text-primary-foreground" : "bg-transparent"}`}>{label}</button>
                ))}
              </div>
              {canEdit && (
                <Button size="sm" variant="outline" className="text-xs" disabled={busy} onClick={() => setShowNew((v) => !v)}
                  data-testid="new-task">
                  <Plus className="w-4 h-4 mr-1" />Нова задача
                </Button>
              )}
              <ColumnsMenu layout={layout} onChange={(patch) => { setDragWidth(null); setLayout(patch); }} />
              <Button size="sm" variant="outline" className="text-xs" data-testid="collapse-table"
                onClick={() => { setDragWidth(null); setLayout((cur) => ({ collapsed: !cur.collapsed })); }}>
                {layout.collapsed
                  ? <><PanelLeftOpen className="w-4 h-4 mr-1" />Покажи колоните</>
                  : <><PanelLeftClose className="w-4 h-4 mr-1" />Свий таблицата</>}
              </Button>
              <Button size="sm" variant="outline" className="text-xs" data-testid="fullscreen-toggle"
                onClick={() => (full.mode ? full.exit() : full.enter())}>
                {full.mode
                  ? <><Minimize2 className="w-4 h-4 mr-1" />Изход от цял екран</>
                  : <><Maximize2 className="w-4 h-4 mr-1" />Цял екран</>}
              </Button>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs" data-testid="deadline-bar">
              <Flag className="w-4 h-4 text-red-400" />
              <span className="text-muted-foreground">Краен срок (крайната дата на обекта):</span>
              {canEdit ? (
                <>
                  <Input type="date" className="h-7 text-xs w-36" value={deadlineDraft ?? deadline ?? ""}
                    onChange={(e) => setDeadlineDraft(e.target.value)} data-testid="deadline-input" />
                  {deadlineDraft && deadlineDraft !== deadline && (
                    <Button size="sm" variant="outline" className="h-7 text-xs" disabled={busy} data-testid="deadline-save"
                      onClick={async () => {
                        // one source: the project's own edit, with the project's rights
                        const ok = await send("put", `/projects/${projectId}`, { end_date: deadlineDraft }, "Крайният срок е сменен");
                        if (ok) setDeadlineDraft(null);
                      }}>Запиши срока</Button>
                  )}
                </>
              ) : (
                <b data-testid="deadline-text">{deadline ? formatBG(deadline) : "няма"}</b>
              )}
              {plan.deadline_overrun_workdays > 0 && (
                <span className="rounded-md border border-red-500/50 bg-red-500/10 px-2 py-1 text-red-400 font-semibold" data-testid="deadline-overrun">
                  Планът свършва {shortBG(plan.finish)} — {plan.deadline_overrun_workdays} р.д. след срока
                </span>
              )}
            </div>
            {canEdit && showNew && (
              <NewTaskForm types={types} tasks={tasks} busy={busy} onCreate={createTask} onClose={() => setShowNew(false)} />
            )}

            <div ref={ganttRef} data-testid="gantt"
              className={`rounded-lg border border-border bg-card overflow-auto ${full.mode ? "flex-1 min-h-0" : "max-h-[72vh]"}`}>
              <div className="flex min-w-max items-start">
                <div ref={panelRef} data-testid="table-panel" style={{ width: dragWidth ? `${dragWidth}px` : tableWidth(layout) }}
                  className="sticky left-0 z-10 bg-card border-r border-border shrink-0 relative overflow-hidden">
                  <ScheduleTable tasks={tasks} types={types} canEdit={canEdit} busy={busy} selectedId={selectedId}
                    onSelect={setSelectedId} onPatch={patchTask} onRemove={removeTask} rowRefs={rowRefs}
                    columns={visibleColumns(layout)} />
                  <TableSplitter panelRef={panelRef} containerRef={ganttRef}
                    onResize={(w, done) => {
                      if (!done) { setDragWidth(w); return; }
                      setDragWidth(null);
                      setLayout((cur) => (cur.collapsed ? { collapsedWidth: w } : { width: w }));
                    }} />
                </div>
                <div>
                  <GanttChart tasks={tasks} holidays={holidays} zoom={zoom} canEdit={canEdit && !busy}
                    onMove={onMove} onStretch={onStretch} onSelect={setSelectedId} selectedId={selectedId}
                    rowHeights={heights} deadline={deadline} />
                </div>
              </div>
            </div>
            <div className="text-[11px] text-muted-foreground">
              Синьо — задача, червено — критичен път, щриховано — няма норма. Сиво — съботи и недели, розово — официални празници,
              червена пунктирана линия — крайният срок.
              {canEdit && " Кликнете клетка, за да я промените (Enter записва, Esc отказва); синьото число е въведеното — другото се смята. Влачете лентата, за да я преместите, и десния ѝ край, за да я удължите."}
            </div>
            {removed.length > 0 && (
              <details className="rounded-lg border border-border bg-card px-3 py-2 text-xs" data-testid="removed-tasks">
                <summary className="cursor-pointer text-muted-foreground">Махнати задачи ({removed.length})</summary>
                <div className="mt-2 space-y-1">
                  {removed.map((t) => (
                    <div key={t.id} className="flex items-center gap-2" data-testid={`removed-${t.id}`}>
                      <span className="text-muted-foreground tabular-nums">№{t.row_no}</span>
                      <span className="flex-1">{taskName(t)}{t.removed_reason ? <span className="text-muted-foreground"> — {t.removed_reason}</span> : null}</span>
                      {canEdit && (
                        <Button size="sm" variant="outline" className="h-6 text-xs" disabled={busy}
                          onClick={() => restoreTask(t)} data-testid={`restore-${t.id}`}>
                          <RotateCcw className="w-3 h-3 mr-1" />Върни
                        </Button>
                      )}
                    </div>
                  ))}
                </div>
              </details>
            )}
            {selected && (
              <div className={full.mode ? "shrink-0 max-h-[40vh] overflow-auto" : ""}>
              <TaskEditor task={selected} tasks={tasks} types={types} people={data.people} canEdit={canEdit} busy={busy}
                onClose={() => setSelectedId(null)} onSave={patchTask} />
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
