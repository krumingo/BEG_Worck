/**
 * RC90 WP-11 — „Предай“ (FLOW-011): choose who receives the asset. Nothing moves here: the
 * present holder answers for it until the receiver presses „Прието“. A guest needs a phone,
 * a company and a return date (the server refuses without them — the same checks as here).
 */
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import API from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Building2, Loader2, User, UserPlus, Warehouse } from "lucide-react";
import { toast } from "sonner";

const KINDS = [
  { id: "people", field: "custodian_user_id", icon: User },
  { id: "projects", field: "project_id", icon: Building2 },
  { id: "warehouses", field: "warehouse_id", icon: Warehouse },
  { id: "guest", icon: UserPlus },
];
const EMPTY_GUEST = { name: "", phone: "", company: "" };

/** The server speaks in a plain string (assets) or in {message} (receipts). */
export function errorText(err, fallback) {
  const d = err?.response?.data?.detail;
  return (typeof d === "string" ? d : d?.message) || fallback;
}

export default function HandoverForm({ unitId, start = "people", kinds, onDone, onCancel }) {
  const { t } = useTranslation();
  const [targets, setTargets] = useState(null);
  const [kind, setKind] = useState(start);
  const [target, setTarget] = useState("");
  const [search, setSearch] = useState("");
  const [guest, setGuest] = useState(EMPTY_GUEST);
  const [due, setDue] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    API.get("/assets/custody/targets")
      .then((r) => live && setTargets(r.data || {}))
      .catch((e) => { if (live) { setTargets({}); toast.error(errorText(e, t("wp11.error"))); } });
    return () => { live = false; };
  }, [t]);

  const shown = KINDS.filter((k) => !kinds || kinds.includes(k.id));
  const current = KINDS.find((k) => k.id === kind);
  const rows = useMemo(() => {
    const q = search.trim().toLowerCase();
    return ((targets || {})[kind] || []).filter((r) => !q || r.name.toLowerCase().includes(q));
  }, [targets, kind, search]);

  const ready = kind === "guest"
    ? guest.name.trim() && guest.phone.trim() && guest.company.trim() && due
    : !!target;

  const send = async () => {
    setBusy(true);
    try {
      const body = { unit_id: unitId, note: note.trim() || null, due_back_at: due || null };
      if (kind === "guest") body.guest = guest;
      else body[current.field] = target;
      const r = await API.post("/assets/custody/give", body);
      toast.success(r.data?.status === "given" ? t("wp11.give.sent") : t("wp11.give.done"));
      onDone?.(r.data);
    } catch (e) {
      toast.error(errorText(e, t("wp11.error")));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3" data-testid="handover-form">
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
        {shown.map(({ id, icon: Icon }) => (
          <Button key={id} type="button" variant={kind === id ? "default" : "outline"} className="h-11"
            onClick={() => { setKind(id); setTarget(""); setSearch(""); }} data-testid={`to-${id}`}>
            <Icon className="w-4 h-4 mr-1.5" />{t(`wp11.to.${id}`)}
          </Button>
        ))}
      </div>

      {targets === null ? (
        <div className="flex justify-center py-6"><Loader2 className="w-5 h-5 animate-spin" /></div>
      ) : kind === "guest" ? (
        <div className="space-y-2">
          <Input value={guest.name} onChange={(e) => setGuest({ ...guest, name: e.target.value })} placeholder={t("wp11.guest.name")} data-testid="guest-name" />
          <Input value={guest.phone} type="tel" onChange={(e) => setGuest({ ...guest, phone: e.target.value })} placeholder={t("wp11.guest.phone")} data-testid="guest-phone" />
          <Input value={guest.company} onChange={(e) => setGuest({ ...guest, company: e.target.value })} placeholder={t("wp11.guest.company")} data-testid="guest-company" />
          <p className="text-xs text-muted-foreground">{t("wp11.guest.hint")}</p>
        </div>
      ) : (
        <div className="space-y-2">
          {((targets[kind] || []).length > 8) && (
            <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder={t("wp11.give.search")} data-testid="target-search" />
          )}
          <div className="max-h-56 overflow-y-auto space-y-1.5">
            {rows.length === 0 && <p className="text-sm text-muted-foreground py-3 text-center">{t("wp11.give.none")}</p>}
            {rows.map((r) => (
              <button key={r.id} type="button" onClick={() => setTarget(r.id)} data-testid={`target-${r.id}`} aria-pressed={target === r.id}
                className={`w-full text-left px-3 py-3 rounded-lg border text-sm ${target === r.id ? "border-primary bg-primary/10 font-medium" : "border-border"}`}>
                {r.name}
              </button>
            ))}
          </div>
        </div>
      )}

      {(kind === "guest" || kind === "people") && (
        <label className="block text-xs text-muted-foreground">
          {kind === "guest" ? t("wp11.give.dueRequired") : t("wp11.give.due")}
          <Input type="date" value={due} onChange={(e) => setDue(e.target.value)} className="mt-1" data-testid="due-back" />
        </label>
      )}
      <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder={t("wp11.give.note")} />
      <p className="text-xs text-muted-foreground">{t("wp11.give.rule")}</p>
      <div className="flex gap-2">
        <Button className="flex-1 h-11" disabled={!ready || busy} onClick={send} data-testid="handover-send">
          {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : t("wp11.give.send")}
        </Button>
        {onCancel && <Button variant="outline" className="h-11" onClick={onCancel}>{t("wp11.cancel")}</Button>}
      </div>
    </div>
  );
}
