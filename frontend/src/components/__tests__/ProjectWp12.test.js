/**
 * RC90 WP-12 — the project page pieces:
 *   Р184       the site card: „📍 Навигация“, „Обади се“ only when the server sent the contact;
 *              the info panel never sends the hidden contact back (a save cannot clear it);
 *   FLOW-001   pause / resume / financial close are Owner/Admin buttons; resume needs every check;
 *   FLOW-004   act layers are sent only when filled in; „Фактурирай“ / „Сторно“ per act state;
 *   FLOW-007   „Кой плаща“ is editable only while the change is not in a client offer.
 */
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("react-router-dom", () => ({ __esModule: true,
  useParams: () => ({ projectId: "p1" }), useNavigate: () => jest.fn() }), { virtual: true });
jest.mock("react-i18next", () => ({ __esModule: true, useTranslation: () => ({ t: (k) => k }) }));
const mockGet = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: jest.fn(), patch: jest.fn() } }));

/* eslint-disable import/first */
import { SiteCardView } from "@/components/ProjectSiteCard";
import ProjectLifecycleBar, { CloseCheckList, pauseFormMissing, statusLabel, RESUME_CHECKS } from "@/components/ProjectLifecycleBar";
import { ChangesTable } from "@/components/ProjectChangesPanel";
import { siteFormFrom, sitePayload } from "@/components/ProjectInfoPanel";
import { actLayerPayload, clientActActions } from "@/pages/ProjectOperationsPage";
/* eslint-enable import/first */

const t = (k) => k;
beforeEach(() => { mockGet.mockReset(); mockPost.mockReset(); });

describe("Р184 site card", () => {
  const base = { address_text: "ул. Измислена 1", access_notes: "ключ при охраната",
    navigation_url: "https://www.google.com/maps/dir/?api=1&destination=42.1,23.2" };

  test("the worker sees address, access and navigation — never the contact", () => {
    render(<SiteCardView t={t} card={{ ...base, contact: null, contact_hidden: true }} />);
    expect(screen.getByTestId("site-navigate").getAttribute("href")).toBe(base.navigation_url);
    expect(screen.getByTestId("site-access")).toHaveTextContent("ключ при охраната");
    expect(screen.getByTestId("site-contact-hidden")).toBeInTheDocument();
    expect(screen.queryByTestId("site-call")).not.toBeInTheDocument();
  });

  test("the technician gets „Обади се“ with a tel: link", () => {
    render(<SiteCardView t={t} card={{ ...base, contact_hidden: false,
      contact: { name: "Лице Тестово", phone: "+000 1", tel_url: "tel:+0001", source: "site" } }} />);
    expect(screen.getByTestId("site-call").getAttribute("href")).toBe("tel:+0001");
    expect(screen.getByTestId("site-contact")).toHaveTextContent("Лице Тестово");
  });

  test("the info panel does not send a contact the user was not shown", () => {
    const hidden = { contact_hidden: true, site_location: { lat: 42.1, lng: 23.2 } };
    const out = sitePayload(siteFormFrom(hidden), hidden);
    expect(out).toEqual({ site_location: { lat: 42.1, lng: 23.2 }, site_access_notes: "" });
    const shown = { site_contact_name: "А", site_contact_phone: "+000" };
    const out2 = sitePayload({ ...siteFormFrom(shown), lat: "", lng: "" }, shown);
    expect(out2.site_location).toEqual({});                       // empty clears the coordinates
    expect(out2.site_contact_phone).toBe("+000");
  });
});

describe("FLOW-001 statuses", () => {
  test("labels in Bulgarian keys; unknown status shown as it is", () => {
    expect(statusLabel((k) => (k === "wp12.status.Paused" ? "Временно спрян" : k), "Paused")).toBe("Временно спрян");
    expect(statusLabel(t, "Weird")).toBe("Weird");
  });

  test("only Owner / Admin get the lifecycle buttons", () => {
    const { container } = render(<ProjectLifecycleBar project={{ id: "p1", status: "Active" }} role="SiteManager" />);
    expect(container).toBeEmptyDOMElement();
    render(<ProjectLifecycleBar project={{ id: "p1", status: "Active" }} role="Admin" />);
    expect(screen.getByTestId("project-pause-btn")).toBeInTheDocument();
  });

  test("a pause needs reason, who asked, party, date and the resume condition", () => {
    const form = { reason: "x", requested_by: "", responsible_party: "client", scope: "part",
      scope_note: "", pause_date: "2026-12-20", resume_condition: "" };
    expect(pauseFormMissing(form).sort()).toEqual(["requested_by", "resume_condition", "scope_note"]);
  });

  test("resume: refused on the screen until every check is ticked, then one keyed POST", async () => {
    mockPost.mockResolvedValue({ data: { id: "p1", status: "Active" } });
    const onDone = jest.fn();
    render(<ProjectLifecycleBar project={{ id: "p1", status: "Paused" }} role="Owner" onDone={onDone} />);
    fireEvent.click(screen.getByTestId("project-resume-btn"));
    fireEvent.change(screen.getByTestId("lifecycle-reason"), { target: { value: "Има разрешение" } });
    fireEvent.click(screen.getByTestId("lifecycle-submit"));
    expect(screen.getByTestId("lifecycle-error")).toHaveTextContent("wp12.life.fillRequired");
    expect(mockPost).not.toHaveBeenCalled();
    RESUME_CHECKS.forEach((c) => fireEvent.click(screen.getByTestId(`resume-check-${c}`)));
    fireEvent.click(screen.getByTestId("lifecycle-submit"));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    const [url, body, cfg] = mockPost.mock.calls[0];
    expect(url).toBe("/projects/p1/resume");
    expect(Object.keys(body.checks).sort()).toEqual([...RESUME_CHECKS].sort());
    expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
  });

  test("financial close shows the blockers and stays disabled while any is open", async () => {
    mockGet.mockResolvedValue({ data: { can_close: false, blockers: [
      { kind: "receivable_open", label: "Неплатени фактури", count: 1, amount: 120 }],
      tracked: [], not_checked: [] } });
    render(<ProjectLifecycleBar project={{ id: "p1", status: "Completed" }} role="Admin" />);
    fireEvent.click(screen.getByTestId("project-finclose-btn"));
    expect(await screen.findByTestId("close-receivable_open")).toHaveTextContent("Неплатени фактури");
    expect(mockGet).toHaveBeenCalledWith("/projects/p1/financial-close-check");
    expect(screen.getByTestId("lifecycle-submit")).toBeDisabled();
  });
});

describe("FLOW-004 acts", () => {
  test("only the filled-in layers are sent", () => {
    expect(actLayerPayload({})).toEqual({});
    expect(actLayerPayload({ retention_percent: "5", retention_due_date: "2027-12-31",
      advance_offset_amount: "100", other_deductions: "", other_deductions_note: " " }))
      .toEqual({ retention_percent: 5, retention_due_date: "2027-12-31", advance_offset_amount: 100 });
  });

  test("invoice / reverse follow the act state", () => {
    expect(clientActActions({ status: "Draft" })).toEqual({ invoice: false, reverse: false });
    expect(clientActActions({ status: "Accepted" })).toEqual({ invoice: true, reverse: true });
    expect(clientActActions({ status: "Accepted", invoice_id: "i1" })).toEqual({ invoice: false, reverse: true });
    expect(clientActActions({ status: "Accepted", kind: "reversal" })).toEqual({ invoice: false, reverse: false });
    expect(clientActActions({ status: "Accepted", reversed_by_act_id: "a2" })).toEqual({ invoice: false, reverse: false });
  });
});

describe("BOT4-06 retention without a due date", () => {
  test("the close asks for the date of exactly that act", () => {
    const item = { act_type: "client_act", act_id: "a1", number: "A-1", amount: 50 };
    const check = { can_close: false, tracked: [], not_checked: [], blockers: [
      { kind: "retention_no_date", label: "Задържания без падеж", count: 1, amount: 50, items: [item] }] };
    const onSetDate = jest.fn();
    render(<CloseCheckList check={check} t={t} onSetDate={onSetDate} />);
    expect(screen.getByTestId("retention-save-a1")).toBeDisabled();
    fireEvent.change(screen.getByTestId("retention-date-a1"), { target: { value: "2027-12-31" } });
    fireEvent.click(screen.getByTestId("retention-save-a1"));
    expect(onSetDate).toHaveBeenCalledWith(item, "2027-12-31");
  });
});

describe("FLOW-007 changes", () => {
  const data = { payers: ["client", "beg", "tbd"], unassigned_payer: 1, items: [
    { id: "d1", title: "Нова стена", qty: 2, unit: "m2", payer: "tbd", change_status: "no_price" },
    { id: "d2", title: "В офертата", qty: 1, unit: "бр", payer: "client", change_status: "waiting_client",
      offer_id: "o1", offer_no: "OF-1", total_price: 50 }] };

  test("the payer is editable only outside a client offer; unassigned is counted", () => {
    render(<ChangesTable data={data} t={t} mayEdit onPatch={jest.fn()} />);
    expect(screen.getByTestId("changes-unassigned")).toHaveTextContent("1");
    expect(screen.getByTestId("change-payer-d1")).toBeInTheDocument();
    expect(screen.queryByTestId("change-payer-d2")).not.toBeInTheDocument();
  });

  test("a read-only role gets no controls", () => {
    render(<ChangesTable data={data} t={t} mayEdit={false} onPatch={jest.fn()} />);
    expect(screen.queryByTestId("change-authorize-d1")).not.toBeInTheDocument();
    expect(screen.queryByTestId("change-payer-d1")).not.toBeInTheDocument();
  });

  test("authorize asks the parent with the decision", () => {
    const onPatch = jest.fn();
    render(<ChangesTable data={data} t={t} mayEdit onPatch={onPatch} />);
    fireEvent.click(screen.getByTestId("change-authorize-d1"));
    expect(onPatch).toHaveBeenCalledWith(data.items[0], { decision: "authorized" });
  });

  // BOT4-32: the accepted additional offer is the written approval, so only the ✓ is offered
  test("a change approved by the client can be authorised but not rejected", () => {
    const row = { ...data.items[1], id: "d3", change_status: "approved" };
    render(<ChangesTable data={{ ...data, items: [row] }} t={t} mayEdit onPatch={jest.fn()} />);
    expect(screen.getByTestId("change-authorize-d3")).toBeInTheDocument();
    expect(screen.queryByTestId("change-reject-d3")).not.toBeInTheDocument();
  });
});
