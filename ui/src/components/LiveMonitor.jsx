import { useEffect, useRef, useState } from "react";
import ScanQueue from "./ScanQueue";

function iceServers(header) {
  return (header?.split(/,(?=\s*<)/) ?? []).flatMap((link) => {
    const url = link.match(/^\s*<([^>]+)>/)?.[1];
    if (!url || !/^(?:turns?|stuns?):/.test(url) || !/rel="?ice-server"?/.test(link)) return [];
    const username = link.match(/username="([^"]*)"/)?.[1];
    const credential = link.match(/credential="([^"]*)"/)?.[1];
    return [{ urls: url, ...(username != null && credential != null ? { username, credential } : {}) }];
  });
}

function gatherIce(peer, signal) {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((resolve, reject) => {
    const cleanup = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", abort);
      peer.removeEventListener("icegatheringstatechange", update);
    };
    const abort = () => { cleanup(); reject(new Error("Connection closed")); };
    const update = () => {
      if (peer.iceGatheringState === "complete") { cleanup(); resolve(); }
    };
    const timer = setTimeout(abort, 8000);
    peer.addEventListener("icegatheringstatechange", update);
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) abort();
    else update();
  });
}

function MonitorView({ view, title }) {
  const video = useRef(null);
  const [online, setOnline] = useState(false);

  useEffect(() => {
    const element = video.current;
    const endpoint = `/api/live-monitor/watch/${view}`;
    let active = true;
    let connection;
    let retry;
    let watchdog;

    function stop() {
      clearInterval(watchdog);
      if (!connection) return;
      const { controller, peer, location } = connection;
      connection = null;
      controller.abort();
      if (peer) {
        peer.onconnectionstatechange = null;
        peer.close();
      }
      if (location) void fetch(location, { method: "DELETE", keepalive: true }).catch(() => {});
      element.srcObject = null;
    }

    function reconnect() {
      if (!active) return;
      stop();
      setOnline(false);
      clearTimeout(retry);
      retry = setTimeout(connect, 2000);
    }

    async function connect() {
      const controller = new AbortController();
      const current = { controller };
      const options = { signal: controller.signal, cache: "no-store" };
      connection = current;
      const negotiationTimeout = setTimeout(() => controller.abort(), 20_000);
      try {
        const servers = await fetch(endpoint, { ...options, method: "OPTIONS" });
        if (!servers.ok) throw new Error("Media server offline");
        const peer = new RTCPeerConnection({ iceServers: iceServers(servers.headers.get("Link")) });
        current.peer = peer;
        peer.addTransceiver("video", { direction: "recvonly" });
        peer.ontrack = ({ track }) => {
          if (connection === current) element.srcObject = new MediaStream([track]);
        };
        peer.onconnectionstatechange = () => {
          if (connection === current && ["failed", "disconnected"].includes(peer.connectionState)) reconnect();
        };
        await peer.setLocalDescription(await peer.createOffer());
        await gatherIce(peer, controller.signal);
        const answer = await fetch(endpoint, {
          ...options, method: "POST", headers: { "Content-Type": "application/sdp" },
          body: peer.localDescription.sdp,
        });
        if (!answer.ok) throw new Error("Stream unavailable");
        const location = answer.headers.get("Location");
        if (location?.startsWith(endpoint + "/")) {
          current.location = location;
          if (connection !== current) {
            void fetch(location, { method: "DELETE", keepalive: true }).catch(() => {});
            return;
          }
        }
        await peer.setRemoteDescription({ type: "answer", sdp: await answer.text() });
        if (connection !== current) return;
        let lastTime = 0;
        let lastFrame = Date.now();
        watchdog = setInterval(() => {
          if (element.currentTime !== lastTime && element.readyState >= 2) {
            lastTime = element.currentTime;
            lastFrame = Date.now();
            setOnline(true);
          } else if (Date.now() - lastFrame > 8000) reconnect();
        }, 500);
      } catch {
        if (connection === current) reconnect();
      } finally {
        clearTimeout(negotiationTimeout);
      }
    }

    void connect();
    return () => { active = false; clearTimeout(retry); stop(); };
  }, [view]);

  return <section className="panel min-w-0">
    <div className="mb-3 flex items-center justify-between gap-2">
      <h3>{title}</h3>
      <span role="status" className={online ? "text-ok" : "muted"}>{online ? "Live" : "Offline"}</span>
    </div>
    <video ref={video} autoPlay muted playsInline className="aspect-video w-full rounded-lg bg-black" aria-label={title} />
  </section>;
}

export default function LiveMonitor({ warehouse, onEvent, connected, waitingEventsAvailable }) {
  return <div className="grid min-w-0 gap-5">
    <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
      <MonitorView view="top" title="Tampak Atas" />
      <MonitorView view="side" title="Tampak Samping" />
    </div>
    <ScanQueue warehouse={warehouse} onEvent={onEvent} connected={connected}
      waitingEventsAvailable={waitingEventsAvailable} />
  </div>;
}
