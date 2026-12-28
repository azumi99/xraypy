import { StatusBadge } from "./Badge";
import { formatTableDateTime } from "../tableDates";
import { ceisaResponseTimestamp, formatCeisaResponse } from "../ceisaResponse";
import { shipmentLabels } from "../shipmentLabels";
import { captureTimestamp } from "../capturePhotos";

export { captureTimestamp };

export const CEISA_TIME_COLUMN = "Waktu Response CEISA";
export const AWB_PJT_CODE_COLUMN = "KODE PPJK/PJT";
export function awbPieceColumns(warehouse) {
  const labels = shipmentLabels(warehouse);
  return [
    "#", "MAWB", "HAWB", "BC11", "Pieces", labels.clearanceType,
    warehouse === "bgd" ? labels.pjtCode : AWB_PJT_CODE_COLUMN,
    "Origin", "Destination", "Status", "Waktu X-ray (WIB)", "STATUS CEISA",
    "CEISA Response", CEISA_TIME_COLUMN,
  ];
}
export const AWB_PAGE_SIZES = [10, 25, 50];

// CAS reads BC11 from its PLP tables (item.bc11); BGD has it on the manifest row.
export function awbBc11(item, manifest, warehouse) {
  if (warehouse === "cas") return item.bc11;
  return manifest?.status === "found" ? String(manifest.data?.bc11 ?? "").trim() : "";
}

export default function AwbPieceCells({ item, manifest, warehouse, number, onOpen, children }) {
  const captured = captureTimestamp(item);
  return <>
    <td className="muted">{number}</td>
    <td><button type="button" className="awb-number" onClick={(event) => {
      event.stopPropagation();
      onOpen();
    }}>{item.awb_number || "—"}</button></td>
    <td>{item.hawb_number ?? "—"}</td>
    <td>{awbBc11(item, manifest, warehouse) || "—"}</td>
    <td>{item.part != null ? `${item.part} / ${item.total ?? "—"}` : "—"}</td>
    <td>{item.clearance_types?.join(", ") || "—"}</td>
    <td>{item.pjt_code || "—"}</td>
    <td title={manifest?.status === "unavailable" ? "Manifest tidak tersedia" : undefined}>{manifest ? (manifest.data?.origin ?? "—") : "…"}</td>
    <td>{warehouse === "bgd" ? "IDCGK" : manifest ? manifest.data?.destination || "—" : "…"}</td>
    <td>{item.status ? <StatusBadge status={item.status}>{item.status === "PAIRED" ? "COMPLETE" : item.status}</StatusBadge> : "—"}</td>
    <td>{Number.isFinite(captured) ? formatTableDateTime(captured) : "—"}</td>
    <td>{item.status ? <StatusBadge status={(item.status_ceisa ?? "queued").toUpperCase()} /> : "—"}</td>
    <td>{formatCeisaResponse(item) || "—"}</td>
    {children}
    <td>{ceisaResponseTimestamp(item) || "—"}</td>
  </>;
}
