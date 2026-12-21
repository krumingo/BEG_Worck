import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("react-i18next", () => ({ useTranslation: () => ({ t: (k) => k }) }));
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true,
  default: { get: jest.fn(), post: (...a) => mockPost(...a), put: jest.fn(), patch: jest.fn() } }));

/* eslint-disable import/first */
import OfferAcceptDialog, { signedPdfProblem } from "@/components/OfferAcceptDialog";
/* eslint-enable import/first */

const t = (k) => k;
const pdf = () => new File(["%PDF-1.4"], "signed.pdf", { type: "application/pdf" });
const offer = { id: "o1", offer_no: "OFF-1", version: 2 };

function open(extra = {}) {
  const props = { offer, open: true, onOpenChange: jest.fn(), onAccepted: jest.fn(), ...extra };
  render(<OfferAcceptDialog {...props} />);
  return props;
}

describe("BOT4-20 accept only with the signed PDF", () => {
  beforeEach(() => mockPost.mockReset());

  test("what counts as the signed PDF", () => {
    expect(signedPdfProblem(null, t)).toBe("wp12.offerAccept.fileRequired");
    expect(signedPdfProblem(new File(["x"], "a.jpg", { type: "image/jpeg" }), t)).toBe("wp12.offerAccept.pdfOnly");
    expect(signedPdfProblem({ type: "application/pdf", size: 11 * 1024 * 1024 }, t)).toBe("wp12.offerAccept.tooBig");
    expect(signedPdfProblem(pdf(), t)).toBeNull();
  });

  test("no file → no accept; a photo → refused before any call", () => {
    open();
    expect(screen.getByTestId("offer-accept-submit")).toBeDisabled();
    fireEvent.change(screen.getByTestId("offer-accept-file"),
      { target: { files: [new File(["x"], "a.jpg", { type: "image/jpeg" })] } });
    fireEvent.click(screen.getByTestId("offer-accept-submit"));
    expect(screen.getByTestId("offer-accept-error")).toHaveTextContent("wp12.offerAccept.pdfOnly");
    expect(mockPost).not.toHaveBeenCalled();
  });

  test("uploads without a project link, then accepts; a retry does not upload again", async () => {
    mockPost
      .mockResolvedValueOnce({ data: { id: "m1", file_id: "m1" } })
      .mockRejectedValueOnce({ response: { status: 409, data: { detail: { message: "Сменена е" } } } })
      .mockResolvedValueOnce({ data: {} });
    const props = open();
    fireEvent.change(screen.getByTestId("offer-accept-file"), { target: { files: [pdf()] } });
    fireEvent.click(screen.getByTestId("offer-accept-submit"));
    expect(await screen.findByTestId("offer-accept-error")).toHaveTextContent("Сменена е");
    expect(props.onAccepted).not.toHaveBeenCalled();
    const [url, form] = mockPost.mock.calls[0];
    expect(url).toBe("/media/upload");
    expect(form.get("context_type")).toBeNull();       // the team of the project must not see prices
    fireEvent.click(screen.getByTestId("offer-accept-submit"));
    await waitFor(() => expect(props.onAccepted).toHaveBeenCalled());
    expect(mockPost).toHaveBeenCalledTimes(3);
    expect(mockPost.mock.calls[2][0]).toBe("/offers/o1/accept");
    expect(mockPost.mock.calls[2][1]).toEqual({ approval_method: "signed_pdf", evidence_file_id: "m1" });
    expect(mockPost.mock.calls[2][2].headers["Idempotency-Key"]).toBeTruthy();
  });
});
