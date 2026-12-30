import { useEffect, useState } from "react";
import PaginatedTable from "./PaginatedTable";
import TableFilterForm from "./TableFilterForm";
import TableFilterSection from "./TableFilterSection";
import TableWorkspace from "./TableWorkspace";
import TableActionButton from "./TableActionButton";
import { formatTableDate, formatTableDateTime } from "../tableDates";

const PAGE_SIZE = 25;
const FILTER_FIELDS = [
  ["from", "Dari Tanggal Capture X-ray (WIB)", "date"],
  ["to", "Sampai Tanggal Capture X-ray (WIB)", "date"],
  ["flight_from", "Dari Tanggal Penerbangan", "date"],
  ["flight_to", "Sampai Tanggal Penerbangan", "date"],
];
const COLUMNS = [
  ["date", "Tanggal Penerbangan"], ["flight", "Flight No."], ["bc11", "No. BC 11"],
  ["awb_total", "Jumlah AWB (Total)"], ["awb_scan", "Jumlah AWB (Xray Scan)"],
  ["pieces_total", "Jumlah Koli (Total)"], ["pieces_scan", "Jumlah Koli (Xray Scan)"],
  ["awb_unscanned", "Jumlah AWB (Tidak Xray Scan)"], ["pieces_unscanned", "Jumlah Koli (Tidak Xray Scan)"],
  ["ceisa_matched", "Jumlah CEISA Matched"], ["started", "Waktu Mulai (WIB)"], ["ended", "Waktu Akhir (WIB)"],
  ["duration", "Durasi"], ["notes", "Keterangan Tidak X-ray"],
  ["ceisa_submitted", "Koli CEISA Berhasil"], ["ceisa_failed", "Koli CEISA Gagal"],
  ["ceisa_response", "Respons CEISA Terakhir"], ["ceisa_response_at", "Waktu Respons CEISA"],
];

function display(key, value) {
  if (value == null || value === "") return "—";
  if (key === "date") return formatTableDate(value);
  if (key === "started" || key === "ended") return formatTableDateTime(new Date(value));
  if (key === "duration") {
    return [Math.floor(value / 3600), Math.floor(value / 60) % 60, value % 60]
      .map((unit) => String(unit).padStart(2, "0")).join(":");
  }
  return value;
}

const PARAMS = { from: "capture_from", to: "capture_to", flight_from: "flight_from", flight_to: "flight_to" };
const EMPTY_FILTERS = { from: "", to: "", flight_from: "", flight_to: "" };

export function reportQuery(filters) {
  return new URLSearchParams(Object.entries(PARAMS).filter(([key]) => filters[key]).map(([key, param]) => [param, filters[key]]));
}

export function hasReportDate(filters) {
  return Object.keys(PARAMS).some((key) => Boolean(filters[key]));
}

function periodName(first, last, prefix = "") {
  const dates = [...new Set([first, last].filter(Boolean))];
  return dates.length ? `${prefix}${dates.join("_sampai_")}` : "";
}

async function getReport(filters, { signal, exportExcel = false } = {}) {
  const route = exportExcel ? "/api/daily-report/export" : "/api/daily-report";
  const response = await fetch(`${route}?${reportQuery(filters)}`, { signal, cache: "no-store" });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : "Rekap harian tidak dapat dimuat.");
  }
  const expected = exportExcel ? "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" : "application/json";
  const contentType = response.headers.get("Content-Type")?.split(";")[0].trim();
  if (contentType !== expected) throw new Error("API Rekap Harian belum tersedia pada backend ini.");
  return exportExcel ? response.blob() : response.json();
}

export default function DailyReportTab() {
  const [dates, setDates] = useState(EMPTY_FILTERS);
  const [request, setRequest] = useState(null);
  const invalidRange = Boolean(dates.from && dates.to && dates.from > dates.to);
  const invalidFlightRange = Boolean(dates.flight_from && dates.flight_to && dates.flight_from > dates.flight_to);
  const [rows, setRows] = useState([]);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState("");
  const [warning, setWarning] = useState("");
  const [exportError, setExportError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setRows([]);
    setError("");
    setWarning("");
    setPage(1);
    if (!request) {
      setLoading(false);
      return undefined;
    }
    setLoading(true);
    getReport(request, { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) {
          setRows(data.items);
          setWarning(data.warning ?? "");
        }
      })
      .catch((err) => { if (!controller.signal.aborted) setError(err.message); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [request]);

  async function exportExcel() {
    setExportError("");
    setExporting(true);
    try {
      const file = await getReport(request, { exportExcel: true });
      const url = URL.createObjectURL(file);
      const link = document.createElement("a");
      link.href = url;
      const period = [periodName(request.from, request.to), periodName(request.flight_from, request.flight_to, "penerbangan_")]
        .filter(Boolean).join("_");
      link.download = `rekap-harian-xray-${period}.xlsx`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      setExportError(err.message);
    } finally {
      setExporting(false);
    }
  }

  return <TableWorkspace>
    <TableFilterSection title="Filter Rekap Harian">
      <TableFilterForm fields={FILTER_FIELDS} values={dates}
        onChange={(field, value) => setDates((current) => ({ ...current, [field]: value }))}
        applyDisabled={!hasReportDate(dates) || invalidRange || invalidFlightRange} invalidNativeFields={invalidRange || invalidFlightRange}
        onApply={() => { setRequest({ ...dates }); setExportError(""); }}
        onReset={() => {
          setDates(EMPTY_FILTERS);
          setRequest(null);
          setExportError("");
        }}
        actions={<TableActionButton
          disabled={!request || loading || exporting || Boolean(error)
            || Object.keys(PARAMS).some((key) => dates[key] !== request[key])} onClick={exportExcel}>
          {exporting ? "Menyiapkan Excel…" : "Export Excel"}
        </TableActionButton>} />
      {invalidRange && <p className="text-bad mt-3 text-sm" role="alert">Tanggal sampai harus sama atau setelah tanggal dari.</p>}
      {invalidFlightRange && <p className="text-bad mt-3 text-sm" role="alert">Tanggal penerbangan sampai harus sama atau setelah tanggal dari.</p>}
      {warning && <p className="muted mt-3 text-sm" role="status">{warning}</p>}
      {(error || exportError) && <p className="text-bad mt-3 text-sm" role="alert">{error || exportError}</p>}
    </TableFilterSection>
    <section className="panel awb-table-panel min-w-0">
      <PaginatedTable label="Rekap Harian X-ray, dapat digeser horizontal" page={page}
        totalPages={Math.max(1, Math.ceil(rows.length / PAGE_SIZE))} onPageChange={setPage}
        summary={`${rows.length} baris rekap`}>
        <thead><tr><th scope="col">No.</th>
          {COLUMNS.map(([key, label]) => <th scope="col" className="whitespace-nowrap" key={key}>{label}</th>)}
        </tr></thead>
        <tbody>
          {rows.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE).map((row, index) => (
            <tr key={JSON.stringify([row.capture_date, row.date, row.flight, row.bc11])}>
              <td>{(page - 1) * PAGE_SIZE + index + 1}</td>
              {COLUMNS.map(([key]) => <td key={key} className={key === "ceisa_response" ? "min-w-64 whitespace-normal break-words" : "whitespace-nowrap"}>{display(key, row[key])}</td>)}
            </tr>
          ))}
          {!rows.length && <tr><td colSpan={COLUMNS.length + 1} className="muted text-center !py-10">
            {!request ? "Isi tanggal capture X-ray atau tanggal penerbangan, lalu klik Terapkan."
              : loading ? "Memuat rekap…" : error ? "Rekap belum tersedia." : request.flight_from || request.flight_to
              ? "Tidak ada penerbangan pada rentang tanggal ini yang sudah di-capture X-ray."
              : "Tidak ada capture X-ray pada rentang tanggal ini."}
          </td></tr>}
        </tbody>
      </PaginatedTable>
    </section>
  </TableWorkspace>;
}
