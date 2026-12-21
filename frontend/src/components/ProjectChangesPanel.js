import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { GitBranch, Check, X } from "lucide-react";
import { toast } from "sonner";
import API from "@/lib/api";
import { apiErrorText, createIdempotencyHolder, idempotencyHeaders } from "@/lib/idempotency";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

/**
 * RC90 WP-12 — FLOW-007 „Промени по обекта“: every extra/changed SMR of the project with
 * „Кой плаща“, its status and the offer it went into. Prices come only to the finance roles
 * (the server strips them, R20-5M). The office and the technical manager set the payer and
 * the decision; each change asks for a reason and lands in the audit.
 */
const changeKeys = createIdempotencyHolder();   // BOT4-33 (R29): a retry changes nothing twice
export const CHANGE_ROLES = ["Admin", "Owner", "Accountant", "SiteManager"];
const STATUS_CLS = {
  rejected: "bg-red-500/15 text-red-400", authorized: "bg-emerald-500/15 text-emerald-400",
  approved: "bg-blue-500/15 text-blue-400", waiting_client: "bg-amber-500/15 text-amber-400",
  new: "bg-gray-500/15 text-gray-300", no_price: "bg-gray-500/15 text-gray-400",
};

export function ChangesTable({ data, t, mayEdit, onPatch }) {
  if (!data) return null;
  const items = data.items || [];
  if (!items.length) return <p className="text-xs text-gray-500" data-testid="changes-empty">{t("wp12.changes.empty")}</p>;
  return (
    <div className="space-y-2">
      {data.unassigned_payer > 0 && (
        <p className="text-xs text-amber-400" data-testid="changes-unassigned">{data.unassigned_payer} {t("wp12.changes.unassigned")}</p>
      )}
      <table className="w-full text-xs" data-testid="changes-table">
        <thead><tr className="text-gray-500 text-left">
          <th className="py-1">СМР</th><th>{t("wp12.changes.payer")}</th><th>{t("wp12.changes.status")}</th>
          <th>{t("wp12.changes.offer")}</th><th className="text-right">€</th><th />
        </tr></thead>
        <tbody>
          {items.map((r) => (
            <tr key={r.id} className="border-t border-gray-700/60" data-testid={`change-row-${r.id}`}>
              <td className="py-1.5 text-gray-200">{r.title} <span className="text-gray-500">{r.qty} {r.unit}</span></td>
              <td className="w-40">
                {mayEdit && !r.offer_id ? (
                  <Select value={r.payer} onValueChange={(v) => onPatch(r, { payer: v })}>
                    <SelectTrigger className="h-7 text-xs" data-testid={`change-payer-${r.id}`}><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {(data.payers || []).map((p) => <SelectItem key={p} value={p}>{t(`wp12.changes.payers.${p}`)}</SelectItem>)}
                    </SelectContent>
                  </Select>
                ) : t(`wp12.changes.payers.${r.payer}`)}
              </td>
              <td><Badge className={STATUS_CLS[r.change_status] || ""}>{t(`wp12.changes.statuses.${r.change_status}`)}</Badge></td>
              <td className="text-gray-400">{r.offer_no || "—"}</td>
              <td className="text-right text-gray-300">{r.total_price != null ? Number(r.total_price).toFixed(2) : ""}</td>
              <td className="text-right whitespace-nowrap">
                {/* BOT4-32: a client change is authorised after the client accepted the additional offer */}
                {mayEdit && !["authorized", "rejected"].includes(r.change_status) && (
                  <>
                    <Button size="sm" variant="ghost" className="h-6 px-1 text-emerald-400" title={t("wp12.changes.authorize")}
                      onClick={() => onPatch(r, { decision: "authorized" })} data-testid={`change-authorize-${r.id}`}><Check className="w-3.5 h-3.5" /></Button>
                    {r.change_status !== "approved" && (
                      <Button size="sm" variant="ghost" className="h-6 px-1 text-red-400" title={t("wp12.changes.reject")}
                        onClick={() => onPatch(r, { decision: "rejected" })} data-testid={`change-reject-${r.id}`}><X className="w-3.5 h-3.5" /></Button>
                    )}
                  </>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function ProjectChangesPanel({ projectId, role, refreshKey }) {
  const { t } = useTranslation();
  const [data, setData] = useState(null);
  const load = useCallback(() => {
    API.get(`/projects/${projectId}/changes`).then((r) => setData(r.data)).catch(() => setData(null));
  }, [projectId]);
  useEffect(() => { if (projectId) load(); }, [projectId, refreshKey, load]);

  const onPatch = async (row, change) => {
    const reason = window.prompt(t("wp12.changes.reasonPrompt"));
    if (!reason || !reason.trim()) return;
    try {
      const url = `/extra-works/${row.id}/change`;
      const body = { ...change, reason: reason.trim() };
      await API.patch(url, body, idempotencyHeaders(changeKeys.keyFor(url, body)));
      changeKeys.done();
      toast.success(t("wp12.changes.saved"));
      load();
    } catch (err) {
      toast.error(apiErrorText(err, t("wp12.life.failed")));
    }
  };

  if (!data) return null;
  return (
    <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4 space-y-2" data-testid="project-changes-panel">
      <div className="flex items-center gap-2">
        <GitBranch className="w-4 h-4 text-violet-400" />
        <span className="text-sm font-semibold text-white">{t("wp12.changes.title")}</span>
      </div>
      <ChangesTable data={data} t={t} mayEdit={CHANGE_ROLES.includes(role)} onPatch={onPatch} />
    </div>
  );
}
