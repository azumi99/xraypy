import { formatTableDateTime, parseWibDateTime } from "../tableDates";
import { captureTimestamp } from "../capturePhotos";
import { ceisaTiming } from "../ceisaResponse";
import TableFilterForm from "./TableFilterForm";
import TableFilterSection from "./TableFilterSection";
import TableActionButton from "./TableActionButton";
import TablePagination from "./TablePagination";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import api from "../api";
import { shouldRefreshAwbs } from "../awbEvents";
import ExpandRowButton from "./ExpandRowButton";
import SuccessToast from "./SuccessToast";

const PAGE_SIZES = [10, 20, 50, 100];
const EMPTY_FILTERS = { mawb: "", hawb: "", from: "", to: "" };
const FILTER_FIELDS = [
  ["mawb", "MAWB"], ["hawb", "HAWB"],
  ["from", "Dari waktu foto X-ray (WIB)", "datetime-local"],
  ["to", "Sampai waktu foto X-ray (WIB)", "datetime-local"],
];

function orderedPieces(shipment) {
  return [...shipment.records].sort((a, b) =>
    (a.part ?? Infinity) - (b.part ?? Infinity) || a.id - b.id);
}

function formatTimeRange(first, last, expanded) {
  if (last === null) return "—";
  if (!expanded || first === last) return formatTableDateTime(last);
  return `${formatTableDateTime(first)} – ${formatTableDateTime(last)}`;
}

function groupByHawb(items) {
  const groups = new Map();
  for (const item of items) {
    const hawb = item.hawb_number?.trim();
    const key = hawb ? `hawb:${hawb}` : `awb:${item.id}`;
    if (!groups.has(key)) groups.set(key, {
      key, hawb, shipments: new Map(), firstCapture: null, capture: null, firstCeisa: null, lastCeisa: null,
      firstLabelScan: null, lastLabelScan: null, latestCeisaResponse: null,
    });
    const group = groups.get(key);
    const mawb = item.awb_number?.trim();
    if (!group.shipments.has(mawb)) group.shipments.set(mawb, { id: item.id, total: null, parts: new Set(), records: [] });
    const shipment = group.shipments.get(mawb);
    shipment.records.push(item);
    if (item.part != null) shipment.parts.add(item.part);
    if (Number.isSafeInteger(item.total) && item.total > 0) {
      shipment.total = Math.max(shipment.total ?? 0, item.total);
    }
    const captured = captureTimestamp(item);
    if (Number.isFinite(captured)) {
      group.firstCapture = Math.min(group.firstCapture ?? captured, captured);
      group.capture = Math.max(group.capture ?? captured, captured);
    }
    const labelScan = parseWibDateTime(item.timecreated);
    if (labelScan !== null) {
      group.firstLabelScan = Math.min(group.firstLabelScan ?? labelScan, labelScan);
      group.lastLabelScan = Math.max(group.lastLabelScan ?? labelScan, labelScan);
    }
    const { sent, latest } = ceisaTiming(item);
    if (latest !== null) group.latestCeisaResponse = Math.max(group.latestCeisaResponse ?? latest, latest);
    if (sent !== null) {
      group.firstCeisa = Math.min(group.firstCeisa ?? sent, sent);
      group.lastCeisa = Math.max(group.lastCeisa ?? sent, sent);
    }
  }
  return [...groups.values()];
}

function manifestCreatedAt(manifest) {
  return manifest?.status === "found" ? parseWibDateTime(manifest.data?.created_at) : null;
}

async function loadManifest(id, signal) {
  return api(`/awb/${id}/manifest`, { signal, cache: "no-store" })
    .catch(() => ({ status: "unavailable" }));
}

function shipmentSummary(entries, manifests) {
  const results = entries.map(([, shipment]) => manifests[shipment.id]);
  const times = results.map(manifestCreatedAt).filter((time) => time !== null);
  const quantities = entries.map(([, shipment], index) => {
    const quantity = Number(results[index]?.data?.quantity);
    return shipment.total ?? (Number.isSafeInteger(quantity) && quantity > 0 ? quantity : shipment.parts.size || null);
  });
  const pieces = quantities.every((value) => value !== null) ? quantities.reduce((sum, value) => sum + value, 0) : null;
  return {
    results, quantities, pieces,
    firstManifestTime: times.length ? Math.min(...times) : null,
    manifestTime: times.length ? Math.max(...times) : null,
  };
}

export default function MatrixTab({ onEvent, connected }) {
  const [items, setItems] = useState(null);
  const [error, setError] = useState(false);
  const [revision, setRevision] = useState(0);
  const [filters, setFilters] = useState(EMPTY_FILTERS);
  const [applied, setApplied] = useState(EMPTY_FILTERS);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [grouped, setGrouped] = useState(true);
  const [manifests, setManifests] = useState({});
  const [expanded, setExpanded] = useState(null);
  const exportDialog = useRef(null);
  const exportRequest = useRef(null);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  const [exportNotice, setExportNotice] = useState(null);
  const closeExportNotice = useCallback(() => setExportNotice(null), []);
  useEffect(() => () => exportRequest.current?.abort(), []);

  useEffect(() => onEvent((event) => {
    if (shouldRefreshAwbs(event)) setRevision((value) => value + 1);
  }), [onEvent]);

  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const result = await api("/awb", { signal: controller.signal, cache: "no-store" });
        if (!controller.signal.aborted) {
          setItems([...result.items].sort((a, b) => b.id - a.id));
          setError(false);
        }
      } catch {
        if (!controller.signal.aborted) setError(true);
      }
    }, 100);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [revision, connected]);

  const groups = useMemo(() => groupByHawb(items ?? []), [items]);
  const mawbTerm = applied.mawb.trim().toLowerCase();
  const hawbTerm = applied.hawb.trim().toLowerCase();
  const fromTime = applied.from ? Date.parse(`${applied.from}+07:00`) : -Infinity;
  const toTime = applied.to ? Date.parse(`${applied.to}+07:00`) : Infinity;
  const invalidRange = Boolean(filters.from && filters.to && filters.from > filters.to);
  const filtered = groups.filter(({ hawb, shipments, capture }) =>
    (!mawbTerm || [...shipments.keys()].some((mawb) => mawb?.toLowerCase().includes(mawbTerm))) &&
    (hawb ?? "").toLowerCase().includes(hawbTerm) &&
    ((!applied.from && !applied.to) ||
      (capture !== null && capture >= fromTime && capture < toTime + 60_000)));
  const suggestions = useMemo(() => ({
    mawb: [...new Set(groups.flatMap(({ shipments }) => [...shipments.keys()]).filter(Boolean))].sort(),
    hawb: groups.map(({ hawb }) => hawb).filter(Boolean).sort(),
  }), [groups]);
  const records = filtered.flatMap(({ hawb, shipments }) => [...shipments].flatMap(([mawb, shipment]) =>
    orderedPieces(shipment).map((item) => ({ item, hawb, mawb, shipment }))));
  const tableRows = grouped ? filtered : records;
  const pages = Math.max(1, Math.ceil(tableRows.length / pageSize));
  const current = Math.min(page, pages);
  const visible = tableRows.slice((current - 1) * pageSize, current * pageSize);
  const manifestIds = grouped
    ? visible.flatMap(({ hawb, shipments }) =>
      hawb ? [...shipments].filter(([mawb]) => mawb).map(([, shipment]) => shipment.id) : [])
    : visible.flatMap(({ hawb, mawb, shipment }) => hawb && mawb ? [shipment.id] : []);
  const manifestKey = JSON.stringify([...new Set(manifestIds)]);

  useEffect(() => {
    const controller = new AbortController();
    const queue = JSON.parse(manifestKey);
    const lookup = async () => {
      while (queue.length && !controller.signal.aborted) {
        const id = queue.shift();
        const manifest = await loadManifest(id, controller.signal);
        if (!controller.signal.aborted) setManifests((previous) => ({ ...previous, [id]: manifest }));
      }
    };
    for (let i = Math.min(3, queue.length); i > 0; i--) void lookup();
    return () => controller.abort();
  }, [manifestKey, revision, connected]);

  const download = async (format) => {
    if (exportRequest.current) return;
    const controller = new AbortController();
    exportRequest.current = controller;
    setExporting(true);
    setExportError("");
    try {
      const results = { ...manifests };
      const queue = filtered.flatMap(({ hawb, shipments }) => hawb
        ? [...shipments].filter(([mawb, { id }]) => mawb && (!results[id] || results[id].status === "unavailable"))
          .map(([, { id }]) => id)
        : []);
      await Promise.all(Array.from({ length: Math.min(queue.length, 3) }, async () => {
        while (queue.length && !controller.signal.aborted) {
          const id = queue.shift();
          results[id] = await loadManifest(id, controller.signal);
        }
      }));
      if (controller.signal.aborted) return;
      const rows = filtered.flatMap(({ hawb, shipments }) =>
        [...shipments].flatMap(([mawb, shipment]) => {
          const manifestTime = manifestCreatedAt(results[shipment.id]);
          return orderedPieces(shipment).map((item) => {
            const captured = captureTimestamp(item);
            const { sent, latest } = ceisaTiming(item);
            const labelScan = parseWibDateTime(item.timecreated);
            return {
              mawb: mawb || "",
              hawb: hawb || "",
              pieces: item.part ?? null,
              manifest_at: manifestTime === null ? "" : formatTableDateTime(manifestTime),
              label_scanned_at: labelScan === null ? "" : formatTableDateTime(labelScan),
              xray_at: Number.isFinite(captured) ? formatTableDateTime(captured) : "",
              ceisa_at: sent === null ? "" : formatTableDateTime(sent),
              ceisa_response_at: latest === null ? "" : formatTableDateTime(latest),
            };
          });
        }));
      const response = await fetch("/api/awb/matrix/export", {
        method: "POST", signal: controller.signal,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ format, rows }),
      });
      if (!response.ok) throw new Error("Export gagal");
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `matrix.${format}`;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      exportDialog.current?.close();
      setExportNotice({ format, count: rows.length });
    } catch {
      if (!controller.signal.aborted) setExportError("File gagal dibuat. Coba lagi.");
    } finally {
      exportRequest.current = null;
      if (!controller.signal.aborted) setExporting(false);
    }
  };

  return (
    <div className="data-workspace label-workspace grid min-w-0 grid-cols-[minmax(0,1fr)] gap-3">
      <TableFilterSection label="Filter Matrix">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
          <h3 id="matrix-display-mode">Mode Tampilan</h3>
          <div className="flex flex-wrap gap-2" role="group" aria-labelledby="matrix-display-mode">
            {[[true, "Grouping HAWB"], [false, "Non-Grouping"]].map(([mode, label]) => (
              <button key={label} type="button" className={grouped === mode ? "btn-clay" : "btn-ghost"}
                aria-pressed={grouped === mode} onClick={() => { setGrouped(mode); setPage(1); setExpanded(null); }}>
                {label}
              </button>
            ))}
          </div>
        </div>
        <TableFilterForm fields={FILTER_FIELDS} values={filters} suggestions={suggestions}
          onChange={(key, value) => setFilters((current) => ({ ...current, [key]: value }))}
          applyDisabled={invalidRange} invalidNativeFields={invalidRange} onApply={() => {
          if (invalidRange) return;
          setApplied(filters);
          setPage(1);
        }} onReset={() => { setFilters(EMPTY_FILTERS); setApplied(EMPTY_FILTERS); setPage(1); }}>
          {invalidRange && <p role="alert" className="text-bad text-sm mt-3">
            Waktu akhir harus sama dengan atau setelah waktu mulai.
          </p>}
        </TableFilterForm>
      </TableFilterSection>
      <section className="panel awb-table-panel">
        {error && <p role="alert" className="text-bad mb-3">Data Matrix gagal dimuat.{" "}
          <button type="button" className="btn-ghost" onClick={() => setRevision((value) => value + 1)}>Coba lagi</button>
        </p>}
        <div className="awb-toolbar flex items-center justify-between flex-wrap gap-3">
          <select className="select-clay" aria-label="Jumlah baris per halaman" value={pageSize}
            onChange={(event) => {
              setPageSize(Number(event.target.value));
              setPage(1);
            }}>
            {PAGE_SIZES.map((size) => <option key={size} value={size}>{size}</option>)}
          </select>
          <TableActionButton primary disabled={!filtered.length} onClick={() => {
            setExportError("");
            setExportNotice(null);
            exportDialog.current?.showModal();
          }}>Export</TableActionButton>
        </div>
        <div className="awb-table-scroll" tabIndex={0} role="region" aria-label="Tabel Matrix, dapat digeser horizontal">
          <table className="awb-data-table w-full whitespace-nowrap">
            <thead><tr>{grouped && <th scope="col" aria-label="Buka atau tutup rincian" className="w-12" />}<th scope="col">MAWB</th><th scope="col">HAWB</th><th scope="col">Pieces</th>
              <th scope="col">Waktu dibuat di manifest (WIB)</th><th scope="col">Waktu scan label (WIB)</th>
              <th scope="col">Waktu foto X-ray terakhir (WIB)</th>
              <th scope="col">Waktu kirim CEISA (WIB)</th><th scope="col">Waktu respons CEISA terakhir (WIB)</th></tr></thead>
            <tbody>
              {!visible.length && <tr><td colSpan={grouped ? 9 : 8} className="muted text-center !py-8">
                {error ? "Data tidak tersedia." : items === null ? "Memuat data…" : "Tidak ada AWB yang cocok."}
              </td></tr>}
              {!grouped && visible.map(({ item, hawb, mawb, shipment }) => {
                const manifest = manifests[shipment.id];
                const { quantities, manifestTime } = shipmentSummary([[mawb, shipment]], manifests);
                const captured = captureTimestamp(item);
                const { sent, latest } = ceisaTiming(item);
                const labelScan = parseWibDateTime(item.timecreated);
                return <tr key={item.id}>
                  <td>{mawb || "—"}</td><td>{hawb || "—"}</td>
                  <td>Part {item.part ?? "—"} / {quantities[0] ?? "—"}</td>
                  <td>{manifestTime === null && hawb && mawb && !manifest ? "Memuat…" : formatTimeRange(manifestTime, manifestTime, false)}</td>
                  <td>{formatTimeRange(labelScan, labelScan, false)}</td>
                  <td>{Number.isFinite(captured) ? formatTableDateTime(captured) : "—"}</td>
                  <td>{formatTimeRange(sent, sent, false)}</td>
                  <td>{formatTimeRange(latest, latest, false)}</td>
                </tr>;
              })}
              {grouped && visible.map(({
                key, hawb, shipments, firstCapture, capture, firstCeisa, lastCeisa,
                firstLabelScan, lastLabelScan, latestCeisaResponse,
              }) => {
                const entries = [...shipments];
                const { results, quantities, pieces, firstManifestTime, manifestTime } = shipmentSummary(entries, manifests);
                const pending = hawb && entries.some(([mawb], index) => mawb && !results[index]);
                const isExpanded = expanded === key;
                const toggleDetails = () => setExpanded(isExpanded ? null : key);
                return <Fragment key={key}>
                  <tr className={isExpanded ? "cursor-pointer font-bold" : "cursor-pointer"} onClick={toggleDetails}>
                    <td><ExpandRowButton expanded={isExpanded}
                      label={`Rincian Pieces ${hawb || entries[0][0] || ""}`} onToggle={toggleDetails} /></td>
                    <td>{[...shipments.keys()].filter(Boolean).join(", ") || "—"}</td>
                    <td>{hawb || "—"}</td>
                    <td>{pieces ?? "—"}</td>
                    <td>{manifestTime === null && pending ? "Memuat…" : formatTimeRange(firstManifestTime, manifestTime, isExpanded)}</td>
                    <td>{formatTimeRange(firstLabelScan, lastLabelScan, isExpanded)}</td>
                    <td>{formatTimeRange(firstCapture, capture, isExpanded)}</td>
                    <td>{formatTimeRange(firstCeisa, lastCeisa, isExpanded)}</td>
                    <td>{formatTimeRange(latestCeisaResponse, latestCeisaResponse, false)}</td>
                  </tr>
                  {isExpanded && entries.flatMap(([mawb, shipment], index) => {
                    const manifestTime = manifestCreatedAt(results[index]);
                    const records = orderedPieces(shipment);
                    const missing = (quantities[index] ?? 0) - shipment.parts.size;
                    return [
                      ...records.map((item) => {
                        const captured = captureTimestamp(item);
                        const { sent, latest } = ceisaTiming(item);
                        const labelScan = parseWibDateTime(item.timecreated);
                        return <tr key={item.id} className="bg-[var(--bg)]">
                          <td></td>
                          <td className="muted">{mawb || "—"}</td>
                          <td className="muted">{hawb || "—"}</td>
                          <td>Part {item.part ?? "—"} / {quantities[index] ?? "—"}</td>
                          <td>{manifestTime === null ? "—" : formatTableDateTime(manifestTime)}</td>
                          <td>{formatTimeRange(labelScan, labelScan, false)}</td>
                          <td>{Number.isFinite(captured) ? formatTableDateTime(captured) : "—"}</td>
                          <td>{formatTimeRange(sent, sent, false)}</td>
                          <td>{formatTimeRange(latest, latest, false)}</td>
                        </tr>;
                      }),
                      missing > 0 && <tr key={`missing-${shipment.id}`} className="bg-[var(--bg)]">
                        <td colSpan={9} className="muted">{missing} part belum tercatat untuk MAWB {mawb || "—"}.</td>
                      </tr>,
                    ];
                  })}
                </Fragment>;
              })}
            </tbody>
          </table>
        </div>
        <TablePagination page={current} totalPages={pages} onPageChange={setPage}
          summary={`${records.length} piece · ${grouped ? `${filtered.length} grup` : "Non-Grouping"}`} />
      </section>
      {exportNotice && <SuccessToast title="Export Matrix berhasil" onClose={closeExportNotice}>
        {exportNotice.count} baris piece diekspor ke {exportNotice.format.toUpperCase()}.
      </SuccessToast>}
      <dialog ref={exportDialog} aria-labelledby="matrix-export-title"
        className="panel m-auto w-96 max-w-[calc(100%_-_2rem)] text-[var(--text)] backdrop:bg-black/50"
        onCancel={(event) => { if (exporting) event.preventDefault(); }}>
        <h3 id="matrix-export-title">Export Matrix</h3>
        <p className="muted text-sm mt-2">{filtered.reduce((sum, group) => sum + [...group.shipments.values()]
          .reduce((count, shipment) => count + shipment.records.length, 0), 0)} baris piece sesuai filter aktif.</p>
        {exportError && <p role="alert" className="text-bad mt-3">{exportError}</p>}
        {exporting && <p role="status" className="muted mt-3">Menyiapkan file…</p>}
        <div className="flex flex-wrap gap-3 mt-4">
          <button type="button" className="btn-clay" disabled={exporting} onClick={() => void download("xlsx")}>XLSX</button>
          <button type="button" className="btn-ghost" disabled={exporting} onClick={() => void download("csv")}>CSV</button>
          <button type="button" className="btn-ghost" disabled={exporting} onClick={() => exportDialog.current?.close()}>Batal</button>
        </div>
      </dialog>
    </div>
  );
}
