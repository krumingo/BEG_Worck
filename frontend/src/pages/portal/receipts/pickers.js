// RC90 WP-08 — choosing where a receipt / a line goes, on its own screen (Р199).
import { useCallback, useState } from "react";
import { BigButton, FIELD, FullSheet, Tile, useText } from "./ui";
import { moveShare, splitEqually, splitStep } from "./receiptMath";

/** One project for the whole document — tap = choose. */
export function ProjectPicker({ projects, value, onPick, onBack }) {
  const t = useText();
  return (
    <FullSheet title={t("pickProject")} onBack={onBack} testId="project-picker">
      <ProjectTiles projects={projects} chosen={value ? [value] : []} onTap={(id) => onPick(id)} />
    </FullSheet>
  );
}

function ProjectTiles({ projects, chosen, onTap }) {
  const t = useText();
  const [q, setQ] = useState("");
  const s = q.trim().toLowerCase();
  const rows = projects.filter((p) => !s || `${p.name} ${p.code}`.toLowerCase().includes(s));
  return (
    <>
      {projects.length > 8 && (
        <input className={FIELD} value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("search")} aria-label={t("search")} />
      )}
      {rows.length === 0 && <p className="text-sm text-muted-foreground" data-testid="no-projects">{t("noProjects")}</p>}
      <div className="grid grid-cols-2 gap-2">
        {rows.map((p) => (
          <Tile key={p.id} icon="🏗️" label={p.name} sub={p.code} active={chosen.includes(p.id)}
            onClick={() => onTap(p.id)} testId={`project-${p.id}`} />
        ))}
      </div>
    </>
  );
}

/** A line for one or several projects: choose, then share the quantity (Р199(2)). */
export function LineProjects({ line, projects, onSave, onBack }) {
  const t = useText();
  const [chosen, setChosen] = useState((line.parts || []).map((p) => p.ref_id));
  const [parts, setParts] = useState(null);         // null = still choosing
  const name = (id) => projects.find((p) => p.id === id)?.name || id;
  const back = useCallback(() => (parts ? setParts(null) : onBack()), [parts, onBack]);
  const toggle = (id) => setChosen((c) => (c.includes(id) ? c.filter((x) => x !== id) : [...c, id]));
  const next = () => {
    if (chosen.length === 1) { onSave(splitEqually(line.qty, chosen)); return; }
    const same = (line.parts || []).length === chosen.length && chosen.every((id) => line.parts.some((p) => p.ref_id === id));
    setParts(same ? line.parts.map((p) => ({ ...p })) : splitEqually(line.qty, chosen));
  };
  if (!parts) {
    return (
      <FullSheet title={line.description || t("line")} onBack={back} testId="line-projects"
        footer={<BigButton onClick={next} disabled={!chosen.length} data-testid="line-projects-next">
          {chosen.length > 1 ? t("nextQty") : t("done")}</BigButton>}>
        <ProjectTiles projects={projects} chosen={chosen} onTap={toggle} />
      </FullSheet>
    );
  }
  const step = splitStep(line.qty);
  return (
    <FullSheet title={`${line.description || t("line")} — ${line.qty} ${line.unit || ""}`} onBack={back} testId="line-split"
      footer={<BigButton onClick={() => onSave(parts.filter((p) => p.qty > 0))} data-testid="split-save">{t("done")}</BigButton>}>
      {parts.map((p, i) => (
        <div key={p.ref_id} className="flex items-center gap-3 rounded-2xl border border-border bg-card p-3" data-testid={`split-${p.ref_id}`}>
          <span className="flex-1 font-medium">🏗️ {name(p.ref_id)}</span>
          <button type="button" className="h-12 w-12 rounded-xl border border-border text-xl" aria-label={`− ${name(p.ref_id)}`}
            onClick={() => setParts(moveShare(parts, i, -step))}>−</button>
          <span className="w-16 text-center font-mono" data-testid={`split-qty-${p.ref_id}`}>{p.qty}</span>
          <button type="button" className="h-12 w-12 rounded-xl border border-border text-xl" aria-label={`+ ${name(p.ref_id)}`}
            onClick={() => setParts(moveShare(parts, i, step))}>＋</button>
        </div>
      ))}
      {parts.length === 2 && (
        <input type="range" className="w-full" min={0} max={parts[0].qty + parts[1].qty} step={step} value={parts[0].qty}
          aria-label={t("split")} data-testid="split-slider"
          onChange={(e) => setParts(moveShare(parts, 0, Number(e.target.value) - parts[0].qty))} />
      )}
    </FullSheet>
  );
}

/** Р196(2) „Платих с“; the worker only 💵 / 👛 (Р198). */
export const payWaysFor = (role) => (role === "Worker" ? ["accountable", "own"] : ["accountable", "own", "card", "bank"]);
