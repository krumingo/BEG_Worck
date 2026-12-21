/**
 * RC90 fix-01 (BOT2-10, Р128) — a receipt on the site is a quantity: the form neither shows
 * nor sends a price. A receipt into the warehouse keeps its price field (Р32).
 */
import React, { act } from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";

jest.mock("@/lib/warehouseCanonicalApi", () => {
  const ACTIONS = Object.freeze({
    RECEIVE_FROM_SUPPLIER: "receive_from_supplier",
    RECEIVE_FROM_SUPPLIER_TO_PROJECT: "receive_from_supplier_to_project",
    RESERVE: "reserve",
    RELEASE_RESERVATION: "release_reservation",
    DISPATCH_WAREHOUSE_TO_PROJECT: "dispatch_warehouse_to_project",
    ACCEPT_PROJECT_DELIVERY: "accept_project_delivery",
    TRANSFER_PROJECT_TO_WAREHOUSE: "transfer_project_to_warehouse",
    TRANSFER_PROJECT_TO_PROJECT: "transfer_project_to_project",
    TRANSFER_WAREHOUSE_TO_WAREHOUSE: "transfer_warehouse_to_warehouse",
    CONSUME_TO_SMR: "consume_to_smr",
    RETURN_TO_SUPPLIER: "return_to_supplier",
    WRITE_OFF: "write_off",
    REVISION_ADJUSTMENT: "revision_adjustment",
    QUARANTINE_ENTRY: "quarantine_entry",
    QUARANTINE_RELEASE: "quarantine_release",
  });
  return {
    ACTIONS,
    LOCATION_TYPES: {
      CENTRAL_WAREHOUSE: "central_warehouse", SMALL_WAREHOUSE: "small_warehouse",
      PROJECT: "project", SUBPROJECT: "subproject", PERSON: "person",
      VEHICLE: "vehicle", SUPPLIER: "supplier", IN_TRANSIT: "in_transit",
      UNRESOLVED: "unresolved",
    },
    STATES: { FREE: "free", RESERVED: "reserved", QUARANTINE: "quarantine",
              IN_TRANSIT: "in_transit", UNRESOLVED: "unresolved" },
    postMovement: jest.fn(),
    readBalance: jest.fn(),
    readHistory: jest.fn(),
    readIntegrityWarnings: jest.fn(),
    readStock: jest.fn(),
    readMigrationReadiness: jest.fn(),
  };
});

let mockRole = "Admin";
jest.mock("@/contexts/AuthContext", () => ({
  __esModule: true,
  useAuth: () => ({ user: { id: "u-1", role: mockRole }, loading: false }),
}));

import CanonicalWarehousePage from "@/pages/CanonicalWarehousePage";
import * as api from "@/lib/warehouseCanonicalApi";

beforeEach(() => {
  jest.clearAllMocks();
  api.postMovement.mockResolvedValue({ movement_id: "mv-1", replay: false, envelope: {} });
  api.readBalance.mockResolvedValue({ balances: [] });
  api.readHistory.mockResolvedValue({ rows: [] });
  api.readIntegrityWarnings.mockResolvedValue({ warnings: [], fresh_at: "t" });
});

const PRICE = "Единична стойност (при вход)";

function formFor(action) {
  render(<CanonicalWarehousePage />);
  act(() => { fireEvent.click(screen.getByTestId("wh-tab-commands")); });
  act(() => { fireEvent.change(screen.getByTestId("wh-action-select"), { target: { value: action } }); });
}

describe("BOT2-10 no price on a site receipt", () => {
  it("drops a price typed before the action was changed", async () => {
    formFor("receive_from_supplier");
    expect(screen.getByText(PRICE)).toBeInTheDocument();
    const inputs = document.querySelectorAll(".wh-form input");
    act(() => {
      fireEvent.change(inputs[0], { target: { value: "item-1" } });
      fireEvent.change(inputs[2], { target: { value: "4" } });
      fireEvent.change(inputs[3], { target: { value: "100" } });     // the price
    });
    act(() => { fireEvent.change(screen.getByTestId("wh-action-select"),
                                  { target: { value: "receive_from_supplier_to_project" } }); });
    expect(screen.queryByText(PRICE)).toBeNull();
    act(() => { fireEvent.click(screen.getByText("Запиши движение")); });
    await waitFor(() => expect(api.postMovement).toHaveBeenCalledTimes(1));
    const sent = api.postMovement.mock.calls[0][0];
    expect(sent.action).toBe("receive_from_supplier_to_project");
    expect(sent.quantity).toBe("4");
    expect(sent).not.toHaveProperty("unit_value");
  });

  it("a receipt into the warehouse still sends its price", async () => {
    formFor("receive_from_supplier");
    const inputs = document.querySelectorAll(".wh-form input");
    act(() => {
      fireEvent.change(inputs[0], { target: { value: "item-1" } });
      fireEvent.change(inputs[2], { target: { value: "4" } });
      fireEvent.change(inputs[3], { target: { value: "12.5" } });
    });
    act(() => { fireEvent.click(screen.getByText("Запиши движение")); });
    await waitFor(() => expect(api.postMovement).toHaveBeenCalledTimes(1));
    expect(api.postMovement.mock.calls[0][0].unit_value).toBe("12.5");
  });
});
