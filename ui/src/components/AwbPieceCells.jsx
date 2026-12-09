import { StatusBadge } from "./Badge";
import { formatTableDateTime } from "../tableDates";
import { formatCeisaResponse } from "../ceisaResponse";

export const AWB_PIECE_COLUMNS = [
  "#", "MAWB", "HAWB", "Nomor AJU", "Pieces", "Clearance Type", "Origin", "Destination",
  "Status", "Waktu X-ray (WIB)", "STATUS CEISA", "CEISA Response",
];
export const AWB_PAGE_SIZES = [10, 25, 50];

export function captureTimestamp(item) {
  const parcel = item.parcel;
  return parcel?.crop_ref || parcel?.crop_ref_side ? Date.parse(parcel.created_at) : NaN;
}

export default function AwbPieceCells({ item, manifest, warehouse, number, onOpen, fallbackNomorAju, showBc11 = false, showPjt = false }) {
  const captured = captureTimestamp(item);
  const documentNumber = showBc11 ? item.bc11 : manifest?.data?.nomor_aju || fallbackNomorAju;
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
    {showPjt && <td>{item.pjt_code || "—"}</td>}
    <td title={manifest?.status === "unavailable" ? "Manifest tidak tersedia" : undefined}>{manifest ? (manifest.data?.origin ?? "—") : "…"}</td>
    <td>{warehouse === "bgd" ? "IDCGK" : manifest ? manifest.data?.destination || "—" : "…"}</td>
    <td>{item.status ? <StatusBadge status={item.status}>{item.status === "PAIRED" ? "COMPLETE" : item.status}</StatusBadge> : "—"}</td>
    <td>{Number.isFinite(captured) ? formatTableDateTime(captured) : "—"}</td>
    <td>{item.status ? <StatusBadge status={(item.status_ceisa ?? "queued").toUpperCase()} /> : "—"}</td>
    <td>{formatCeisaResponse(item) || "—"}</td>
  </>;
}
