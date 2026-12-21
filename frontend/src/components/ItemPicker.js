// RC90 (BOT2-01, Р186 / FLOW-032) — the nomenclature article of a request line: search by words
// and pick from the list. The person never types an internal id. ``search(text)`` returns the
// answer of GET /items: { items: [{ id, name, unit, exact }], more }.
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Check } from "lucide-react";
import { Input } from "@/components/ui/input";

const WAIT_MS = 250;

export default function ItemPicker({ lineId, name, itemId, itemName, onPick, search }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(!itemId);
  const [chosen, setChosen] = useState(itemId ? { id: itemId, name: itemName || name } : null);
  const [text, setText] = useState(name || "");
  const [state, setState] = useState({ items: [], more: false, busy: true, failed: false });
  const first = useRef(true);
  const latest = useRef({ onPick, search });
  latest.current = { onPick, search };

  useEffect(() => {
    if (!open) return undefined;
    let live = true;
    const run = async () => {
      setState((s) => ({ ...s, busy: true, failed: false }));
      try {
        const res = (await latest.current.search(text)) || {};
        if (!live) return;
        const items = res.items || [];
        setState({ items, more: !!res.more, busy: false, failed: false });
        // The same name, and only one such article → it is chosen; the person sees it and may change it.
        const same = items.filter((i) => i.exact);
        if (first.current && same.length === 1) { setChosen(same[0]); setOpen(false); latest.current.onPick(same[0]); }
      } catch (e) {
        if (live) setState({ items: [], more: false, busy: false, failed: true });
      } finally { first.current = false; }
    };
    const timer = setTimeout(run, first.current ? 0 : WAIT_MS);
    return () => { live = false; clearTimeout(timer); };
  }, [open, text]);

  // „Смени“ drops the choice, so the old article is never sent while another is being looked for
  const reopen = () => { first.current = false; setChosen(null); setOpen(true); onPick({ id: "" }); };
  if (chosen && !open) {
    return (
      <div className="flex items-center gap-2 rounded-md border border-emerald-500/40 bg-emerald-500/10 px-2 py-1 text-xs" data-testid={`item-chosen-${lineId}`} data-item={chosen.id}>
        <Check className="h-3 w-3 shrink-0 text-emerald-400" />
        <span className="min-w-0 flex-1 break-words">{chosen.name}{chosen.unit ? ` · ${chosen.unit}` : ""}</span>
        <button type="button" className="shrink-0 text-primary underline" onClick={reopen} data-testid={`item-change-${lineId}`}>{t("wp05.item.change")}</button>
      </div>
    );
  }
  const pick = (item) => { setChosen(item); setOpen(false); onPick(item); };
  return (
    <div className="space-y-1" data-testid={`item-picker-${lineId}`}>
      <Input className="h-8 text-xs" value={text} onChange={(e) => setText(e.target.value)} aria-label={t("wp05.item.search")}
        placeholder={t("wp05.item.search")} data-testid={`item-search-${lineId}`} />
      {state.items.length > 0 && (
        <ul className="max-h-40 overflow-y-auto rounded-md border border-border">
          {state.items.map((i) => (
            <li key={i.id}>
              <button type="button" onClick={() => pick(i)} data-testid={`item-option-${lineId}-${i.id}`}
                className="w-full break-words px-2 py-1.5 text-left text-xs hover:bg-accent">{i.name}{i.unit ? ` · ${i.unit}` : ""}</button>
            </li>
          ))}
        </ul>
      )}
      {state.more && <p className="text-[11px] text-muted-foreground">{t("wp05.item.more")}</p>}
      {!state.busy && state.failed && <p className="text-[11px] text-red-400" data-testid={`item-failed-${lineId}`}>{t("wp05.item.failed")}</p>}
      {!state.busy && !state.failed && state.items.length === 0 && <p className="text-[11px] text-amber-400" data-testid={`item-none-${lineId}`}>{t("wp05.item.none")}</p>}
    </div>
  );
}
