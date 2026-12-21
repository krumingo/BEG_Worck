// RC90 WP-15 — „Дубликати“ of the counterparties: groups → review of both records → merge
// with a reason, and the history with the way back. Nothing is deleted: the merged record
// stays with its own data and its documents are read under the one that remains.
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowLeftRight, Loader2 } from "lucide-react";
import { toast } from "sonner";
import API from "@/lib/api";
import { apiErrorText } from "@/lib/idempotency";
import { label, moment, sendOnce } from "@/lib/dataControl";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";

const total = (refs) => Object.values(refs || {}).reduce((a, b) => a + (Number(b) || 0), 0);

export function MergeReview({ sourceId, targetId, onSwap, onBack, onDone }) {
  const { t } = useTranslation();
  const [pv, setPv] = useState(null);
  const [failed, setFailed] = useState("");
  const [reason, setReason] = useState("");
  const [agreed, setAgreed] = useState(false);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setPv(null);
    setFailed("");
    setAgreed(false);
    try {
      const r = await API.get(`/counterparties/merge-preview?source_id=${encodeURIComponent(sourceId)}&target_id=${encodeURIComponent(targetId)}`);
      setPv(r.data);
    } catch (err) { setFailed(apiErrorText(err, t("common.error"))); }
  }, [sourceId, targetId]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [load]);

  const send = async () => {
    setBusy(true);
    try {
      await sendOnce("/counterparties/merge", { source_id: sourceId, target_id: targetId,
        preview_token: pv.preview_token, confirm: true, reason: reason.trim() });
      toast.success(t("wp15.merge.done"));
      onDone();
    } catch (err) {
      toast.error(apiErrorText(err, t("common.error")));
      if (err.response?.data?.detail?.error_code === "MERGE_PREVIEW_STALE") load();
    } finally { setBusy(false); }
  };

  if (failed) return <p className="text-sm text-red-400" role="alert">{failed}</p>;
  if (!pv) return <Loader2 className="mx-auto h-6 w-6 animate-spin" />;
  const rows = [...pv.conflicts, ...pv.only_in_source.map((r) => ({ ...r, onlySource: true }))];
  return (
    <div className="space-y-3" data-testid="merge-review">
      <div className="grid grid-cols-2 gap-3 text-sm">
        <div className="rounded border border-border p-2">
          <p className="text-xs text-muted-foreground">{t("wp15.merge.source")}</p>
          <p className="font-medium" data-testid="merge-source">{pv.source.name}</p>
          <p className="text-xs">ЕИК {pv.source.eik || "—"} · {t("wp15.merge.documents")}: {total(pv.references.source)}</p>
        </div>
        <div className="rounded border border-emerald-500/50 p-2">
          <p className="text-xs text-muted-foreground">{t("wp15.merge.target")}</p>
          <p className="font-medium" data-testid="merge-target">{pv.target.name}</p>
          <p className="text-xs">ЕИК {pv.target.eik || "—"} · {t("wp15.merge.documents")}: {total(pv.references.target)}</p>
        </div>
      </div>
      <Button size="sm" variant="ghost" onClick={onSwap} data-testid="merge-swap">
        <ArrowLeftRight className="mr-1 h-4 w-4" />{t("wp15.merge.swap")}
      </Button>
      {!pv.same_eik && <p className="text-xs text-amber-400">{t("wp15.merge.noEik")}</p>}
      {rows.length > 0 && (
        <table className="w-full text-xs" data-testid="merge-conflicts">
          <thead><tr className="text-left text-muted-foreground">
            <th className="py-1">{t("wp15.merge.field")}</th><th>{t("wp15.merge.source")}</th><th>{t("wp15.merge.target")}</th>
          </tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.field} className="border-t border-border">
                <td className="py-1">{label(t, `wp15.merge.fields.${r.field}`, r.field)}</td>
                <td>{String(r.source)}</td>
                <td>{r.onlySource ? <span className="text-amber-400">{t("wp15.merge.missing")}</span> : String(r.target)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="text-xs text-muted-foreground">{t("wp15.merge.effect")}</p>
      {pv.blocking.map((b) => <p key={b.code} className="text-sm text-red-400" data-testid="merge-blocking">{b.message}</p>)}
      {pv.executable && (<>
        <div className="space-y-1">
          <Label className="text-xs">{t("wp15.reason")} *</Label>
          <Textarea value={reason} onChange={(e) => setReason(e.target.value)} data-testid="merge-reason" />
        </div>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} data-testid="merge-confirm" />
          {t("wp15.merge.confirm")}
        </label>
      </>)}
      <div className="flex justify-end gap-2">
        <Button variant="outline" onClick={onBack}>{t("common.back")}</Button>
        <Button onClick={send} disabled={!pv.executable || !agreed || !reason.trim() || busy} data-testid="merge-send">
          {busy && <Loader2 className="mr-1 h-4 w-4 animate-spin" />}{t("wp15.merge.action")}
        </Button>
      </div>
    </div>
  );
}

function MergeHistory({ counterparty, onChanged }) {
  const { t } = useTranslation();
  const [items, setItems] = useState(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => API.get(`/counterparties/${counterparty.id}/merge-history`)
    .then((r) => setItems(r.data.items)).catch(() => setItems([])), [counterparty.id]);
  useEffect(() => { load(); }, [load]);
  if (!items) return <Loader2 className="mx-auto h-6 w-6 animate-spin" />;
  // the last event of each merged record says whether it is still merged
  const last = {};
  items.forEach((e) => { last[e.source_id] = e; });
  const open = Object.values(last).filter((e) => e.kind === "merge");
  const undo = async (sourceId) => {
    setBusy(true);
    try {
      await sendOnce(`/counterparties/${sourceId}/unmerge`, { reason: reason.trim() });
      toast.success(t("wp15.merge.undone"));
      setReason("");
      await load();
      onChanged();
    } catch (err) { toast.error(apiErrorText(err, t("common.error"))); } finally { setBusy(false); }
  };
  return (
    <div className="space-y-3" data-testid="merge-history">
      {items.length === 0 && <p className="text-sm text-muted-foreground">{t("wp15.merge.noHistory")}</p>}
      <ul className="space-y-2 text-sm">
        {items.map((e) => (
          <li key={e.id} className="rounded border border-border p-2">
            <p>{moment(e.created_at || e.occurred_at)} · {t(`wp15.merge.kind.${e.kind}`)} · {e.actor_name || ""}</p>
            <p>{e.source_before?.name} (ЕИК {e.source_before?.eik || "—"}) → {e.target_before?.name} (ЕИК {e.target_before?.eik || "—"})</p>
            <p className="text-xs text-muted-foreground">{t("wp15.reason")}: {e.reason}</p>
          </li>
        ))}
      </ul>
      {open.length > 0 && (
        <div className="space-y-2">
          <Label className="text-xs">{t("wp15.merge.undoReason")} *</Label>
          <Textarea value={reason} onChange={(e) => setReason(e.target.value)} data-testid="unmerge-reason" />
          {open.map((e) => (
            <Button key={e.source_id} size="sm" variant="outline" disabled={busy || !reason.trim()}
              onClick={() => undo(e.source_id)} data-testid={`unmerge-${e.source_id}`}>
              {t("wp15.merge.undo")}: {e.source_before?.name}
            </Button>
          ))}
        </div>
      )}
    </div>
  );
}

/** `history` — a counterparty → its merge history; without it: the groups of duplicates. */
export default function CounterpartyMergeDialog({ history, onClose, onChanged }) {
  const { t } = useTranslation();
  const [groups, setGroups] = useState(null);
  const [failed, setFailed] = useState("");
  const [pair, setPair] = useState(null);
  const load = useCallback(() => API.get("/counterparties/duplicates")
    .then((r) => setGroups(r.data))
    .catch((err) => setFailed(apiErrorText(err, t("common.error")))), []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!history) load(); }, [history, load]);

  const group = (kind) => (g) => (
    <div key={`${kind}-${g.key}`} className="space-y-1 rounded border border-border p-2" data-testid={`dup-${kind}-${g.key}`}>
      <div className="text-xs text-muted-foreground">
        <Badge variant="outline" className="mr-2">{t(`wp15.merge.${kind}`)}</Badge>{g.key}
      </div>
      {/* the oldest record stays by default; „Размени“ in the review turns it round */}
      {g.members.map((m, i) => (
        <div key={m.id} className="flex items-center gap-2 text-sm">
          <span className="flex-1">{m.name} <span className="text-xs text-muted-foreground">ЕИК {m.eik || "—"}</span></span>
          {i === 0 ? <Badge variant="secondary">{t("wp15.merge.stays")}</Badge> : (
            <Button size="sm" variant="outline" onClick={() => setPair([m.id, g.members[0].id])} data-testid={`dup-review-${m.id}`}>
              {t("wp15.merge.review")}
            </Button>
          )}
        </div>
      ))}
    </div>
  );
  const none = groups && !groups.same_eik.length && !groups.same_name.length;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto" data-testid="merge-dialog">
        <DialogHeader>
          <DialogTitle>{t(history ? "wp15.merge.historyTitle" : "wp15.merge.title")}</DialogTitle>
          <DialogDescription>{history ? history.name : t("wp15.merge.subtitle")}</DialogDescription>
        </DialogHeader>
        {history && <MergeHistory counterparty={history} onChanged={onChanged} />}
        {!history && pair && (
          <MergeReview key={pair.join("|")} sourceId={pair[0]} targetId={pair[1]} onSwap={() => setPair([pair[1], pair[0]])}
            onBack={() => setPair(null)} onDone={() => { setPair(null); load(); onChanged(); }} />
        )}
        {!history && !pair && (<>
          {failed && <p className="text-sm text-red-400" role="alert">{failed}</p>}
          {!groups && !failed && <Loader2 className="mx-auto h-6 w-6 animate-spin" />}
          {none && <p className="py-6 text-center text-sm text-muted-foreground" data-testid="dup-none">{t("wp15.merge.none")}</p>}
          {groups && (<div className="space-y-2">
            {groups.same_eik.map(group("sameEik"))}
            {groups.same_name.map(group("sameName"))}
          </div>)}
        </>)}
      </DialogContent>
    </Dialog>
  );
}
