/**
 * RC90 WP-01 (FLOW-002 "Права") — who holds which role, where, from/to and who granted it.
 *
 * Read-only view over GET /users/{id}/permissions (Owner/Admin): the company role, the
 * authoritative role assignments (tenant_role_assignments, every status) and the project
 * team memberships. Nothing is written here: the company role changes with "Редакция" on the
 * users list (PUT /users/{id}); project scope through the project team; a site manager is
 * appointed only by the owner/admin (FLOW-048).
 */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import API from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Loader2, ShieldCheck } from "lucide-react";

const day = (v) => (typeof v === "string" && v ? v.slice(0, 10) : "—");

const STATUS_CLS = {
  active: "bg-emerald-500/20 text-emerald-400 border-emerald-500/30",
  revoked: "bg-red-500/20 text-red-400 border-red-500/30",
};

export default function UserPermissionsDialog({ user, open, onOpenChange }) {
  const { t } = useTranslation();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);

  useEffect(() => {
    if (!open || !user?.id) return undefined;
    let alive = true;
    setLoading(true);
    setError(false);
    setData(null);
    API.get(`/users/${user.id}/permissions`)
      .then((res) => { if (alive) setData(res.data); })
      .catch(() => { if (alive) setError(true); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [open, user?.id]);

  const modeText = { off: "modeOff", shadow: "modeShadow", enforce: "modeEnforce" }[data?.mode];
  const statusLabel = (s) => (s === "active" ? t("wp01.permissions.active")
    : s === "revoked" ? t("wp01.permissions.revoked") : (s || "—"));

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[760px] bg-card border-border" data-testid="user-permissions-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <ShieldCheck className="w-4 h-4" /> {t("wp01.permissions.title")} {user?.first_name} {user?.last_name}
          </DialogTitle>
        </DialogHeader>
        {loading ? (
          <div className="flex justify-center py-10"><Loader2 className="w-6 h-6 animate-spin text-muted-foreground" /></div>
        ) : error ? (
          <p className="text-sm text-destructive py-6" data-testid="permissions-error">{t("wp01.permissions.loadError")}</p>
        ) : data ? (
          <div className="space-y-5 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-muted-foreground">{t("wp01.permissions.companyRole")}:</span>
              <Badge variant="outline" data-testid="permissions-company-role">
                {t(`users.roles.${String(data.company_role?.legacy_role || "").toLowerCase()}`, data.company_role?.role_label || data.company_role?.legacy_role)}
              </Badge>
            </div>
            {modeText && <p className="text-xs text-muted-foreground" data-testid="permissions-mode">{t(`wp01.permissions.${modeText}`)}</p>}

            <section>
              <h3 className="font-medium mb-2">{t("wp01.permissions.assignments")}</h3>
              {(data.assignments || []).length === 0 ? (
                <p className="text-xs text-muted-foreground" data-testid="permissions-no-assignments">{t("wp01.permissions.noAssignments")}</p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-xs" data-testid="permissions-assignments">
                    <thead className="text-muted-foreground">
                      <tr className="text-left">
                        <th className="py-1 pr-2">{t("wp01.permissions.role")}</th>
                        <th className="py-1 pr-2">{t("wp01.permissions.scope")}</th>
                        <th className="py-1 pr-2">{t("wp01.permissions.from")}</th>
                        <th className="py-1 pr-2">{t("wp01.permissions.to")}</th>
                        <th className="py-1 pr-2">{t("wp01.permissions.status")}</th>
                        <th className="py-1 pr-2">{t("wp01.permissions.grantedBy")}</th>
                        <th className="py-1">{t("wp01.permissions.approvedBy")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.assignments.map((a) => (
                        <tr key={a.id} className="border-t border-border">
                          <td className="py-1.5 pr-2">{a.role_label}</td>
                          <td className="py-1.5 pr-2">{a.scope_label}{a.module ? ` · ${a.module}` : ""}</td>
                          <td className="py-1.5 pr-2">{day(a.valid_from || a.created_at)}</td>
                          <td className="py-1.5 pr-2">{day(a.valid_to || a.revoked_at)}</td>
                          <td className="py-1.5 pr-2"><Badge variant="outline" className={`text-[10px] ${STATUS_CLS[a.status] || ""}`}>{statusLabel(a.status)}</Badge></td>
                          <td className="py-1.5 pr-2">{a.created_by_name || "—"}</td>
                          <td className="py-1.5">{a.approved_by_name || "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <section>
              <h3 className="font-medium mb-2">{t("wp01.permissions.memberships")}</h3>
              {(data.project_memberships || []).length === 0 ? (
                <p className="text-xs text-muted-foreground" data-testid="permissions-no-memberships">{t("wp01.permissions.noMemberships")}</p>
              ) : (
                <table className="w-full text-xs" data-testid="permissions-memberships">
                  <thead className="text-muted-foreground">
                    <tr className="text-left">
                      <th className="py-1 pr-2">{t("wp01.permissions.scope")}</th>
                      <th className="py-1 pr-2">{t("wp01.permissions.roleInProject")}</th>
                      <th className="py-1 pr-2">{t("wp01.permissions.from")}</th>
                      <th className="py-1 pr-2">{t("wp01.permissions.to")}</th>
                      <th className="py-1">{t("wp01.permissions.status")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.project_memberships.map((m, i) => (
                      <tr key={`${m.project_id}-${i}`} className="border-t border-border">
                        <td className="py-1.5 pr-2">{[m.project_code, m.project_name].filter(Boolean).join(" · ") || m.project_id}</td>
                        <td className="py-1.5 pr-2">{t(`users.roles.${String(m.role_in_project || "").toLowerCase()}`, m.role_in_project)}</td>
                        <td className="py-1.5 pr-2">{day(m.from_date)}</td>
                        <td className="py-1.5 pr-2">{day(m.to_date)}</td>
                        <td className="py-1.5">{m.active ? t("wp01.permissions.active") : t("wp01.permissions.inactive")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>
            <p className="text-xs text-muted-foreground">{t("wp01.permissions.changeHint")}</p>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
