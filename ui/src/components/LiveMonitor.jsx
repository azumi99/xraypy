import { useCallback, useEffect, useRef, useState } from "react";
import api from "../api";
import ScanQueue from "./ScanQueue";
import { machineFromSearch, machineSearch, pickMachine, streamPath } from "../liveMachines";

const STATUS_REFRESH_MS = 5000;

function FrameMonitorView({ machineId, view, title, thumb = false }) {
  const canvas = useRef(null);
  const [online, setOnline] = useState(false);

  useEffect(() => {
    const element = canvas.current;
    const context = element.getContext("2d");
    let active = true;
    let socket;
    let retry;
    let watchdog;

    function offline() {
      clearTimeout(watchdog);
      context.clearRect(0, 0, element.width, element.height);
      setOnline(false);
    }

    function connect() {
      const url = new URL(streamPath(machineId, view, thumb), window.location.href);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      const current = new WebSocket(url);
      socket = current;
      current.binaryType = "arraybuffer";
      current.onmessage = async ({ data }) => {
        try {
          if (!data.byteLength) {
            offline();
          } else {
            const bitmap = await createImageBitmap(new Blob([data], { type: "image/jpeg" }));
            try {
              if (!active || socket !== current || current.readyState !== WebSocket.OPEN) return;
              if (element.width !== bitmap.width) element.width = bitmap.width;
              if (element.height !== bitmap.height) element.height = bitmap.height;
              context.drawImage(bitmap, 0, 0);
              clearTimeout(watchdog);
              watchdog = setTimeout(offline, 10000);
              setOnline(true);
            } finally {
              bitmap.close();
            }
          }
          if (current.readyState === WebSocket.OPEN) current.send("ok");
        } catch {
          current.close();
        }
      };
      current.onclose = () => {
        if (!active) return;
        retry = setTimeout(connect, 2000);
      };
    }

    connect();
    return () => {
      active = false;
      clearTimeout(retry);
      clearTimeout(watchdog);
      socket.close();
    };
  }, [machineId, view, thumb]);

  const image = <canvas ref={canvas} className="aspect-video w-full rounded-lg bg-black" role="img" aria-label={title} />;
  if (thumb) return image;
  return <section className="panel min-w-0">
    <div className="mb-3 flex items-center justify-between gap-2">
      <h3>{title}</h3>
      <span role="status" className={online ? "text-ok" : "muted"}>{online ? "Live" : "Offline"}</span>
    </div>
    {image}
  </section>;
}

function StatusLabel({ machine }) {
  const live = machine.status === "live";
  return <span className={`text-xs font-bold ${live ? "text-ok" : "muted"}`}>{live ? "Live" : "Offline"}</span>;
}

function queueText(machine) {
  if (machine.waiting == null) return "Antrean tidak tersedia";
  return `${machine.waiting} AWB menunggu`;
}

function lastSeen(machine) {
  if (machine.status === "live" || !machine.last_frame_at) return null;
  return `Frame terakhir ${new Date(machine.last_frame_at * 1000).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" })}`;
}

function MachineGrid({ machines, onSelect }) {
  return <section aria-label="Mesin X-ray" className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
    {machines.map((machine) => (
      <button key={machine.machine_id} type="button" onClick={() => onSelect(machine.machine_id)}
        className="panel min-w-0 text-left transition hover:border-[var(--text-muted)]"
        aria-label={`Buka ${machine.name}`}>
        <div className="mb-2 flex items-center justify-between gap-2">
          <h3 className="truncate">{machine.name}</h3>
          <StatusLabel machine={machine} />
        </div>
        {machine.status === "live"
          ? <FrameMonitorView machineId={machine.machine_id} view="top" title={`${machine.name} tampak atas`} thumb />
          : <div className="muted grid aspect-video place-items-center rounded-lg bg-black text-xs">
            {lastSeen(machine) ?? "Tidak ada sesi scan"}
          </div>}
        <p className="muted mt-2 text-xs">{queueText(machine)}</p>
      </button>
    ))}
  </section>;
}

function MachineDetail({ machine, warehouse, canGoBack, onBack, onEvent, connected, waitingEventsAvailable, canDelete }) {
  return <div className="grid min-w-0 gap-5">
    <div className="flex items-center justify-between gap-3">
      <div className="flex min-w-0 items-center gap-3">
        {canGoBack && <button type="button" className="btn-ghost" onClick={onBack}>← Semua mesin</button>}
        <h2 className="truncate text-base font-bold">{machine.name}</h2>
      </div>
      <StatusLabel machine={machine} />
    </div>
    <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
      <FrameMonitorView machineId={machine.machine_id} view="top" title="Tampak Atas" />
      <FrameMonitorView machineId={machine.machine_id} view="side" title="Tampak Samping" />
    </div>
    <ScanQueue key={machine.machine_id} warehouse={warehouse} machineId={machine.machine_id} onEvent={onEvent}
      connected={connected} waitingEventsAvailable={waitingEventsAvailable} canDelete={canDelete} monitor />
  </div>;
}

export default function LiveMonitor({ warehouse, onEvent, connected, waitingEventsAvailable, canDelete = false }) {
  const [machines, setMachines] = useState(null);
  const [loadError, setLoadError] = useState(false);
  const [requested, setRequested] = useState(() => machineFromSearch(window.location.search));

  useEffect(() => {
    let active = true;
    let timer;
    async function load() {
      try {
        const data = await api("/live-monitor/machines", { cache: "no-store" });
        if (!active) return;
        setMachines(data.items);
        setLoadError(false);
      } catch {
        if (active) setLoadError(true);
      }
      if (active) timer = setTimeout(load, STATUS_REFRESH_MS);
    }
    load();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [warehouse]);

  useEffect(() => {
    const sync = () => setRequested(machineFromSearch(window.location.search));
    window.addEventListener("popstate", sync);
    return () => window.removeEventListener("popstate", sync);
  }, []);

  const select = useCallback((machineId) => {
    window.history.pushState({}, "", window.location.pathname + machineSearch(window.location.search, machineId));
    setRequested(machineId);
  }, []);

  if (!machines) {
    return <p className={loadError ? "source-error" : "panel muted"} role={loadError ? "alert" : "status"}>
      {loadError ? "Daftar mesin X-ray gagal dimuat. Mencoba lagi…" : "Memuat mesin X-ray…"}
    </p>;
  }
  const machine = pickMachine(machines, requested);
  return <div className="grid min-w-0 gap-4">
    {loadError && <p role="alert" className="source-error">Status mesin gagal diperbarui. Data mungkin belum terbaru.</p>}
    {machine
      ? <MachineDetail machine={machine} warehouse={warehouse} canGoBack={machines.length > 1} onBack={() => select(null)}
        onEvent={onEvent} connected={connected} waitingEventsAvailable={waitingEventsAvailable} canDelete={canDelete} />
      : <MachineGrid machines={machines} onSelect={select} />}
  </div>;
}
