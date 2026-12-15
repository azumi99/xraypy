import assert from "node:assert/strict";
import { test } from "node:test";
import { shipmentLabels } from "./shipmentLabels.js";

test("only BGD uses the shipment and warehouse code labels", () => {
  assert.deepEqual(shipmentLabels("bgd"), { clearanceType: "Tipe Shipment", pjtCode: "Kode Gudang" });
  for (const warehouse of ["cas", "all", undefined]) {
    assert.deepEqual(shipmentLabels(warehouse), { clearanceType: "Clearance Type", pjtCode: "Kode PJT" });
  }
});
