/**
 * FIX-PERM-03 (R20): the Accountant reads the offer version history company-wide
 * (offer_versions.list_offer_versions / get_offer_version) — the panel is shown read-only:
 * the list and "Преглед", no "Запази версия" and no "Възстанови".
 * FIX-PERM-04 (R67): readOnly now follows the server WRITE rule (require_money_write:
 * Owner/Admin/Accountant) - the SiteManager gets readOnly, the Accountant does not.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";

const mockGet = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) } }));
jest.mock("sonner", () => ({ __esModule: true, toast: { success: jest.fn(), error: jest.fn() } }));

import OfferVersionsPanel from "@/components/OfferVersionsPanel";

const VERSIONS = { items: [
  { id: "v2", version_number: 2, created_at: "2026-11-20T10:00:00Z", created_by_name: "A B" },
  { id: "v1", version_number: 1, created_at: "2026-11-19T10:00:00Z", created_by_name: "A B" },
], total: 2 };

beforeEach(() => {
  mockGet.mockReset();
  mockPost.mockReset();
  mockGet.mockResolvedValue({ data: VERSIONS });
});

test("readOnly: the list and preview, no save and no restore", async () => {
  render(<OfferVersionsPanel offerId="o-1" readOnly />);
  await waitFor(() => expect(screen.getByTestId("version-item-1")).toBeInTheDocument());
  expect(mockGet).toHaveBeenCalledWith("/offers/o-1/versions");
  expect(screen.getAllByText("Преглед")).toHaveLength(2);
  expect(screen.queryByTestId("save-version-btn")).toBeNull();
  expect(screen.queryByText("Възстанови")).toBeNull();
  expect(mockPost).not.toHaveBeenCalled();
});

test("default (Admin / Owner / Accountant): save and restore stay", async () => {
  render(<OfferVersionsPanel offerId="o-1" />);
  await waitFor(() => expect(screen.getByTestId("version-item-1")).toBeInTheDocument());
  expect(screen.getByTestId("save-version-btn")).toBeInTheDocument();
  expect(screen.getAllByText("Възстанови")).toHaveLength(2);
});
