import { useEffect, useState } from "react";
import api from "../api";
import Badge from "./Badge";
import PaginatedTable from "./PaginatedTable";
import TableActionButton from "./TableActionButton";
import TableFilterForm from "./TableFilterForm";
import TableFilterSection from "./TableFilterSection";
import TableWorkspace from "./TableWorkspace";

const actions = {
  inserted: "Insert",
  updated: "Update",
  unchanged: "Tanpa perubahan",
  duplicate: "Duplikat file",
  rejected: "Ditolak",
};
const clearanceFields = {
  clearance_type: "Clearance Type",
  tglawb: "Tgl AWB",
  nomor_aju: "Nomor AJU",
  pjt_code: "Kode PJT",
};
const labelFields = {
  pcs_mawb: "Koli MAWB",
  pcs_hawb: "Koli HAWB",
  airlines_name: "Maskapai",
  flight_no: "Nomor Penerbangan",
  route: "Rute",
};
const dateTime = new Intl.DateTimeFormat("id-ID", {
  dateStyle: "short", timeStyle: "medium", timeZone: "Asia/Jakarta",
});
const filterFields = [
  ["filename", "Nama File", "text"],
  ["uploader_email", "Email Pengunggah", "text"],
  ["pjt_code", "Kode PJT", "text"],
  ["warehouse", "Warehouse", "select", [["", "Semua warehouse"], ["cas", "CAS"], ["bgd", "BGD"]]],
  ["status", "Status", "select", [["", "Semua status"], ["saved", "Berhasil"], ["rejected", "Ditolak"]]],
];
const ownFields = filterFields.filter(([key]) => key !== "uploader_email" && key !== "warehouse");
const emptyFilters = Object.fromEntries(filterFields.map(([key]) => [key, ""]));

function changes(row, fields) {
  if (!row.after_data) return "—";
  const after = JSON.parse(row.after_data);
  const before = row.before_data ? JSON.parse(row.before_data) : null;
  return Object.entries(fields)
    .filter(([key]) => before ? before[key] !== after[key] : after[key] != null)
    .map(([key, label]) => <div key={key}>
      {label} {before && <>{before[key] ?? "—"} → </>}{after[key] ?? "—"}
    </div>);
}

export default function ExcelImportHistory({ global = false, labelImport = false, importId = null, onOpenDetail }) {
  const [selectedId, setSelectedId] = useState(null);
  const detailId = global ? importId : selectedId;
  const [listPage, setListPage] = useState(1);
  const [detailPage, setDetailPage] = useState(1);
  const [filters, setFilters] = useState(emptyFilters);
  const [applied, setApplied] = useState(emptyFilters);
  const page = detailId ? detailPage : listPage;
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    setResult(null);
    setError("");
    const endpoint = labelImport ? "/users/label-import-history"
      : global ? "/users/clearance-import-history" : "/clearance-types/import-history";
    const path = detailId ? `${endpoint}/${encodeURIComponent(detailId)}` : endpoint;
    const params = new URLSearchParams({ page });
    if (!detailId) {
      for (const [key, value] of Object.entries(applied)) {
        if (value.trim()) params.set(key, value.trim());
      }
    }
    api(`${path}?${params}`).then((data) => {
      if (active) setResult(data);
    }).catch(() => {
      if (active) setError("Riwayat upload gagal dimuat.");
    });
    return () => { active = false; };
  }, [detailId, page, global, labelImport, applied]);

  function select(upload) {
    const id = upload?.id ?? null;
    setDetailPage(1);
    if (onOpenDetail) {
      onOpenDetail(id);
      return;
    }
    setSelectedId(id);
  }

  const selected = result?.upload;
  const title = detailId ? selected?.filename ?? "Detail Impor Excel"
    : labelImport ? "Riwayat Import Print Label" : global ? "Riwayat Upload AJU" : "Riwayat Upload Saya";
  return <TableWorkspace>
    {!detailId && <TableFilterSection title="Filter Riwayat Upload">
      <TableFilterForm fields={global ? filterFields : ownFields} values={filters}
        onChange={(key, value) => setFilters((current) => ({ ...current, [key]: value }))}
        onApply={() => { setApplied(filters); setListPage(1); }}
        onReset={() => { setFilters(emptyFilters); setApplied(emptyFilters); setListPage(1); }} />
    </TableFilterSection>}
    <TableFilterSection label={title}>
    <div className="awb-section-heading">
      <h3>{title}</h3>
      {detailId && <TableActionButton onClick={() => select(null)}>Kembali</TableActionButton>}
    </div>
    {selected && <div className="mb-3 text-sm">
      {global && <div>{selected.warehouse.toUpperCase()} · {selected.uploader_email} ({selected.uploader_role})</div>}
      <div>ID impor {selected.id}</div>
      <div>SHA-256 <code className="break-all">{selected.sha256}</code></div>
      <div>Browser {selected.browser ?? "—"}</div>
      <div>Perangkat {selected.device ?? "—"}</div>
      <div>Alamat IP <code>{selected.client_ip ?? "—"}</code></div>
      {selected.user_agent && <details>
        <summary>User-Agent</summary>
        <code className="break-all">{selected.user_agent}</code>
      </details>}
      {selected.error && <p role="alert">{selected.error}</p>}
    </div>}
    {error ? <p role="alert">{error}</p> : !result ? <p role="status">Memuat riwayat…</p> :
      <PaginatedTable label={selected ? "Rincian impor Excel" : "Daftar impor Excel"}
        page={page} totalPages={Math.max(1, Math.ceil(result.total / 20))}
        onPageChange={detailId ? setDetailPage : setListPage} summary={`${result.total} data`}>
          <thead>{selected
            ? <tr><th>Baris Excel</th><th>MAWB</th><th>HAWB</th>{labelImport && <th>Part</th>}<th>Kode PJT</th><th>Hasil</th><th>Rincian</th></tr>
            : <tr><th>Waktu (WIB)</th><th>File</th>{global && <th>Warehouse</th>}<th>Pengunggah</th><th>Kode PJT</th><th>Status</th><th>Insert</th><th>Update</th><th>Tanpa perubahan</th><th>Duplikat</th></tr>}
          </thead>
          <tbody>{selected ? result.items.map((row) => <tr key={`${row.row_number}-${row.part}`}>
            <td>{row.row_number}</td><td>{row.mawb}</td><td>{row.hawb}</td>{labelImport && <td>{row.part}</td>}<td>{row.pjt_code ?? "—"}</td>
            <td>{actions[row.action]}</td><td>{changes(row, labelImport ? labelFields : clearanceFields)}</td>
          </tr>) : result.items.map((row) => <tr key={row.id} className="cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2"
            tabIndex={0} onClick={() => select(row)} onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                select(row);
              }
            }}>
            <td>{dateTime.format(new Date(row.uploaded_at))}</td>
            <td>{row.filename}</td>
            {global && <td>{row.warehouse.toUpperCase()}</td>}
            <td>{row.uploader_email} ({row.uploader_role})</td><td>{row.pjt_code ?? "—"}</td>
            <td><Badge tone={row.status === "saved" ? "success" : "danger"}>{row.status === "saved" ? "Berhasil" : "Ditolak"}</Badge></td>
            <td>{row.inserted}</td><td>{row.updated}</td><td>{row.unchanged}</td><td>{row.duplicates}</td>
          </tr>)}
            {!result.items.length && <tr><td colSpan={selected ? (labelImport ? 7 : 6) : global ? 10 : 9}>Belum ada data.</td></tr>}
          </tbody>
      </PaginatedTable>}
    </TableFilterSection>
  </TableWorkspace>;
}
