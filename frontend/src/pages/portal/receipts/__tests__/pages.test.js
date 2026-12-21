/** RC90 WP-08 — the address of the WP-02 buttons (…/new?project_id=…) opens the form of that project. */
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";

let mockQuery = "";
const mockNavigate = jest.fn();
// jest 27 cannot load react-router-dom 7 (see MyMoneyPage.wp01.test.js)
jest.mock("react-router-dom", () => ({ useNavigate: () => mockNavigate, useSearchParams: () => [new URLSearchParams(mockQuery)] }), { virtual: true });
jest.mock("../index", () => ({
  ReceiptCapture: ({ projectId, requestId }) => <p data-testid="capture">{JSON.stringify([projectId, requestId])}</p>,
  MyReceipts: ({ onNew, onMoney }) => <><button type="button" onClick={onNew}>new</button><button type="button" onClick={onMoney}>money</button></>,
  MyMoney: () => null,
}));

// eslint-disable-next-line import/first
import { MyReceiptsPage, NewReceiptPage } from "../pages";

test.each([["project_id=p1&request_id=r1", '["p1","r1"]'], ["project=p1", '["p1",null]'], ["", "[null,null]"]])("?%s", (query, seen) => {
  mockQuery = query;
  render(<NewReceiptPage />);
  expect(screen.getByTestId("capture")).toHaveTextContent(seen);
});

test("„Разходи“ leads to a new receipt and to the company money", () => {
  render(<MyReceiptsPage />);
  fireEvent.click(screen.getByText("new"));
  fireEvent.click(screen.getByText("money"));
  expect(mockNavigate.mock.calls).toEqual([["/portal/receipts/new"], ["/portal/money"]]);
});
