import { StatusBadge } from "./Badge";
import { formatTableDateTime } from "../tableDates";
import { ceisaResponseTimestamp, formatCeisaResponse } from "../ceisaResponse";
import { shipmentLabels } from "../shipmentLabels";
import Badge from "./Badge";
import { OVERSIZED_LABEL, captureTimestamp, isOversized } from "../capturePhotos";

export { captureTimestamp };

export const CEISA_TIME_COLUMN = "Waktu Response CEISA";
export function awbPieceColumns(warehouse) {
  const labels = shipmentLabels(warehouse);
  return [
    "#", "MAWB", "HAWB", warehouse === "cas" ? "BC11" : "Nomor AJU", "Pieces", labels.clearanceType,
    labels.pjtCode, "Origin", "Destination", "Status", "Waktu X-ray (WIB)", "STATUS CEISA",
    "CEISA Response", CEISA_TIME_COLUMN,
  ];
}
export const AWB_PAGE_SIZES = [10, 25, 50];

export default function AwbPieceCells({ item, manifest, warehouse, number, onOpen, fallbackNomorAju, children }) {
  const captured = captureTimestamp(item);
  const documentNumber = warehouse === "cas" ? item.bc11 : manifest?.data?.nomor_aju || fallbackNomorAju;
  return <>
    <td className="muted">{number}</td>
    <td><button type="button" className="awb-number" onClick={(event) => {
      event.stopPropagation();
      onOpen();
    }}>{item.awb_number || "—"}</button></td>
    <td>{item.hawb_number ?? "—"}</td>
    <td>{documentNumber || "—"}</td>
    <td>{item.part != null ? `${item.part} / ${item.total ?? "—"}` : "—"}</td>
    <td>{item.clearance_types?.join(", ") || "—"}</td>
    <td>{item.pjt_code || "—"}</td>
    <td title={manifest?.status === "unavailable" ? "Manifest tidak tersedia" : undefined}>{manifest ? (manifest.data?.origin ?? "—") : "…"}</td>
    <td>{warehouse === "bgd" ? "IDCGK" : manifest ? manifest.data?.destination || "—" : "…"}</td>
    <td>{item.status ? <span className="awb-status-badges">
      <StatusBadge status={item.status}>{item.status === "PAIRED" ? "COMPLETE" : item.status}</StatusBadge>
      {isOversized(item) && <Badge tone="info">{OVERSIZED_LABEL}</Badge>}
    </span> : "—"}</td>
    <td>{Number.isFinite(captured) ? formatTableDateTime(captured) : "—"}</td>
    <td>{item.status ? <StatusBadge status={(item.status_ceisa ?? "queued").toUpperCase()} /> : "—"}</td>
    <td>{formatCeisaResponse(item) || "—"}</td>
    {children}
    <td>{ceisaResponseTimestamp(item) || "—"}</td>
  </>;
}
