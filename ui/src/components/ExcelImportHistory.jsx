import { useEffect, useState } from "react";
import api from "../api";
import Badge from "./Badge";
import PaginatedTable from "./PaginatedTable";
import TableActionButton from "./TableActionButton";
import TableFilterForm from "./TableFilterForm";
import TableFilterSection from "./TableFilterSection";
import TableWorkspace from "./TableWorkspace";

const actions = {
  inserted: ["Insert", "success"],
  updated: ["Update", "info"],
  unchanged: ["Tanpa perubahan", "neutral"],
  duplicate: ["Duplikat file", "warning"],
  rejected: ["Ditolak", "danger"],
};
const PAGE_SIZE = 20;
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
    .map(([key, label]) => <div key={key} className="whitespace-nowrap">
      <span className="muted">{label}</span> {before && <><s className="muted">{before[key] ?? "—"}</s> → </>}<strong>{after[key] ?? "—"}</strong>
    </div>);
}

function Meta({ label, children }) {
  return <div className="min-w-0 rounded-lg border border-[var(--border)] p-3">
    <dt className="muted text-xs font-bold">{label}</dt>
    <dd className="mt-1 break-all text-sm">{children ?? "—"}</dd>
  </div>;
}

function Count({ value, tone }) {
  return value ? <Badge tone={tone}>{value}</Badge> : <span className="muted">0</span>;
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
    const endpoint = labelImport ? (global ? "/users/label-import-history" : "/labels/import-history")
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
    {selected && <section className="panel" aria-label="Informasi impor">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="muted text-xs font-bold">{labelImport ? "Import Print Label" : "Upload AJU"} · ID {selected.id}</p>
          <h3 className="mt-1 break-all">{selected.filename}</h3>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <Badge tone={selected.status === "saved" ? "success" : "danger"}>{selected.status === "saved" ? "Berhasil" : "Ditolak"}</Badge>
            {selected.uploaded_at && <span className="muted text-xs">{dateTime.format(new Date(selected.uploaded_at))} WIB</span>}
          </div>
        </div>
        <TableActionButton onClick={() => select(null)}>← Kembali</TableActionButton>
      </div>
      {selected.error && <p role="alert" className="text-bad mt-3 text-sm">{selected.error}</p>}
      <dl className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {global && <Meta label="Pengunggah">{selected.uploader_email} <span className="muted">({selected.uploader_role})</span></Meta>}
        {global && <Meta label="Warehouse">{selected.warehouse?.toUpperCase()}</Meta>}
        <Meta label="Alamat IP"><code>{selected.client_ip ?? "—"}</code></Meta>
        <Meta label="Browser">{selected.browser}</Meta>
        <Meta label="Perangkat">{selected.device}</Meta>
        <Meta label="SHA-256"><code className="text-xs">{selected.sha256}</code></Meta>
      </dl>
      {selected.user_agent && <details className="mt-3 text-sm">
        <summary className="muted cursor-pointer">User-Agent</summary>
        <code className="mt-1 block break-all text-xs">{selected.user_agent}</code>
      </details>}
    </section>}
    <section className="panel awb-table-panel w-full" aria-label={title}>
      {!detailId && <div className="awb-toolbar"><h3>{title}</h3></div>}
      {detailId && !selected && !error && <div className="awb-toolbar flex justify-end">
        <TableActionButton onClick={() => select(null)}>← Kembali</TableActionButton>
      </div>}
      {error ? <p role="alert" className="text-bad text-sm">{error}</p> : !result ? <p role="status" className="muted text-center !py-10">Memuat riwayat…</p> :
        <PaginatedTable label={selected ? "Rincian impor Excel, dapat digeser horizontal" : "Daftar impor Excel, dapat digeser horizontal"}
          page={page} totalPages={Math.max(1, Math.ceil(result.total / PAGE_SIZE))}
          onPageChange={detailId ? setDetailPage : setListPage} summary={`${result.total} ${selected ? "baris" : "upload"}`}>
          <thead>{selected
            ? <tr><th>Baris Excel</th><th>MAWB</th><th>HAWB</th>{labelImport && <th>Part</th>}<th>Kode PJT</th><th>Hasil</th><th>Rincian</th></tr>
            : <tr><th>#</th><th>Waktu (WIB)</th><th>File</th>{global && <th>Warehouse</th>}<th>Pengunggah</th><th>Kode PJT</th><th>Status</th><th>Insert</th><th>Update</th><th>Tanpa perubahan</th><th>Duplikat</th></tr>}
          </thead>
          <tbody>{selected ? result.items.map((row) => {
            const [label, tone] = actions[row.action] ?? [row.action, "neutral"];
            return <tr key={`${row.row_number}-${row.part}`}>
              <td className="muted">{row.row_number}</td><td><strong>{row.mawb}</strong></td><td>{row.hawb}</td>
              {labelImport && <td>{row.part}</td>}<td>{row.pjt_code ?? "—"}</td>
              <td><Badge tone={tone}>{label}</Badge></td>
              <td className="!text-left text-xs">{changes(row, labelImport ? labelFields : clearanceFields)}</td>
            </tr>;
          }) : result.items.map((row, index) => <tr key={row.id} className="cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2"
            tabIndex={0} onClick={() => select(row)} onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                select(row);
              }
            }}>
            <td className="muted">{(page - 1) * PAGE_SIZE + index + 1}</td>
            <td className="whitespace-nowrap">{dateTime.format(new Date(row.uploaded_at))}</td>
            <td><span className="awb-number">{row.filename}</span></td>
            {global && <td>{row.warehouse.toUpperCase()}</td>}
            <td><div className="break-all">{row.uploader_email}</div><div className="muted text-xs">{row.uploader_role}</div></td>
            <td>{row.pjt_code ?? "—"}</td>
            <td><Badge tone={row.status === "saved" ? "success" : "danger"}>{row.status === "saved" ? "Berhasil" : "Ditolak"}</Badge></td>
            <td><Count value={row.inserted} tone="success" /></td><td><Count value={row.updated} tone="info" /></td>
            <td><Count value={row.unchanged} tone="neutral" /></td><td><Count value={row.duplicates} tone="warning" /></td>
          </tr>)}
            {!result.items.length && <tr><td colSpan={selected ? (labelImport ? 7 : 6) : global ? 11 : 10} className="muted text-center !py-10">
              {selected ? "Tidak ada baris pada impor ini." : "Belum ada riwayat upload yang cocok."}
            </td></tr>}
          </tbody>
        </PaginatedTable>}
    </section>
  </TableWorkspace>;
}
