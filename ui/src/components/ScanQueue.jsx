import { useCallback, useEffect, useRef, useState } from "react";
import api, { del } from "../api";
import { shouldRefreshAwbs } from "../awbEvents";
import { photoPath } from "../photoSync";
import { StatusBadge } from "./Badge";

const PREVIEW_DURATION_MS = 120_000;
const PREVIEW_LIMIT = 3;

function CapturePreview({ label, reference }) {
  const [fallback, setFallback] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const source = reference && (fallback ? photoPath(reference) : `/api/sync/photo?ref=${encodeURIComponent(reference)}`);
  return <div className="min-w-0">
    <p className="muted mb-1 text-xs">{label}</p>
    <div className="grid aspect-video place-items-center overflow-hidden rounded-lg border border-[var(--border)]">
      {source && !unavailable ? <img src={source} alt={label} className="h-full w-full object-contain"
        onError={() => fallback ? setUnavailable(true) : setFallback(true)} />
        : <span className="muted px-1 text-center text-xs">Menunggu foto</span>}
    </div>
  </div>;
}

function queueName(awb) {
  const piece = awb.part != null ? ` koli ${awb.part}/${awb.total ?? "—"}` : "";
  return `${awb.hawb_number ? `HAWB ${awb.hawb_number}` : `MAWB ${awb.awb_number || "—"}`}${piece}`;
}

export function waitingPath(machineId) {
  return machineId ? `/awb/waiting?machine=${encodeURIComponent(machineId)}` : "/awb/waiting";
}

// Entries without a machine predate per-machine queues and can pair with any machine.
export function belongsToMachine(awb, machineId) {
  return !machineId || awb.machine_id == null || awb.machine_id === machineId;
}

export default function ScanQueue({ warehouse, machineId, onEvent, connected, waitingEventsAvailable,
  visible = true, monitor = false, canDelete = false }) {
  const [waiting, setWaiting] = useState([]);
  const [previews, setPreviews] = useState([]);
  const [monitorPreviews, setMonitorPreviews] = useState([]);
  const [waitingError, setWaitingError] = useState(false);
  const [deletingId, setDeletingId] = useState(null);
  const [deleteError, setDeleteError] = useState("");
  const refreshTimer = useRef(null);
  const waitingRequest = useRef(null);
  const requestVersion = useRef(0);

  const scheduleWaitingRefresh = useCallback((delay = 100) => {
    const version = ++requestVersion.current;
    clearTimeout(refreshTimer.current);
    refreshTimer.current = setTimeout(async () => {
      refreshTimer.current = null;
      waitingRequest.current?.abort();
      const request = new AbortController();
      waitingRequest.current = request;
      try {
        const data = await api(waitingPath(machineId), { cache: "no-store", signal: request.signal });
        if (requestVersion.current !== version) return;
        setWaiting(data.items);
        setWaitingError(false);
      } catch {
        if (requestVersion.current === version) setWaitingError(true);
      } finally {
        if (waitingRequest.current === request) waitingRequest.current = null;
      }
    }, delay);
  }, [machineId]);

  useEffect(() => {
    if (!visible) return;
    const controller = new AbortController();
    scheduleWaitingRefresh(0);
    const unsubscribe = onEvent((event) => {
      if (!shouldRefreshAwbs(event)) return;
      if (event.type === "parcel.saved" && event.awb_id != null) {
        setWaiting((current) => current.filter((awb) => String(awb.id) !== String(event.awb_id)));
        scheduleWaitingRefresh(0);
        if (monitor) return;
        const savedAt = Date.now();
        api(`/awb/${encodeURIComponent(event.awb_id)}`, { cache: "no-store", signal: controller.signal })
          .then((awb) => {
            if (controller.signal.aborted || awb.status !== "PAIRED"
                || !awb.parcel || String(awb.parcel.id) !== String(event.id)
                || !belongsToMachine(awb, machineId)) return;
            setPreviews((current) => {
              const scoped = current.filter((entry) => entry.warehouse === warehouse);
              if (scoped.some((entry) => entry.awb.parcel.id === awb.parcel.id)) return current;
              return [...scoped, { awb, warehouse, savedAt }]
                .sort((a, b) => b.savedAt - a.savedAt).slice(0, PREVIEW_LIMIT);
            });
          })
          .catch(() => {});
      } else {
        scheduleWaitingRefresh();
      }
    });
    return () => {
      controller.abort();
      unsubscribe();
      clearTimeout(refreshTimer.current);
      refreshTimer.current = null;
      requestVersion.current += 1;
      waitingRequest.current?.abort();
      waitingRequest.current = null;
    };
  }, [machineId, monitor, onEvent, scheduleWaitingRefresh, visible, warehouse]);

  useEffect(() => {
    if (!monitor || !visible || !machineId) return;
    const controller = new AbortController();
    let timer;
    async function refresh() {
      try {
        const data = await api(`/live-monitor/recent-captures?machine=${encodeURIComponent(machineId)}`, {
          cache: "no-store", signal: controller.signal,
        });
        if (!controller.signal.aborted) setMonitorPreviews(data.items);
      } catch {
        if (!controller.signal.aborted) setMonitorPreviews([]);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(refresh, 3000);
      }
    }
    refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [machineId, monitor, visible, warehouse]);
  useEffect(() => {
    if (visible && connected) scheduleWaitingRefresh(0);
  }, [connected, scheduleWaitingRefresh, visible]);

  useEffect(() => {
    // Keep queues fresh during a socket outage or a rolling backend update.
    if (!visible || (connected && waitingEventsAvailable)) return;
    const poll = setInterval(() => {
      if (refreshTimer.current === null && waitingRequest.current === null) {
        scheduleWaitingRefresh(0);
      }
    }, 2000);
    return () => clearInterval(poll);
  }, [connected, waitingEventsAvailable, scheduleWaitingRefresh, visible]);

  useEffect(() => {
    if (!previews.length) return;
    const oldest = previews.at(-1).savedAt;
    const timer = setTimeout(() => {
      setPreviews((current) => current.filter((entry) => Date.now() - entry.savedAt < PREVIEW_DURATION_MS));
    }, Math.max(0, oldest + PREVIEW_DURATION_MS - Date.now()));
    return () => clearTimeout(timer);
  }, [previews]);

  const remove = async (awb) => {
    const name = queueName(awb);
    if (!window.confirm(`Hapus ${name} dari antrean?\nData AWB ini terhapus permanen. Pastikan paketnya tidak akan masuk X-ray, karena urutan antrean akan maju.`)) return;
    setDeletingId(awb.id);
    setDeleteError("");
    try {
      await del(`/awb/waiting/${awb.id}`);
      setWaiting((current) => current.filter((item) => item.id !== awb.id));
    } catch (error) {
      setDeleteError(error.message.endsWith("409") ? `${name} sudah tidak berstatus Waiting, jadi tidak dihapus.`
        : error.message.endsWith("404") ? `${name} sudah tidak ada di antrean.`
          : `${name} gagal dihapus. Coba lagi.`);
    } finally {
      setDeletingId(null);
      scheduleWaitingRefresh(0);
    }
  };

  const recent = monitor ? monitorPreviews : previews.filter((entry) => entry.warehouse === warehouse).map(({ awb }) => awb);
  return (
    <section className="panel min-w-0" aria-labelledby="live-queue-title">
      <div className="scan-list-heading">
        <div><span className="awb-eyebrow">ANTREAN X-RAY</span><h3 id="live-queue-title">Daftar Scan</h3></div>
        {waiting.length > 0 && <span className="awb-total">{waiting.length} menunggu</span>}
      </div>
      <p className="muted text-xs mt-2 mb-4">AWB diproses sesuai urutan antrean.</p>
      {waitingError && <p role="alert" className="source-error mb-3">Antrean AWB gagal dimuat. Data mungkin belum terbaru.</p>}
      {deleteError && <p role="alert" className="source-error mb-3">{deleteError}</p>}
      <div className={recent.length > 0 ? "grid items-start gap-5 lg:grid-cols-2" : undefined}>
        <div className="min-w-0">
          <ol className="scan-list" aria-label="Antrean AWB menunggu scan">
            {waiting.map((awb, index) => (
              <li key={awb.id} className="scan-list-item">
                <span className="scan-list-index">{String(index + 1).padStart(2, "0")}</span>
                <span className="scan-list-number">
                  <span className="scan-list-waybill"><span className="scan-list-waybill-label">MAWB</span><span>{awb.awb_number || "—"}</span></span>
                  <span className="scan-list-waybill"><span className="scan-list-waybill-label">HAWB</span><span>{awb.hawb_number || "—"}</span></span>
                  <span className="scan-list-pieces">{awb.part != null ? `Piece ${awb.part} dari ${awb.total ?? "—"}` : "Piece —"}</span>
                </span>
                <span className="scan-list-side">
                  <StatusBadge status={awb.status === "REWAITING" ? "Rewaiting" : "Waiting"} />
                  {canDelete && awb.status === "WAITING" && <button type="button" className="scan-list-delete"
                    aria-label={`Hapus ${queueName(awb)} dari antrean`}
                    disabled={deletingId !== null} onClick={() => remove(awb)}>{deletingId === awb.id ? "Menghapus…" : "Hapus"}</button>}
                </span>
              </li>
            ))}
          </ol>
          {waiting.length === 0 && <div className="scan-list-empty">Belum ada AWB dalam antrean.</div>}
        </div>
        {recent.length > 0 && <section aria-label="Baru Dipindai"
          className="min-w-0 border-t border-[var(--border)] pt-4 lg:border-l lg:border-t-0 lg:pl-5 lg:pt-0">
          <h4 className="mb-3 text-sm font-bold">Baru Dipindai</h4>
          <ul className="grid gap-3">
            {recent.map((awb) => (
              <li key={awb.parcel.id} className="min-w-0 rounded-xl border border-[var(--border)] p-3">
                <p className="mb-2 break-words text-sm font-bold">HAWB {awb.hawb_number || "—"}
                  {awb.part != null && <span className="muted ml-2 text-xs font-normal">Koli {awb.part}/{awb.total ?? "—"}</span>}
                </p>
                <div className="grid grid-cols-2 gap-2">
                  <CapturePreview label="Tampak Atas" reference={awb.parcel.crop_ref} />
                  <CapturePreview label="Tampak Samping" reference={awb.parcel.crop_ref_side} />
                </div>
              </li>
            ))}
          </ul>
        </section>}
      </div>
    </section>
  );
}
