// BGD calls these fields "Tipe Shipment" and "Kode Gudang"; other warehouses keep the original names.
export function shipmentLabels(warehouse) {
  return warehouse === "bgd"
    ? { clearanceType: "Tipe Shipment", pjtCode: "Kode Gudang" }
    : { clearanceType: "Clearance Type", pjtCode: "Kode PJT" };
}
