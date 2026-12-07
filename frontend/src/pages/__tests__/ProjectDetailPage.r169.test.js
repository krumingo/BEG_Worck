/**
 * R169 PR-A №1 — the project page links to its Operations / Finance / Progress pages.
 * Operations and Finance are FinanceRoute screens (SEC-02): the links are shown to the
 * finance roles only; Progress to everyone who sees the project page.
 */
import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import { ProjectQuickLinks } from "@/pages/ProjectDetailPage";

// jest 27 cannot load react-router-dom 7 (see MasterDataRoute.test.js)
jest.mock("react-router-dom", () => ({ __esModule: true,
  useParams: () => ({}), useNavigate: () => jest.fn(), useLocation: () => ({ hash: "" }) }), { virtual: true });
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));

test("finance role: Операции, Финанси and Прогрес lead to the project's pages", () => {
  const navigate = jest.fn();
  render(<ProjectQuickLinks projectId="p1" seesFinance navigate={navigate} />);
  fireEvent.click(screen.getByTestId("link-operations"));
  fireEvent.click(screen.getByTestId("link-financial"));
  fireEvent.click(screen.getByTestId("link-progress"));
  expect(navigate.mock.calls.map(c => c[0])).toEqual([
    "/projects/p1/operations", "/projects/p1/financial", "/projects/p1/progress"]);
});

test("without finance rights only Прогрес is shown", () => {
  render(<ProjectQuickLinks projectId="p1" seesFinance={false} navigate={jest.fn()} />);
  expect(screen.queryByTestId("link-operations")).not.toBeInTheDocument();
  expect(screen.queryByTestId("link-financial")).not.toBeInTheDocument();
  expect(screen.getByTestId("link-progress")).toBeInTheDocument();
});
