import { StatusBadge } from "./Badge";
import { formatTableDateTime } from "../tableDates";
import TableFilterForm from "./TableFilterForm";
import PaginatedTable from "./PaginatedTable";
import AwbPieceCells, { AWB_PAGE_SIZES, AWB_PJT_CODE_COLUMN, CEISA_TIME_COLUMN, awbPieceColumns, captureTimestamp } from "./AwbPieceCells";
import { useCallback, useEffect, useRef, useState } from "react";
import api, { del } from "../api";
import { TrashIcon } from "../icons";
import { groupAwbs } from "../awbGroups";
import { useAwbDisplayStore } from "../store/awbDisplay";
import { shouldRefreshAwbs } from "../awbEvents";
import { groupManifestRequests } from "../manifestRequests";
import { ceisaResponseSteps, ceisaResponseTimestamp, formatCeisaResponse, formatCeisaStep } from "../ceisaResponse";
import { shipmentLabels } from "../shipmentLabels";

const EMPTY_ITEMS = [];
const filterFieldsFor = (warehouse) => {
  return [["mawb", "MAWB"], ["hawb", "HAWB"], ["clearance", shipmentLabels(warehouse).clearanceType], ["flight", "Flight"], ["status_ceisa", "Status CEISA"], ["bc11", "BC11"]];
};
const EMPTY_FILTERS = { mawb: "", hawb: "", clearance: "", flight: "", bc11: "", status_ceisa: "", from: "", to: "", flight_from: "", flight_to: "", oversized: false };
const MAX_FLIGHT_DAYS = 92; // same limit as the API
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

function captureFilterBound(value, end = false) {
  if (!value) return null;
  const dateOnly = value.length === 10;
  const localTime = dateOnly ? `${value}T00:00` : value;
  const timestamp = Date.parse(`${localTime}:00+07:00`);
  return timestamp + (end ? (dateOnly ? 86_400_000 : 60_000) : 0);
}

export default function AwbTab({ initialCeisaStatus = "", onChanged, onOpenDetail, onEvent, connected, warehouse, readOnly = false }) {
  const pieceColumns = awbPieceColumns(warehouse);
  if (!readOnly) pieceColumns.splice(-1, 0, "Aksi");
  const filterFields = filterFieldsFor(warehouse);
  const labels = shipmentLabels(warehouse);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const grouped = useAwbDisplayStore((s) => s.grouped);
  const setGrouped = useAwbDisplayStore((s) => s.setGrouped);
  const [pageSize, setPageSize] = useState(10);
  const [page, setPage] = useState(1);
  const [manifests, setManifests] = useState({});
  const [filters, setFilters] = useState(() => ({ ...EMPTY_FILTERS, status_ceisa: initialCeisaStatus }));
  const [dateError, setDateError] = useState("");
  const [withTime, setWithTime] = useState({});
  const [applied, setApplied] = useState(() => ({ ...EMPTY_FILTERS, status_ceisa: initialCeisaStatus }));
  const [suggestions, setSuggestions] = useState({});
  const [suggestionField, setSuggestionField] = useState(null);

  const manifestCache = useRef(new Map());
  const publishedManifests = useRef({});
  const previousConnection = useRef(connected);
  const activeLoad = useRef(null);
  const refreshPending = useRef(false);
  const refreshTimer = useRef(null);
  const query = new URLSearchParams({ page, limit: pageSize, grouped });
  for (const [field] of filterFields) {
    if (applied[field].trim()) query.set(field, applied[field].trim());
  }
  if (applied.from) query.set("start", applied.from);
  if (applied.to) query.set("end", applied.to);
  if (applied.flight_from) query.set("flight_from", applied.flight_from);
  if (applied.flight_to) query.set("flight_to", applied.flight_to);
  if (applied.oversized) query.set("oversized", "true");
  const tablePath = `/awb/table?${query}`;

  const load = useCallback(async function loadAwbs() {
    if (activeLoad.current) {
      refreshPending.current = true;
      return;
    }
    const controller = new AbortController();
    activeLoad.current = controller;
    try {
      const data = await api(tablePath, { signal: controller.signal });
      if (controller.signal.aborted) return;
      const lastPage = Math.max(1, Math.ceil(data.row_count / pageSize));
      if (page > lastPage) {
        setPage(lastPage);
        return;
      }
      setResult({ path: tablePath, data });
      setError(null);
    } catch {
      if (!controller.signal.aborted) setError("Daftar AWB tidak dapat dimuat. Data yang ditampilkan mungkin tidak terbaru.");
    } finally {
      if (activeLoad.current === controller) {
        activeLoad.current = null;
        if (refreshPending.current) {
          refreshPending.current = false;
          void loadAwbs();
        }
      }
    }
  }, [tablePath, page, pageSize]);
  const scheduleLoad = useCallback(() => {
    clearTimeout(refreshTimer.current);
    refreshTimer.current = setTimeout(load, 100);
  }, [load]);

  useEffect(() => {
    void load();
    const unsubscribe = onEvent((event) => { if (shouldRefreshAwbs(event)) scheduleLoad(); });
    return () => {
      clearTimeout(refreshTimer.current);
      activeLoad.current?.abort();
      activeLoad.current = null;
      refreshPending.current = false;
      unsubscribe();
    };
  }, [load, scheduleLoad, onEvent]);
  useEffect(() => {
    if (connected && !previousConnection.current) scheduleLoad();
    previousConnection.current = connected;
  }, [connected, scheduleLoad]);

  const currentPage = result?.path === tablePath ? result.data : null;
  const items = currentPage?.items ?? EMPTY_ITEMS;
  const loading = currentPage === null && !error;
  const totalPages = Math.max(1, Math.ceil((result?.data.row_count ?? 0) / pageSize));
  const suggestionQuery = suggestionField ? filters[suggestionField].trim() : "";
  useEffect(() => {
    if (!suggestionField) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      const params = new URLSearchParams({ field: suggestionField, q: suggestionQuery });
      void api(`/awb/table-suggestions?${params}`, { signal: controller.signal })
        .then((options) => {
          if (!controller.signal.aborted) setSuggestions((current) => ({ ...current, [suggestionField]: options }));
        })
        .catch(() => {});
    }, 150);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [suggestionField, suggestionQuery]);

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

  const pageItems = grouped ? groupAwbs(items, manifests, { byHawb: true }) : items;
  const pageKey = JSON.stringify(groupManifestRequests(items));
  useEffect(() => {
    let active = true;
    const cache = manifestCache.current;
    const manifestsAtStart = publishedManifests.current;
    const queue = JSON.parse(pageKey).filter((ids) => ids.some((id) => {
      const entry = cache.get(id);
      return !entry?.result || entry.expires <= Date.now() || entry.result !== manifestsAtStart[id];
    }));
    const worker = async () => {
      while (queue.length && active) {
        const ids = queue.shift();
        let entry = ids.map((id) => cache.get(id)).find((value) => value?.expires > Date.now());
        if (!entry) {
          entry = { expires: Infinity };
          entry.promise = api(`/awb/${ids[0]}/manifest`)
            .catch(() => ({ status: "unavailable" }))
            .then((result) => {
              entry.expires = Date.now() + (result.status === "unavailable" ? 10_000 : 60_000);
              entry.result = result;
              return result;
            });
        }
        for (const id of ids) cache.set(id, entry);
        const result = await entry.promise;
        if (active) {
          publishedManifests.current = {
            ...publishedManifests.current,
            ...Object.fromEntries(ids.map((id) => [id, result])),
          };
          setManifests(publishedManifests.current);
        }
      }
    };
    const concurrency = Math.min(3, queue.length);
    for (let i = 0; i < concurrency; i++) void worker();
    return () => { active = false; };
  }, [pageKey, items]);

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
        <TableFilterForm fields={filterFields} values={filters}
          suggestions={Object.fromEntries(filterFields.map(([key]) => [key, suggestions[key] ?? EMPTY_ITEMS]))}
          onFieldFocus={setSuggestionField}
          onChange={(key, value) => { setSuggestionField(key); setFilters((current) => ({ ...current, [key]: value })); }} onApply={() => {
          const from = captureFilterBound(filters.from);
          const to = captureFilterBound(filters.to, true);
          if (Number.isNaN(from) || Number.isNaN(to)) {
            setDateError("Isi tanggal X-ray yang valid. Jam dan menit opsional.");
            return;
          }
          if (from !== null && to !== null && from >= to) {
            setDateError("Waktu akhir harus sama dengan atau setelah waktu mulai.");
            return;
          }
          if (filters.flight_from && filters.flight_to) {
            const days = (Date.parse(filters.flight_to) - Date.parse(filters.flight_from)) / 86_400_000;
            if (days < 0) {
              setDateError("Tanggal penerbangan sampai harus sama atau setelah tanggal dari.");
              return;
            }
            if (days >= MAX_FLIGHT_DAYS) {
              setDateError(`Rentang tanggal penerbangan maksimal ${MAX_FLIGHT_DAYS} hari.`);
              return;
            }
          }
          setDateError("");
          setApplied({ ...filters, from: from === null ? "" : new Date(from).toISOString(),
            to: to === null ? "" : new Date(to).toISOString() });
          setPage(1);
        }} onReset={() => { setDateError(""); setWithTime({}); setFilters(EMPTY_FILTERS); setApplied(EMPTY_FILTERS); setPage(1); }}>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-4">
            {[["flight_from", "Dari Tanggal Penerbangan"], ["flight_to", "Sampai Tanggal Penerbangan"]].map(([key, label]) => (
              <label key={key} className="block min-w-0 text-xs font-bold">
                {label}
                <span className={`awb-datetime mt-1 block ${filters[key] ? "" : "awb-datetime-empty"}`}>
                  <input type="date" className="field" value={filters[key]}
                    onChange={(event) => {
                      const value = event.target.value;
                      setFilters((current) => ({ ...current, [key]: value }));
                      setDateError("");
                    }} />
                  {!filters[key] && <span className="awb-datetime-hint" aria-hidden="true">YYYY-MM-DD</span>}
                </span>
              </label>
            ))}
            {[["from", "Dari Waktu X-ray (WIB)"], ["to", "Sampai Waktu X-ray (WIB)"]].map(([key, label]) => (
              <div key={key} className="min-w-0 text-xs">
                <label className="block font-bold">
                  {label}
                  <span className={`awb-datetime mt-1 block ${filters[key] ? "" : "awb-datetime-empty"}`}>
                    <input type={withTime[key] ? "datetime-local" : "date"} step={withTime[key] ? 60 : undefined}
                      className="field" value={filters[key]}
                      onChange={(event) => {
                        const value = event.target.value;
                        setFilters((current) => ({ ...current, [key]: value }));
                        setDateError("");
                      }} />
                    {!filters[key] && <span className="awb-datetime-hint" aria-hidden="true">
                      {withTime[key] ? "YYYY-MM-DD HH:MM" : "YYYY-MM-DD"}
                    </span>}
                  </span>
                </label>
                <label className="muted mt-2 inline-flex items-center gap-2">
                  <input type="checkbox" checked={Boolean(withTime[key])} onChange={(event) => {
                    const enabled = event.target.checked;
                    setWithTime((current) => ({ ...current, [key]: enabled }));
                    setFilters((current) => {
                      const day = current[key].slice(0, 10);
                      const value = enabled && day ? `${day}T${key === "from" ? "00:00" : "23:59"}` : day;
                      return { ...current, [key]: value };
                    });
                    setDateError("");
                  }} aria-label={`Pakai jam untuk ${label}`} />
                  Pakai jam
                </label>
              </div>
            ))}
          </div>
          <label className="mt-3 inline-flex items-center gap-2 text-xs font-bold">
            <input type="checkbox" checked={filters.oversized}
              onChange={(event) => { const checked = event.target.checked; setFilters((current) => ({ ...current, oversized: checked })); }} />
            Hanya oversized cargo
          </label>
          {dateError && <p role="alert" className="text-bad text-xs mt-2">{dateError}</p>}
        </TableFilterForm>
      </section>
    <div className="panel awb-table-panel awb-queue-table w-full">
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
            {AWB_PAGE_SIZES.map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>
      </div>

      <PaginatedTable label="Tabel AWB, dapat digeser horizontal" page={page} totalPages={totalPages} onPageChange={setPage}
        recordLabel="AWB" recordCount={result?.data.record_count ?? 0}
        groupCount={grouped ? result?.data.row_count ?? 0 : undefined}>
        <thead>
          {grouped ? <tr><th>#</th><th>MAWB</th><th>HAWB</th><th>BC11</th><th>{labels.clearanceType}</th><th>{warehouse === "bgd" ? labels.pjtCode : AWB_PJT_CODE_COLUMN}</th><th>Origin</th><th>Destination</th><th>Pieces</th><th>Status</th><th>Waktu X-ray (WIB)</th><th>STATUS CEISA</th><th>CEISA Response</th><th>{CEISA_TIME_COLUMN}</th></tr> :
          <tr>{pieceColumns.map((label) => <th key={label}>{label}</th>)}</tr>}
        </thead>
        <tbody>
          {grouped ? pageItems.map((group, i) => {
            const latestStep = group.items.flatMap(ceisaResponseSteps)
              .sort((a, b) => b.code - a.code || b.time.localeCompare(a.time))[0];
            return <tr key={group.items[0].id} className="cursor-pointer" onClick={() => onOpenDetail?.(group.items[0].id)}>
            <td className="muted">{(page - 1) * pageSize + i + 1}</td>
            <td><strong>{group.mawb || "—"}</strong></td>
            <td><button type="button" className="awb-number" onClick={(event) => { event.stopPropagation(); onOpenDetail?.(group.items[0].id); }}>
              {group.hawbGroups[0].hawb || "—"}
            </button></td>
            <td>{(warehouse === "cas" ? group.items[0].bc11 : group.hawbGroups[0].bc11.join(", ")) || "—"}</td>
            <td>{group.items[0].clearance_types?.join(", ") || "—"}</td>
            <td>{group.items[0].pjt_code || "—"}</td>
            <td title={group.origin === null ? "Manifest tidak tersedia" : undefined}>{group.origin ?? "…"}</td>
            <td>{warehouse === "bgd" ? "IDCGK" : group.destination || "—"}</td>
            <td>{group.scanned} / {group.status === "LOADING" ? "…" : group.expected ?? "tidak tersedia"}</td>
            <td><StatusBadge status={group.status} /></td>
            <td>{captureRange(group.items)}</td>
            <td><span className="inline-flex gap-1">
              {[...new Set(group.items.map((item) => (item.status_ceisa ?? "queued").toUpperCase()))].map((status) =>
                <StatusBadge key={status} status={status} />)}
            </span></td>
            <td>{latestStep ? formatCeisaStep(latestStep) : [...new Set(group.items.map(formatCeisaResponse).filter(Boolean))].join(" · ") || "—"}</td>
            <td>{(latestStep ? latestStep.time : [...new Set(group.items.map(ceisaResponseTimestamp).filter(Boolean))].join(" · ")) || "—"}</td>
          </tr>; }) : pageItems.map((a, i) => {
            const canDelete = a.status !== "PAIRED";
            const title = canDelete ? "Hapus permanen" : "Hapus permanen (force — paket terkait jadi tanpa AWB, tercatat di audit)";
            return (
              <tr key={a.id} className="cursor-pointer" onClick={() => onOpenDetail?.(a.id)}>
                <AwbPieceCells item={a} manifest={manifests[a.id]} warehouse={warehouse}
                  number={(page - 1) * pageSize + i + 1} onOpen={() => onOpenDetail?.(a.id)}>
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
                </AwbPieceCells>
              </tr>
            );
          })}
          {pageItems.length === 0 && (
            <tr><td colSpan={grouped ? awbPieceColumns(warehouse).length : pieceColumns.length} className="muted text-center !py-10">{loading ? "Memuat daftar AWB…" : error ? "Daftar belum tersedia." : "Tidak ada data AWB yang cocok."}</td></tr>
          )}
        </tbody>
      </PaginatedTable>
    </div>
    </div>
  );
}
