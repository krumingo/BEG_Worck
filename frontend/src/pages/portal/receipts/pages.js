// RC90 WP-08 — the same components as routes (App.js, between the WP-08 anchors).
import { useNavigate, useSearchParams } from "react-router-dom";
import { MyMoney, MyReceipts, ReceiptCapture } from "./index";

const LIST = "/portal/receipts";
const NEW = "/portal/receipts/new";

/** /portal/receipts/new?project_id=<id>&request_id=<id> — opened from a project or a request
 *  (the names of the WP-02 buttons; the short project / request work too). */
export function NewReceiptPage() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const id = (name) => params.get(`${name}_id`) || params.get(name) || null;
  return <ReceiptCapture projectId={id("project")} requestId={id("request")}
    onDone={() => navigate(LIST)} onCancel={() => navigate(-1)} />;
}
export function MyReceiptsPage() {
  const navigate = useNavigate();
  const id = useSearchParams()[0].get("id");
  return <MyReceipts key={id || "all"} openId={id} onNew={() => navigate(NEW)} onMoney={() => navigate("/portal/money")} />;
}
export function AccountableMoneyPage() {
  const navigate = useNavigate();
  return <MyMoney onNew={() => navigate(NEW)} />;
}
