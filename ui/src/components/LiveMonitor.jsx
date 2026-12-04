import { useEffect, useRef, useState } from "react";
import ScanQueue from "./ScanQueue";

function FrameMonitorView({ view, title }) {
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
      const url = new URL(`/api/live-monitor/frames/watch/${view}`, window.location.href);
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
  }, [view]);

  return <section className="panel min-w-0">
    <div className="mb-3 flex items-center justify-between gap-2">
      <h3>{title}</h3>
      <span role="status" className={online ? "text-ok" : "muted"}>{online ? "Live" : "Offline"}</span>
    </div>
    <canvas ref={canvas} className="aspect-video w-full rounded-lg bg-black" role="img" aria-label={title} />
  </section>;
}

export default function LiveMonitor({ warehouse, onEvent, connected, waitingEventsAvailable }) {
  return <div className="grid min-w-0 gap-5">
    <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
      <FrameMonitorView view="top" title="Tampak Atas" />
      <FrameMonitorView view="side" title="Tampak Samping" />
    </div>
    <ScanQueue warehouse={warehouse} onEvent={onEvent} connected={connected}
      waitingEventsAvailable={waitingEventsAvailable} />
  </div>;
}
