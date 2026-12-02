import { useCallback, useEffect, useRef, useState } from "react";
import api from "../api";
import { shouldRefreshAwbs } from "../awbEvents";
import { StatusBadge } from "./Badge";

export default function ScanQueue({ warehouse, onEvent, connected, waitingEventsAvailable, visible = true }) {
  const [waiting, setWaiting] = useState([]);
  const [leaving, setLeaving] = useState([]);
  const [waitingError, setWaitingError] = useState(false);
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
        const data = await api("/awb/waiting", { cache: "no-store", signal: request.signal });
        if (requestVersion.current !== version) return;
        setWaiting(data.items);
        setWaitingError(false);
      } catch {
        if (requestVersion.current === version) setWaitingError(true);
      } finally {
        if (waitingRequest.current === request) waitingRequest.current = null;
        if (requestVersion.current === version) setLeaving([]);
      }
    }, delay);
  }, []);

  useEffect(() => {
    if (!visible) return;
    scheduleWaitingRefresh(0);
    const unsubscribe = onEvent((event) => {
      if (!shouldRefreshAwbs(event)) return;
      if (event.type === "parcel.saved" && event.awb_id != null) {
        setLeaving((current) => [...new Set([...current, event.awb_id])]);
        scheduleWaitingRefresh(650);
      } else {
        scheduleWaitingRefresh();
      }
    });
    return () => {
      unsubscribe();
      clearTimeout(refreshTimer.current);
      refreshTimer.current = null;
      requestVersion.current += 1;
      waitingRequest.current?.abort();
      waitingRequest.current = null;
    };
  }, [onEvent, scheduleWaitingRefresh, visible, warehouse]);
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

  return (
    <section className="panel min-w-0" aria-labelledby="live-queue-title">
      <div className="scan-list-heading">
        <div><span className="awb-eyebrow">ANTREAN X-RAY</span><h3 id="live-queue-title">Daftar Scan</h3></div>
        {waiting.length > 0 && <span className="awb-total">{waiting.length} menunggu</span>}
      </div>
      <p className="muted text-xs mt-2 mb-4">AWB diproses sesuai urutan antrean.</p>
      {waitingError && <p role="alert" className="source-error mb-3">Antrean AWB gagal dimuat. Data mungkin belum terbaru.</p>}
      <ol className="scan-list" aria-label="Antrean AWB menunggu scan">
        {waiting.map((awb, index) => (
          <li key={awb.id} className={`scan-list-item ${leaving.includes(awb.id) ? "scan-list-item-leaving" : ""}`}>
            <span className="scan-list-index">{String(index + 1).padStart(2, "0")}</span>
            <span className="scan-list-number">
              <span className="scan-list-waybill"><span className="scan-list-waybill-label">MAWB</span><span>{awb.awb_number || "—"}</span></span>
              <span className="scan-list-waybill"><span className="scan-list-waybill-label">HAWB</span><span>{awb.hawb_number || "—"}</span></span>
              <span className="scan-list-pieces">{awb.part != null ? `Piece ${awb.part} dari ${awb.total ?? "—"}` : "Piece —"}</span>
            </span>
            <StatusBadge status={leaving.includes(awb.id) ? "Tersimpan" : "Waiting"} />
          </li>
        ))}
      </ol>
      {waiting.length === 0 && <div className="scan-list-empty">Belum ada AWB dalam antrean.</div>}
    </section>
  );
}
