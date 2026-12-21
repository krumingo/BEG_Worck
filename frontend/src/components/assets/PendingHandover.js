/**
 * RC90 WP-11 — one handover that waits for „Прието“ (FLOW-011). The receiver accepts or
 * refuses with a reason; the giver may take it back. A guest has no login: the giver writes
 * how he confirmed. Until then the responsible person is the previous one — the card says so.
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import API from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Check, Loader2, Undo2, X } from "lucide-react";
import { toast } from "sonner";
import { errorText } from "@/components/assets/HandoverForm";

export function receiverName(rec, t) {
  if (rec.recipient_type === "project") return `${t("wp11.to.projects")}: ${rec.project_name || ""}`;
  if (rec.recipient_type === "warehouse") return `${t("wp11.to.warehouses")}: ${rec.warehouse_name || ""}`;
  if (rec.recipient_type === "guest") return `${rec.external_name || ""} (${t("wp11.to.guest")})`;
  return rec.custodian_name || "";
}

export default function PendingHandover({ rec, canAccept, canCancel, onChanged, showUnit = true }) {
  const { t } = useTranslation();
  const [mode, setMode] = useState(null);       // null | "refuse" | "guest"
  const [kind, setKind] = useState("refused");  // refused | problem
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);

  const post = async (action, body, ok) => {
    setBusy(true);
    try {
      await API.post(`/assets/custody/${rec.id}/${action}`, body);
      toast.success(ok);
      setMode(null); setText("");
      onChanged?.();
    } catch (e) {
      toast.error(errorText(e, t("wp11.error")));
      if (e?.response?.status === 400 || e?.response?.status === 409) onChanged?.();
    } finally {
      setBusy(false);
    }
  };
  const isGuest = rec.recipient_type === "guest";
  const accept = () => (isGuest ? setMode("guest") : post("accept", {}, t("wp11.accept.done")));

  return (
    <div className="rounded-xl border border-amber-500/40 bg-amber-500/5 p-3 space-y-2" data-testid={`pending-${rec.id}`}>
      <div>
        {showUnit && <p className="text-sm font-semibold">{rec.unit_name}<span className="ml-2 text-[11px] font-mono text-muted-foreground">{rec.qr_id}</span></p>}
        <p className="text-xs text-muted-foreground">
          {(rec.given_by_name || "—")} → {receiverName(rec, t)}
          {rec.due_back_at ? ` · ${t("wp11.dueShort")} ${rec.due_back_at}` : ""}
        </p>
        {rec.external_phone && <p className="text-xs text-muted-foreground">{rec.external_phone}{rec.external_company ? ` · ${rec.external_company}` : ""}</p>}
        {rec.note && <p className="text-xs mt-0.5">{rec.note}</p>}
        <p className="text-xs text-amber-500 mt-0.5">{t("wp11.pending.still", { name: rec.from_name || t("wp11.nobody") })}</p>
      </div>

      {mode ? (
        <div className="space-y-2">
          {mode === "refuse" && (
            <div className="flex gap-2">
              {["refused", "problem"].map((k) => (
                <Button key={k} size="sm" variant={kind === k ? "default" : "outline"} onClick={() => setKind(k)} data-testid={`kind-${k}`}>{t(`wp11.refuse.${k}`)}</Button>
              ))}
            </div>
          )}
          <Input autoFocus value={text} onChange={(e) => setText(e.target.value)} data-testid="pending-text"
            placeholder={mode === "refuse" ? t("wp11.refuse.why") : t("wp11.guest.how")} />
          <div className="flex gap-2">
            <Button className="flex-1" disabled={busy || !text.trim()} data-testid="pending-confirm"
              onClick={() => (mode === "refuse"
                ? post("decline", { kind, reason: text.trim() }, t("wp11.refuse.done"))
                : post("accept", { note: text.trim() }, t("wp11.accept.done")))}>
              {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : t("wp11.confirm")}
            </Button>
            <Button variant="outline" onClick={() => setMode(null)}>{t("wp11.cancel")}</Button>
          </div>
        </div>
      ) : (
        <div className="flex gap-2">
          {canAccept && (
            <Button className="flex-1 h-11" disabled={busy} onClick={accept} data-testid="accept">
              {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <Check className="w-4 h-4 mr-1" />}{isGuest ? t("wp11.accept.guest") : t("wp11.accept.button")}
            </Button>
          )}
          {canAccept && (
            <Button variant="outline" className="flex-1 h-11" disabled={busy} onClick={() => setMode("refuse")} data-testid="refuse"><X className="w-4 h-4 mr-1" />{t("wp11.refuse.button")}</Button>
          )}
          {canCancel && (
            <Button variant="ghost" className="h-11" disabled={busy} onClick={() => post("cancel", {}, t("wp11.takeBack.done"))} data-testid="take-back"><Undo2 className="w-4 h-4 mr-1" />{t("wp11.takeBack.button")}</Button>
          )}
        </div>
      )}
    </div>
  );
}
