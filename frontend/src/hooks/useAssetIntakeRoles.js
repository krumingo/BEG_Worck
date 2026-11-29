import { useEffect, useState } from "react";
import API from "@/lib/api";
import { assetIntakeDependsOnSetting } from "@/lib/screenAccess";

/**
 * FIX-PERM-02 (R98): the company setting "кой може да заскладява"
 * (GET /settings/asset-intake-roles, readable by every signed-in user).
 * Loaded only for roles whose answer depends on it (lib/screenAccess.js,
 * mirror of assets_intake_pending._can_submit); null otherwise or on error,
 * which canSubmitAssetIntake treats as "not enabled".
 */
export default function useAssetIntakeRoles(role) {
  const [intakeRoles, setIntakeRoles] = useState(null);
  useEffect(() => {
    if (!assetIntakeDependsOnSetting(role)) { setIntakeRoles(null); return undefined; }
    let alive = true;
    API.get("/settings/asset-intake-roles")
      .then((r) => { if (alive) setIntakeRoles(r.data || null); })
      .catch(() => { if (alive) setIntakeRoles(null); });
    return () => { alive = false; };
  }, [role]);
  return intakeRoles;
}
