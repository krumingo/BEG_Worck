// RC90 WP-06 — pieces the driver screens share (FLOW-037 §3.2, Р187, Р188, Р192).
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { FileWarning, Loader2, Navigation } from "lucide-react";
import { useAuth } from "@/contexts/AuthContext";
import { getMedia, MediaThumb, MediaUploader } from "@/components/media";
import {
  fileIdOf, fmtQty, hoursMinutes, knownProjects, mapsUrl, myProjects, projectLabel, rememberProjects, tripsApi,
} from "@/lib/portal/deliveries";
import { Button } from "@/components/ui/button";
import { Notice, Pill, PortalScreen, routeExists } from "../delivery/ui";
import { useSend } from "../delivery/hooks";

export const TODAY_PATH = "/portal/driver";

/** Screens of other packages the driver's cards lead to: "📷 Снимай фактура" (WP-08, Р192(3)),
 * "Колата" (WP-11, Р193), "Проблем" (WP-16). While the package is not in the build (its path is
 * not in ROUTE_TEMPLATES) the card says so instead of opening an empty page. */
export const DRIVER_LINKS = Object.freeze({
  capture: "/portal/receipts/new", car: "/portal/car", problem: "/portal/problem",
});
export const driverLink = (key) => (routeExists(DRIVER_LINKS[key]) ? DRIVER_LINKS[key] : null);

/** Only the driver's own screens: anyone else gets one line instead of a row of refusals. */
export function DriverOnly({ title, children }) {
  const { t } = useTranslation();
  const { user } = useAuth();
  if (user && user.role !== "Driver") {
    return <PortalScreen title={title} testId="driver-only"><Notice tone="warn">{t("wp06.driver_only")}</Notice></PortalScreen>;
  }
  return children;
}

/** Object names (and addresses where the driver is on the team) for project ids. */
export function useProjectNames(rows) {
  const { t } = useTranslation();
  const [names, setNames] = useState(() => knownProjects());
  useEffect(() => { if (rows) setNames({ ...rememberProjects(rows) }); }, [rows]);
  useEffect(() => {
    let live = true;
    myProjects().then((ps) => { if (live) setNames({ ...rememberProjects(ps) }); }).catch(() => {});
    return () => { live = false; };
  }, []);
  return { names, label: (id, row) => projectLabel(id, names, t, row), address: (id, row) => (row && row.address_text) || (names[id] || {}).address || "" };
}

export function NavigateLink({ address, testId }) {
  const { t } = useTranslation();
  const href = mapsUrl(address);
  if (!href) return null;
  return <a href={href} target="_blank" rel="noopener noreferrer" data-testid={testId}
    className="mt-2 inline-flex min-h-[44px] items-center gap-2 rounded-xl border border-border px-4 text-sm font-medium text-foreground">
    <Navigation className="h-4 w-4 text-primary" />{t("wp06.trip.navigate")}</a>;
}

const LOAD_TONE = { ok: "ok", part: "warn", miss: "bad", dmg: "bad", wrong: "bad" };
export function LoadPill({ line }) {
  const { t } = useTranslation();
  if (line.load_status == null) return <Pill testId={`load-${line.line_id}`}>{t("wp06.load.unmarked")}</Pill>;
  const qty = Number(line.qty_loaded) > 0 ? ` · ${fmtQty(line.qty_loaded)}` : "";
  return <Pill tone={LOAD_TONE[line.load_status]} testId={`load-${line.line_id}`}>{t(`wp06.load.${line.load_status}`)}{qty}</Pill>;
}

export function useDuration() {
  const { t } = useTranslation();
  return (min) => { const { h, m } = hoursMinutes(min); return t("wp06.hm", { h, m: String(m).padStart(2, "0") }); };
}

/**
 * The invoice photo of a trip (Р188(3)): the shared uploader keeps the file, then its id goes to
 * POST /deliveries/{trip}/invoice. When only the second step fails the photo is already kept —
 * "Опитай пак" sends the same id, nothing is photographed again.
 */
export function InvoicePhoto({ trip, onSaved, label, compact = true, testId = "invoice-photo" }) {
  const { t } = useTranslation();
  const { run, busy, error } = useSend(t);
  const [pending, setPending] = useState([]);
  const [uploadError, setUploadError] = useState(null);
  const save = async (ids) => {
    setPending(ids);
    setUploadError(null);
    const r = await run("invoice", tripsApi.url(trip.id, "invoice"), { file_ids: ids });
    if (r) { setPending([]); await onSaved(r.trip); }
  };
  return (
    <div>
      <MediaUploader contextType="delivery" contextId={trip.id} category="receipt" multiple compact={compact} showList={false}
        label={label || t("wp06.trip.invoice")} disabled={busy === "invoice"} testId={testId}
        className={compact ? "" : "[&>button]:w-full"} onUploaded={(rows) => save([...pending, ...rows.map(fileIdOf).filter(Boolean)])}
        onError={(message) => setUploadError(message)} />
      {uploadError && <p className="mt-2 text-sm text-red-300" role="alert">{uploadError}</p>}
      {error && <div className="mt-2 flex items-center gap-2 text-sm text-red-300" role="alert"><FileWarning className="h-4 w-4 shrink-0" />
        <span className="flex-1">{error.text}</span>
        <Button variant="outline" onClick={() => save(pending)} data-testid={`${testId}-retry`}>{t("wp06.retry")}</Button></div>}
    </div>
  );
}

/** A kept photo by its file id (the row, then the bytes with the session). */
export function FileThumb({ fileId, className = "h-24 w-24" }) {
  const [row, setRow] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    getMedia(fileId).then((r) => live && setRow(r)).catch(() => live && setFailed(true));
    return () => { live = false; };
  }, [fileId]);
  if (row) return <MediaThumb item={row} className={className} />;
  return <div className={`${className} flex items-center justify-center rounded-lg border border-border bg-muted`} data-testid={`thumb-${fileId}`}>
    {failed ? <FileWarning className="h-5 w-5 text-muted-foreground" /> : <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />}</div>;
}
