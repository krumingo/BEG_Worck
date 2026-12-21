/**
 * RC90 WP-14 — the menu icon of „Одобрения“ with the number that waits for me (blue: to decide,
 * green: approved and still not executed). The number comes from the server (GET /approvals/count)
 * and is only a hint: no number is shown when it cannot be read.
 */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { ClipboardCheck } from "lucide-react";
import API from "@/lib/api";
import { CHANGED_EVENT } from "@/lib/approvals";

const EVERY_MS = 120000;
const NONE = { count: 0, approved: 0 };

export default function ApprovalsNavIcon({ className = "" }) {
  const { t } = useTranslation();
  const [n, setN] = useState(NONE);

  useEffect(() => {
    let live = true;
    const load = async () => {
      if (document.hidden) return;
      try {
        const res = await API.get("/approvals/count");
        if (live) setN({ count: Number(res?.data?.count) || 0, approved: Number(res?.data?.approved) || 0 });
      } catch { if (live) setN(NONE); }
    };
    load();
    const timer = setInterval(load, EVERY_MS);
    window.addEventListener(CHANGED_EVENT, load);
    return () => { live = false; clearInterval(timer); window.removeEventListener(CHANGED_EVENT, load); };
  }, []);

  const shown = n.count || n.approved;
  return (
    <span className="relative inline-flex shrink-0">
      <ClipboardCheck className={className} />
      {shown > 0 && (
        <span data-testid="approvals-badge" title={t(n.count ? "wp14.badge.waiting" : "wp14.badge.approved", { n: shown })}
          className={`absolute -right-2 -top-2 min-w-[16px] rounded-full px-1 text-center text-[10px] font-bold leading-4 text-white ${n.count ? "bg-blue-600" : "bg-emerald-600"}`}>
          {shown > 99 ? "99+" : shown}
        </span>
      )}
    </span>
  );
}
