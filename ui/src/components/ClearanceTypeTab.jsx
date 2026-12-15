import Badge from "./Badge";
import { formatTableDate } from "../tableDates";
import TableFilterForm from "./TableFilterForm";
import TablePagination from "./TablePagination";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import api, { post } from "../api";
import SuccessToast from "./SuccessToast";
import ExpandRowButton from "./ExpandRowButton";
import SuggestionFilter from "./SuggestionFilter";
import TableActionButton from "./TableActionButton";
import { shipmentLabels } from "../shipmentLabels";

const columns = [
  ["mawb", "MAWB"],
  ["tglawb", "Tgl AWB"],
  ["hawb", "HAWB"],
  ["nomor_aju", "Nomor AJU"],
  ["clearance_type", "Clearance Type"],
  ["pjt_code", "Kode PJT"],
];
const initialFilters = Object.fromEntries(columns.map(([key]) => [key, ""]));
const pageSize = 20;
const displayValue = (row, key) => key === "tglawb" ? formatTableDate(row[key]) : row[key];
const rowKey = (row) => JSON.stringify([row.mawb, row.hawb]);

export default function ClearanceTypeTab({ readOnly = false, canDownloadTemplate = !readOnly, warehouse }) {
  const labels = shipmentLabels(warehouse);
  const columnLabel = (key, label) => ({ clearance_type: labels.clearanceType, pjt_code: labels.pjtCode })[key] ?? label;
  const fileInput = useRef(null);
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [filters, setFilters] = useState(initialFilters);
  const [appliedFilters, setAppliedFilters] = useState(initialFilters);
  const [groupBy, setGroupBy] = useState(null);
  const grouped = groupBy !== null;
  const [expanded, setExpanded] = useState(new Set());
  const [selected, setSelected] = useState(new Set());
  const [page, setPage] = useState(1);
  const closeNotice = useCallback(() => {
    setNotice((current) => current === notice ? null : current);
  }, [notice]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setRows(await api("/clearance-types"));
      setSelected(new Set());
    } catch {
      setNotice({ title: "Data gagal dimuat", message: "Muat ulang halaman untuk mencoba lagi.", error: true });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const upload = async (file) => {
    setBusy(true);
    setNotice(null);
    try {
      const body = new FormData();
      body.append("file", file);
      const response = await fetch("/api/clearance-types/import", { method: "POST", body });
      const result = await response.json();
      const importId = result.id ?? response.headers.get("X-Import-ID");
      if (!response.ok) {
        const message = typeof result.detail === "string" ? result.detail : "Periksa file Excel.";
        throw new Error(importId ? `${message} ID impor ${importId}` : message);
      }
      setNotice({
        title: "Impor Excel berhasil",
        message: `${result.inserted} baru · ${result.updated} diperbarui · ${result.unchanged} tanpa perubahan · ${result.duplicates} duplikat. ID impor ${importId}`,
      });
      setPage(1);
      await load();
    } catch (error) {
      setNotice({ title: "Impor Excel gagal", message: error.message, error: true });
    } finally {
      setBusy(false);
    }
  };

  async function remove(items) {
    const message = items.length === 1
      ? `Hapus Clearance Type untuk HAWB ${items[0].hawb} dan MAWB ${items[0].mawb}?`
      : `Hapus ${items.length} data Clearance Type yang dipilih?`;
    if (!window.confirm(message)) return;
    setBusy(true);
    try {
      const { deleted } = await post("/clearance-types/delete-many", {
        items: items.map(({ mawb, hawb }) => ({ mawb, hawb })),
      });
      const keys = new Set(items.map(rowKey));
      setRows((current) => current.filter((row) => !keys.has(rowKey(row))));
      selectRows(items, false);
      setNotice({ title: "Data dihapus", message: `${deleted} data dihapus.` });
    } catch {
      setNotice({ title: "Data gagal dihapus", message: "Coba lagi setelah memuat ulang daftar.", error: true });
    } finally {
      setBusy(false);
    }
  }

  const suggestions = useMemo(() => Object.fromEntries(columns.map(([key]) => [
    key, [...new Set(rows.map((row) => displayValue(row, key)).filter(Boolean))].sort(),
  ])), [rows]);

  const filteredRows = rows.filter((row) => columns.every(([key]) =>
    [displayValue(row, key), row[key]].some((value) =>
      String(value ?? "").toLowerCase().includes(appliedFilters[key].trim().toLowerCase())),
  ));
  const groups = new Map();
  if (grouped) {
    for (const row of filteredRows) {
      const groupKey = row[groupBy];
      const group = groups.get(groupKey);
      if (group) group.push(row);
      else groups.set(groupKey, [row]);
    }
  }
  const entries = grouped ? [...groups.values()] : filteredRows.map((row) => [row]);
  const totalPages = Math.max(1, Math.ceil(entries.length / pageSize));
  const currentPage = Math.min(page, totalPages);
  const visibleEntries = entries.slice((currentPage - 1) * pageSize, currentPage * pageSize);

  function selectRows(items, checked) {
    setSelected((current) => {
      const next = new Set(current);
      for (const row of items) {
        if (checked) next.add(rowKey(row));
        else next.delete(rowKey(row));
      }
      return next;
    });
  }

  function selectionBox(items, label) {
    const count = items.filter((row) => selected.has(rowKey(row))).length;
    return <input type="checkbox" aria-label={label} disabled={busy || !items.length}
      checked={items.length > 0 && count === items.length}
      ref={(input) => { if (input) input.indeterminate = count > 0 && count < items.length; }}
      onChange={(event) => selectRows(items, event.target.checked)} />;
  }

  function toggle(hawb) {
    setExpanded((current) => {
      const next = new Set(current);
      if (next.has(hawb)) next.delete(hawb);
      else next.add(hawb);
      return next;
    });
  }

  function deleteButton(items, label) {
    return <div className="label-actions">
      <button type="button" className="label-action label-action-delete" disabled={busy}
        aria-label={label} title="Delete"
        onClick={() => remove(items)}>
        <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <path d="M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 4v5m4-5v5" />
        </svg>Delete
      </button>
    </div>;
  }

  function dataRow(row) {
    return <tr key={rowKey(row)}>
      {!readOnly ? <td>{selectionBox([row], `Pilih HAWB ${row.hawb}, MAWB ${row.mawb}`)}</td> : grouped && <td />}
      {columns.map(([key]) => <td key={key}>{displayValue(row, key) ?? "—"}</td>)}
      {!readOnly && <td>{deleteButton([row], `Delete HAWB ${row.hawb} dan MAWB ${row.mawb}`)}</td>}
    </tr>;
  }

  return <div className="data-workspace label-workspace grid min-w-0 gap-3">
    {notice && <SuccessToast title={notice.title} error={notice.error} onClose={closeNotice}>{notice.message}</SuccessToast>}
    <section className="panel">
      <div className="awb-section-heading">
        <div><h3>Clearance Type</h3><p>{rows.length} data</p></div>
        {(canDownloadTemplate || !readOnly) && <div className="flex flex-wrap items-center gap-3">
          {canDownloadTemplate && <a className="btn-ghost" href="/api/clearance-types/template">Download Template</a>}
          {!readOnly && <>
            <input ref={fileInput} type="file" accept=".xlsx,.xls" className="hidden" onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file) void upload(file);
            }} />
            <button type="button" className="btn-clay" disabled={busy} onClick={() => fileInput.current?.click()}>
              {busy ? "Mengimpor…" : "Import Excel"}
            </button>
          </>}
        </div>}
      </div>
    </section>
    <section className="panel">
      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <h3>Mode Tampilan</h3>
        <div className="flex flex-wrap gap-2">
          {[["hawb", "Grouping HAWB"], ["mawb", "Grouping MAWB"], [null, "Non-Grouping"]].map(([mode, label]) => (
            <button key={label} type="button" className={groupBy === mode ? "btn-clay" : "btn-ghost"}
              aria-pressed={groupBy === mode} onClick={() => { setGroupBy(mode); setExpanded(new Set()); setPage(1); }}>{label}</button>
          ))}
        </div>
      </div>
      <TableFilterForm applyLabel="Terapkan Filter" onApply={() => { setAppliedFilters(filters); setPage(1); }}
        onReset={() => { setFilters(initialFilters); setAppliedFilters(initialFilters); setPage(1); }}>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          {columns.map(([key, label]) => <SuggestionFilter key={key} label={columnLabel(key, label)}
            value={filters[key]} options={suggestions[key]}
            onChange={(value) => setFilters((current) => ({ ...current, [key]: value }))} />)}
        </div>
      </TableFilterForm>
    </section>
    <section className="panel min-w-0">
      {!readOnly && <div className="flex justify-end mb-3">
        <button type="button" className="awb-delete" disabled={busy || !selected.size}
          onClick={() => remove(rows.filter((row) => selected.has(rowKey(row))))}>
          Delete Selected{selected.size > 0 && ` (${selected.size})`}
        </button>
      </div>}
      <div className="awb-table-scroll" role="region" aria-label="Daftar Clearance Type" tabIndex={0}>
        <table className="awb-data-table w-full">
          <thead><tr>
            {!readOnly ? <th scope="col">{selectionBox(filteredRows, "Pilih semua data hasil filter")}</th>
              : grouped && <th scope="col" aria-label="Rincian grup" />}
            {columns.map(([key, label]) => <th scope="col" key={key}>{columnLabel(key, label)}</th>)}
            {!readOnly && <th scope="col">Aksi</th>}
          </tr></thead>
          <tbody>
            {visibleEntries.flatMap((items) => {
              const first = items[0];
              if (!grouped) return [dataRow(first)];
              const groupKey = first[groupBy];
              const groupLabel = `${groupBy.toUpperCase()} ${groupKey}`;
              const isExpanded = expanded.has(groupKey);
              return [
                <tr key={`group-${groupBy}-${groupKey}`} className={isExpanded ? "cursor-pointer font-bold" : "cursor-pointer"}
                  onClick={() => toggle(groupKey)}>
                  <td><ExpandRowButton expanded={isExpanded}
                    label={`${isExpanded ? "Tutup" : "Buka"} grup ${groupLabel}`} onToggle={() => toggle(groupKey)} /></td>
                  {columns.map(([key]) => (
                    <td key={key}>
                      {key === groupBy ? (
                        <span className="inline-flex items-center gap-3 whitespace-nowrap">
                          <Badge tone="info" aria-label={`${items.length} data`}>{items.length}</Badge>
                          {groupKey}
                        </span>
                      ) : items.every((row) => row[key] === first[key]) ? displayValue(first, key) ?? "—" : "Beragam"}
                    </td>
                  ))}
                  {!readOnly && <td onClick={(event) => event.stopPropagation()}>
                    {deleteButton(items, `Delete ${items.length} data ${groupLabel}`)}
                  </td>}
                </tr>,
                ...(isExpanded ? items.map(dataRow) : []),
              ];
            })}
            {!visibleEntries.length && <tr><td colSpan={columns.length + (readOnly ? Number(grouped) : 2)}>{loading ? "Memuat data…" : "Tidak ada data."}</td></tr>}
          </tbody>
        </table>
      </div>
      <TablePagination page={currentPage} totalPages={totalPages} onPageChange={setPage}
        summary={`${filteredRows.length} data${grouped ? ` · ${groups.size} grup` : ""}`} />
    </section>
  </div>;
}
