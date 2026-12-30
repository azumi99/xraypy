import { useCallback, useEffect, useRef, useState } from "react";

/**
 * Realtime events (parcel.*, session.*, awb.*, machine.*). Auto-reconnects.
 */
export function useStream(enabled = true) {
  const [connected, setConnected] = useState(false);
  const [waitingEventsAvailable, setWaitingEventsAvailable] = useState(false);
  const [lastEvent, setLastEvent] = useState(null);
  const listeners = useRef(new Set());

  useEffect(() => {
    if (!enabled) return;
    let ws, timer, active = true;
    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws/stream`);
      ws.onopen = () => setConnected(true);
      ws.onclose = () => {
        if (!active) return;
        setConnected(false);
        setWaitingEventsAvailable(false);
        timer = setTimeout(connect, 2000);
      };
      ws.onmessage = (ev) => {
        const m = JSON.parse(ev.data);
        if (m.type === "awb.waiting_live") setWaitingEventsAvailable(m.available === true);
        setLastEvent(m);
        listeners.current.forEach((fn) => fn(m));
      };
    };
    connect();
    return () => {
      active = false;
      clearTimeout(timer);
      ws?.close();
    };
  }, [enabled]);

  const onEvent = useCallback((fn) => {
    listeners.current.add(fn);
    return () => listeners.current.delete(fn);
  }, []);

  return { connected, waitingEventsAvailable, lastEvent, onEvent };
}
