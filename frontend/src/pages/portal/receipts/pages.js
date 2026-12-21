// RC90 WP-08 — the same components as routes (App.js, between the WP-08 anchors).
import { useNavigate, useSearchParams } from "react-router-dom";
import { MyMoney, MyReceipts, ReceiptCapture } from "./index";

const LIST = "/portal/receipts";
const NEW = "/portal/receipts/new";

/** /portal/receipts/new?project=<id>&request=<id> — opened from a project or a request. */
export function NewReceiptPage() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  return <ReceiptCapture projectId={params.get("project")} requestId={params.get("request")}
    onDone={() => navigate(LIST)} onCancel={() => navigate(-1)} />;
}
export function MyReceiptsPage() {
  const navigate = useNavigate();
  return <MyReceipts onNew={() => navigate(NEW)} />;
}
export function AccountableMoneyPage() {
  const navigate = useNavigate();
  return <MyMoney onNew={() => navigate(NEW)} />;
}
