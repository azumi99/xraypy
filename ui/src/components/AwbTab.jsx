import { formatTableDateTime } from "../tableDates";
import TableFilterForm from "./TableFilterForm";
import PaginatedTable from "./PaginatedTable";
import { useCallback, useEffect, useRef, useState } from "react";
import api, { del } from "../api";
import { TrashIcon } from "../icons";
import { groupAwbs } from "../awbGroups";
import { useAwbDisplayStore } from "../store/awbDisplay";
import { shouldRefreshAwbs } from "../awbEvents";
import { groupManifestRequests } from "../manifestRequests";

const PAGE_SIZES = [10, 25, 50];
const filterFields = [["mawb", "MAWB"], ["hawb", "HAWB"], ["clearance", "Clearance Type"], ["flight", "Flight"]];
const EMPTY_FILTERS = { mawb: "", hawb: "", clearance: "", flight: "", from: "", to: "" };
function captureTimestamp(item) {
  const parcel = item.parcel;
  return parcel?.crop_ref || parcel?.crop_ref_side ? Date.parse(parcel.created_at) : NaN;
}

function captureRange(items) {
  let first = Infinity;
  let last = -Infinity;
  for (const item of items) {
    const captured = captureTimestamp(item);
    if (!Number.isFinite(captured)) continue;
    first = Math.min(first, captured);
    last = Math.max(last, captured);
  }
  if (!Number.isFinite(first)) return "—";
  const start = formatTableDateTime(first);
  const end = formatTableDateTime(last);
  return start === end ? start : `${start} – ${end}`;
}

function normalizeTime(value) {
  const input = value.trim();
  if (!input) return "";
  const match = /^(\d{4}-\d{2}-\d{2})[ T](\d{2}):(\d{2})$/.exec(input);
  if (!match || Number(match[2]) > 23 || Number(match[3]) > 59) return null;
  const date = new Date(`${match[1]}T00:00:00Z`);
  if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== match[1]) return null;
  return `${match[1]}T${match[2]}:${match[3]}`;
}

export default function AwbTab({ onChanged, onOpenDetail, onEvent, connected, warehouse, readOnly = false }) {
  const [items, setItems] = useState([]);
  const [error, setError] = useState(null);
  const grouped = useAwbDisplayStore((s) => s.grouped);
  const setGrouped = useAwbDisplayStore((s) => s.setGrouped);
  const [attempt, setAttempt] = useState(0);
  // DataTables-style controls
  const [search, setSearch] = useState("");
  const [pageSize, setPageSize] = useState(10);
  const [page, setPage] = useState(1);
  const [manifests, setManifests] = useState({});
  const [filters, setFilters] = useState(EMPTY_FILTERS);
  const [dateError, setDateError] = useState("");
  const [applied, setApplied] = useState(EMPTY_FILTERS);
  const [loadAllManifests, setLoadAllManifests] = useState(false);

  const requestVersion = useRef(0);
  const refreshTimer = useRef(null);
  const load = useCallback(async () => {
    const version = ++requestVersion.current;
    try {
      const d = await api("/awb?include_clearance=true");
      if (version !== requestVersion.current) return;
      d.items.sort((x, y) => y.id - x.id); // terbaru di atas (desc)
      setItems(d.items);
      setError(null);
      setAttempt((n) => n + 1);
    } catch { if (version === requestVersion.current) setError("Daftar AWB tidak dapat dimuat. Data yang ditampilkan mungkin tidak terbaru."); }
  }, []);
  const scheduleLoad = useCallback(() => {
    clearTimeout(refreshTimer.current);
    refreshTimer.current = setTimeout(load, 100);
  }, [load]);

  useEffect(() => {
    scheduleLoad();
    const unsubscribe = onEvent((event) => { if (shouldRefreshAwbs(event)) scheduleLoad(); });
    return () => { clearTimeout(refreshTimer.current); requestVersion.current += 1; unsubscribe(); };
  }, [scheduleLoad, onEvent]);
  useEffect(() => { if (connected) scheduleLoad(); }, [connected, scheduleLoad]);

  const remove = async (id) => {
    try {
      try { await del(`/awb/${id}`); }
      catch (e) {
        if (!e.message.includes("409")) throw e;
        if (!confirm("AWB sudah terpakai (PAIRED). Hapus dengan force?\nPaket terkait akan menjadi TANPA AWB dan tercatat di audit log.")) return;
        await del(`/awb/${id}?force=true`);
      }
      await load();
      onChanged?.();
    } catch (e) {
      setError(`AWB tidak dapat dihapus: ${e.message}`);
    }
  };

  // DataTables: global search + length menu + paginate
  const q = search.trim().toLowerCase();
  const matches = (a) => [a.awb_number, a.hawb_number, a.part, a.total, a.status, a.status === "PAIRED" ? "complete" : "", a.parcel?.idx, a.clearance_types?.join(", ")].some((v) => String(v ?? "").toLowerCase().includes(q));
  const manifestFilter = Boolean(applied.flight.trim());
  const filteredItems = items.filter((item) => {
    const match = (value, query) => String(value ?? "").toLowerCase().includes(query.trim().toLowerCase());
    const manifest = manifests[item.id]?.data;
    return match(item.awb_number, applied.mawb) && match(item.hawb_number, applied.hawb)
      && match(item.clearance_types?.join(", "), applied.clearance) && match(manifest?.flight_no, applied.flight);
  });
  const fromTime = applied.from ? Date.parse(`${applied.from}:00+07:00`) : -Infinity;
  const toTime = applied.to ? Date.parse(`${applied.to}:00+07:00`) + 60_000 : Infinity;
  const matchesTime = (item) => {
    if (!applied.from && !applied.to) return true;
    const timestamp = captureTimestamp(item);
    return timestamp >= fromTime && timestamp < toTime;
  };
  const rows = grouped
    ? groupAwbs(filteredItems, manifests, { byHawb: true }).filter((group) => group.items.some(matchesTime))
    : filteredItems.filter(matchesTime);
  const filtered = !q ? rows : grouped
    ? rows.filter((group) => group.status.toLowerCase().includes(q) || group.items.some(matches) || group.hawbGroups.some((hawb) => hawb.nomorAju.some((aju) => aju.toLowerCase().includes(q))))
    : rows.filter(matches);
  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const safePage = Math.min(page, totalPages);
  const pageItems = filtered.slice((safePage - 1) * pageSize, safePage * pageSize);
  const pageKey = JSON.stringify(groupManifestRequests(grouped || manifestFilter || loadAllManifests ? items : pageItems));
  useEffect(() => {
    let active = true;
    const queue = JSON.parse(pageKey);
    setManifests({});
    const worker = async () => {
      while (queue.length && active) {
        const ids = queue.shift();
        try {
          const result = await api(`/awb/${ids[0]}/manifest`);
          if (active) setManifests((previous) => ({ ...previous, ...Object.fromEntries(ids.map((id) => [id, result])) }));
        } catch {
          if (active) setManifests((previous) => ({ ...previous, ...Object.fromEntries(ids.map((id) => [id, { status: "unavailable" }])) }));
        }
      }
    };
    const concurrency = Math.min(3, queue.length);
    for (let i = 0; i < concurrency; i++) void worker();
    return () => { active = false; };
  }, [pageKey, attempt]);

  const suggestions = Object.fromEntries(filterFields.map(([key]) => {
    const values = items.flatMap((item) => key === "clearance" ? item.clearance_types ?? [] : [
      key === "mawb" ? item.awb_number : key === "hawb" ? item.hawb_number : manifests[item.id]?.data?.flight_no,
    ]);
    return [key, [...new Set(values.filter(Boolean))].sort()];
  }));

  const statusColor = { PAIRED: "text-ok", WAITING: "st-waiting", CANCELLED: "text-muted" };

  return (
    <div className="data-workspace grid min-w-0 grid-cols-[minmax(0,1fr)] gap-3 w-full">
      <section className="panel label-workspace">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 id="awb-display-mode-title">Mode Tampilan</h3>
          <div className="flex flex-wrap gap-2" role="group" aria-labelledby="awb-display-mode-title">
            <button type="button" className={grouped ? "btn-clay" : "btn-ghost"} aria-pressed={grouped} onClick={() => { setGrouped(true); setPage(1); }}>Grouping HAWB</button>
            <button type="button" className={!grouped ? "btn-clay" : "btn-ghost"} aria-pressed={!grouped} onClick={() => { setGrouped(false); setPage(1); }}>Non-Grouping</button>
          </div>
        </div>
        <TableFilterForm fields={filterFields} values={filters} suggestions={suggestions}
          onFieldFocus={(key) => { if (key === "flight") setLoadAllManifests(true); }}
          onChange={(key, value) => setFilters((current) => ({ ...current, [key]: value }))} onApply={() => {
          const from = normalizeTime(filters.from);
          const to = normalizeTime(filters.to);
          if (from === null || to === null) {
            setDateError("Masukkan waktu X-ray dengan format YYYY-MM-DD HH:MM (WIB).");
            return;
          }
          if (from && to && from > to) {
            setDateError("Waktu akhir harus sama dengan atau setelah waktu mulai.");
            return;
          }
          setDateError("");
          setApplied({ ...filters, from, to });
          setPage(1);
        }} onReset={() => { setDateError(""); setFilters(EMPTY_FILTERS); setApplied(EMPTY_FILTERS); setPage(1); }}>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-4">
            {[["from", "Dari Waktu X-ray (WIB)"], ["to", "Sampai Waktu X-ray (WIB)"]].map(([key, label]) => (
              <label key={key} className="min-w-0 text-xs font-bold">
                {label}
                <span className={`awb-datetime mt-1 block ${filters[key] ? "" : "awb-datetime-empty"}`}>
                  <input type="datetime-local" step={60} className="field" value={filters[key]}
                    onChange={(event) => {
                      const value = event.target.value;
                      setFilters((current) => ({ ...current, [key]: value }));
                      setDateError("");
                    }} />
                  {!filters[key] && <span className="awb-datetime-hint" aria-hidden="true">YYYY-MM-DD HH:MM</span>}
                </span>
              </label>
            ))}
          </div>
          {dateError && <p role="alert" className="text-bad text-xs mt-2">{dateError}</p>}
        </TableFilterForm>
      </section>
    <div className="panel awb-table-panel w-full">
      {error && <p role="alert" className="text-bad text-[11.5px] my-2">{error} <button className="manifest-retry" onClick={load}>Coba lagi</button></p>}

      {/* DataTables top bar: length menu kiri, search kanan */}
      <div className="awb-toolbar flex items-center justify-between flex-wrap gap-3">
        <label className="muted flex items-center gap-2 text-xs">
          <select
            className="select-clay"
            aria-label="Jumlah baris per halaman"
            value={pageSize}
            onChange={(e) => { setPageSize(Number(e.target.value)); setPage(1); }}
          >
            {PAGE_SIZES.map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>
      </div>

      <PaginatedTable compact label="Tabel AWB, dapat digeser horizontal" page={safePage} totalPages={totalPages} onPageChange={setPage}
        recordLabel="AWB" recordCount={grouped ? filtered.reduce((count, group) => count + group.items.length, 0) : filtered.length}
        groupCount={grouped ? filtered.length : undefined}>
        <thead>
          {grouped ? <tr><th>#</th><th>MAWB</th><th>HAWB</th><th>Nomor AJU</th><th>Clearance Type</th><th>Origin</th><th>Destination</th><th>Pieces</th><th>Status</th><th>Waktu X-ray (WIB)</th></tr> :
          <tr><th>#</th><th>MAWB</th><th>HAWB</th><th>Nomor AJU</th><th>Pieces</th><th>Clearance Type</th><th>Origin</th><th>Destination</th><th>Status</th><th>Waktu X-ray (WIB)</th>{!readOnly && <th>Aksi</th>}</tr>}
        </thead>
        <tbody>
          {grouped ? pageItems.map((group, i) => <tr key={group.items[0].id} className="cursor-pointer" onClick={() => onOpenDetail?.(group.items[0].id)}>
            <td className="muted">{(safePage - 1) * pageSize + i + 1}</td>
            <td><strong>{group.mawb || "—"}</strong></td>
            <td><button type="button" className="awb-number" onClick={(event) => { event.stopPropagation(); onOpenDetail?.(group.items[0].id); }}>
              {group.hawbGroups[0].hawb || "—"}
            </button></td>
            <td>{group.hawbGroups[0].nomorAju.join(", ") || "—"}</td>
            <td>{group.items[0].clearance_types?.join(", ") || "—"}</td>
            <td title={group.origin === null ? "Manifest tidak tersedia" : undefined}>{group.origin ?? "…"}</td>
            <td>{warehouse === "bgd" ? "IDCGK" : group.destination || "—"}</td>
            <td>{group.scanned} / {group.status === "LOADING" ? "…" : group.expected ?? "tidak tersedia"}</td>
            <td><span className={`awb-status ${group.status === "COMPLETE" ? "text-ok" : group.status === "INCOMPLETE" ? "st-incomplete" : group.status === "OVER EXPECTED" ? "text-bad" : "st-waiting"}`}>{group.status}</span></td>
            <td>{captureRange(group.items)}</td>
          </tr>) : pageItems.map((a, i) => {
            const captured = captureTimestamp(a);
            const canDelete = a.status !== "PAIRED";
            const title = canDelete ? "Hapus permanen" : "Hapus permanen (force — paket terkait jadi tanpa AWB, tercatat di audit)";
            return (
              <tr key={a.id} className="cursor-pointer" onClick={() => onOpenDetail?.(a.id)}>
                <td className="muted">{(safePage - 1) * pageSize + i + 1}</td>
                <td><button className="awb-number" onClick={(e) => { e.stopPropagation(); onOpenDetail?.(a.id); }}>{a.awb_number}</button></td>
                <td>{a.hawb_number ?? "—"}</td>
                <td>{manifests[a.id]?.data?.nomor_aju || "—"}</td>
                <td>{a.part != null ? `${a.part} / ${a.total ?? "—"}` : "—"}</td>
                <td>{a.clearance_types?.join(", ") || "—"}</td>
                <td title={manifests[a.id]?.status === "unavailable" ? "Manifest tidak tersedia" : undefined}>{manifests[a.id] ? (manifests[a.id].data?.origin ?? "—") : "…"}</td>
                <td>{warehouse === "bgd" ? "IDCGK" : manifests[a.id] ? manifests[a.id].data?.destination || "—" : "…"}</td>
                <td><span className={`awb-status ${statusColor[a.status] ?? ""}`}>{a.status === "PAIRED" ? "COMPLETE" : a.status}</span></td>
                <td>{Number.isFinite(captured) ? formatTableDateTime(captured) : "—"}</td>
                {!readOnly && <td>
                  <button
                    className="awb-row-delete"
                    title={title}
                    aria-label={`Hapus AWB ${a.awb_number}`}
                    onClick={(e) => { e.stopPropagation(); remove(a.id); }}
                  >
                    <TrashIcon /> Hapus
                  </button>
                </td>}
              </tr>
            );
          })}
          {filtered.length === 0 && (
            <tr><td colSpan={grouped || readOnly ? 10 : 11} className="muted text-center !py-10">Tidak ada data AWB yang cocok.</td></tr>
          )}
        </tbody>
      </PaginatedTable>
    </div>
    </div>
  );
}
