/**
 * RC90 fix-03d — „Без връзка, данни от <дата и час>“: the lists on this screen come from the phone
 * (lib/offline/snapshot.js). When the connection is back, the screen loads again by itself.
 */
import { useEffect, useRef } from "react";
import { CloudOff } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useKeptAt } from "@/lib/offline";
import { connectivityStore, isOffline } from "@/lib/pwa/connectivity";
import { useStore } from "@/lib/pwa/store";
import { Notice } from "./ui";
import { when } from "./OfflineReports";

/** The oldest of these slots that is shown from the phone, or null. */
export function useKept(slots) {
  const at = useKeptAt();
  const times = slots.map((s) => at[s]).filter(Boolean);
  return times.length ? Math.min(...times) : null;
}

export default function KeptData({ slots, onBack, children }) {
  const { t, i18n } = useTranslation();
  const at = useKept(slots);
  const off = isOffline(useStore(connectivityStore));
  const was = useRef(off);
  const back = useRef(onBack);
  back.current = onBack;
  useEffect(() => {
    if (at && was.current && !off && back.current) back.current();
    was.current = off;
  }, [off, at]);
  if (!at) return null;
  return (
    <Notice tone="warn" testId="kept-data">
      <p className="flex items-center gap-2 font-semibold"><CloudOff className="h-4 w-4 shrink-0" aria-hidden />{t("wp03.offline.kept", { at: when(at, i18n?.language) })}</p>
      {children}
    </Notice>
  );
}
