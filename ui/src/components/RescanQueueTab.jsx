import { useEffect, useMemo, useState } from "react";
import { RESCAN_PRIORITIES, RESCAN_REASONS, RESCAN_STATUSES } from "../awbRescans";
import api from "../api";
import { formatTableDateTime } from "../tableDates";
import Badge from "./Badge";
import PaginatedTable from "./PaginatedTable";
import TableFilterForm from "./TableFilterForm";
import AwbPieceCells, { AWB_PAGE_SIZES, awbPieceColumns } from "./AwbPieceCells";

const INITIAL_FILTERS = { mawb: "", hawb: "", status: "", priority: "", reason: "" };
const options = (values) => [["", "Semua"], ...values];
const filterFields = [
  ["mawb", "MAWB"], ["hawb", "HAWB"],
  ["status", "Status Rescan", "select", options(Object.entries(RESCAN_STATUSES).map(([key, [label]]) => [key, label]))],
  ["priority", "Prioritas", "select", options(RESCAN_PRIORITIES.map((value) => [value, value]))],
  ["reason", "Alasan", "select", options(RESCAN_REASONS.map((value) => [value, value]))],
];

function RescanStatus({ status }) {
  const [label, tone] = RESCAN_STATUSES[status];
  return <Badge tone={tone}>{label}</Badge>;
}

function requestTime(item) {
  return item.requestedAt ? formatTableDateTime(Date.parse(item.requestedAt)) : "—";
}

export default function RescanQueueTab({ initialStatus = "", warehouse, items, loadError, onOpenDetail }) {
  const columns = [...awbPieceColumns(warehouse), "Rescan", "Prioritas", "Waktu Pengajuan (WIB)"];
  const [filters, setFilters] = useState(() => ({ ...INITIAL_FILTERS, status: initialStatus }));
  const [applied, setApplied] = useState(() => ({ ...INITIAL_FILTERS, status: initialStatus }));
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(AWB_PAGE_SIZES[0]);
  const [awbData, setAwbData] = useState({});
  const filtered = useMemo(() => items.filter((item) => (
    [["mawb", "awb_number"], ["hawb", "hawb_number"]].every(([field, key]) =>
      (item[key] ?? "").toLowerCase().includes(applied[field].trim().toLowerCase())) &&
    ["status", "priority", "reason"].every((field) => !applied[field] || item[field] === applied[field])
  )), [items, applied]);
  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  useEffect(() => { if (page > totalPages) setPage(totalPages); }, [page, totalPages]);
  const visible = useMemo(() => filtered.slice((page - 1) * pageSize, page * pageSize), [filtered, page, pageSize]);
  useEffect(() => {
    const controller = new AbortController();
    const groups = new Map();
    for (const item of visible) {
      const key = JSON.stringify([item.awb_number, item.hawb_number]);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(item);
    }
    const queue = [...groups.values()];
    const load = async (path) => api(path, { signal: controller.signal }).catch(() => null);
    const worker = async () => {
      while (queue.length && !controller.signal.aborted) {
        const group = queue.shift();
        const [first] = group;
        const firstId = first.id;
        const manifestRequest = load(`/awb/${firstId}/manifest`);
        const values = await Promise.all(group.map(async (item) => {
          const id = item.id;
          const [awb, manifest] = await Promise.all([load(`/awb/${id}?include_table=true`), manifestRequest]);
          return [item.id, { awb, manifest: manifest ?? { status: "unavailable" } }];
        }));
        if (!controller.signal.aborted) setAwbData((current) => ({ ...current, ...Object.fromEntries(values) }));
      }
    };
    for (let index = 0; index < Math.min(3, queue.length); index++) void worker();
    return () => controller.abort();
  }, [visible]);
  const suggestions = Object.fromEntries([["mawb", "awb_number"], ["hawb", "hawb_number"]].map(([field, key]) =>
    [field, [...new Set(items.map((item) => item[key]).filter(Boolean))]]));
  return (
    <div className="data-workspace grid min-w-0 gap-3">
      <section className="panel label-workspace" aria-label="Filter Rescan">
        <h3>Filter Rescan</h3>
        <TableFilterForm fields={filterFields} values={filters} suggestions={suggestions}
          onChange={(key, value) => setFilters((current) => ({ ...current, [key]: value }))}
          onApply={() => { setApplied(filters); setPage(1); }}
          onReset={() => { setFilters(INITIAL_FILTERS); setApplied(INITIAL_FILTERS); setPage(1); }} />
      </section>
      <section className="panel awb-table-panel awb-queue-table w-full">
        <div className="awb-toolbar flex items-center justify-between flex-wrap gap-3">
          <label className="muted flex items-center gap-2 text-xs">
            <select className="select-clay" aria-label="Jumlah baris per halaman" value={pageSize}
              onChange={(event) => { setPageSize(Number(event.target.value)); setPage(1); }}>
              {AWB_PAGE_SIZES.map((size) => <option key={size} value={size}>{size}</option>)}
            </select>
          </label>
        </div>
        <PaginatedTable label="Tabel antrean rescan" page={page}
          totalPages={totalPages} onPageChange={setPage}
          recordCount={filtered.length} recordLabel="pengajuan">
          <thead><tr>{columns.map((label) => <th key={label}>{label}</th>)}</tr></thead>
          <tbody>
            {visible.map((item, index) => <tr className="cursor-pointer" key={item.id} onClick={() => onOpenDetail(item.id)}>
              <AwbPieceCells item={awbData[item.id]?.awb ?? { ...item, status: undefined }}
                fallbackNomorAju={item.nomor_aju}
                manifest={awbData[item.id]?.manifest} warehouse={warehouse}
                number={(page - 1) * pageSize + index + 1} onOpen={() => onOpenDetail(item.id)} />
              <td><RescanStatus status={item.status} /></td>
              <td>{item.priority || "—"}</td>
              <td>{requestTime(item)}</td>
            </tr>)}
            {!visible.length && <tr><td colSpan={columns.length} className="muted text-center !py-10">{loadError ? "Pengajuan rescan tidak dapat dimuat." : "Tidak ada pengajuan rescan yang cocok."}</td></tr>}
          </tbody>
        </PaginatedTable>
      </section>
    </div>
  );
}
