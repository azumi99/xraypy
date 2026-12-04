import ScanQueue from "./ScanQueue";
import { useEffect, useRef, useState } from "react";
import api, { post } from "../api";
import SourceSelect from "./SourceSelect";

export default function LiveTab({ warehouse, frames, session, onSessionChange, onEvent, connected, waitingEventsAvailable, visible, readOnly = false }) {
  const topSource = useRef(null);
  const sideSource = useRef(null);
  const [starting, setStarting] = useState(false);
  const [sessionError, setSessionError] = useState("");
  const start = async () => {
    if (starting) return;
    if (session?.running && !confirm("Session masih berjalan. Hentikan sesi lama dan mulai sesi baru?")) return;
    setStarting(true);
    setSessionError("");
    try {
      // Begin browser camera requests directly from the user's click.
      const prepared = await Promise.all([topSource.current?.prepare(), sideSource.current?.prepare()]);
      if (prepared.some((ok) => ok !== true)) {
        setSessionError("Sumber video belum siap. Periksa pengaturan dan izin kamera di atas.");
        return;
      }
      if (session?.running) await post("/session/stop");
      await post("/session/start");
      await onSessionChange();
    } catch (error) {
      setSessionError(error instanceof Error ? error.message : "Tidak dapat memulai sesi.");
    } finally {
      setStarting(false);
    }
  };
  const stop = async () => {
    await post("/session/stop");
    onSessionChange();
  };

  const [sources, setSources] = useState({ top: "screen", side: "screen", cameras: [] });
  const loadSources = async () => setSources(await api("/sources").catch(() => sources));
  useEffect(() => { if (visible && !readOnly) loadSources(); }, [visible, readOnly]);

  return (
    <div className="grid min-w-0 gap-5">
      <section className="panel min-w-0" aria-label="Kamera X-ray">
        {!readOnly && <div className="mb-4 flex flex-wrap items-center gap-2">
          <button className="btn-clay !px-4 !py-2 !text-xs" onClick={start} disabled={starting}>
            {starting ? "Menyiapkan…" : session?.running ? "Restart Session" : "Start Session"}
          </button>
          <button className="btn-clay-danger !px-4 !py-2 !text-xs" onClick={stop} disabled={starting}>
            Stop
          </button>
          <span className="muted text-[11.5px]">mode: {session?.mode ?? "-"}</span>
        </div>}
        {sessionError && <p role="alert" className="source-error mb-3">{sessionError}</p>}
        <div className="grid grid-cols-1 items-start gap-5 lg:grid-cols-2">
          <VideoSection
            view="top" title="Tampak Atas" src={session?.running ? frames.top : null}
            label={session?.running ? "Menunggu sumber video Tampak Atas..." : readOnly ? "Sesi scan belum aktif" : "Mulai sesi untuk melihat video"}
            warehouse={warehouse} sources={sources} onSaved={loadSources} sourceRef={topSource} readOnly={readOnly}
          />
          <VideoSection
            view="side" title="Tampak Samping" src={session?.running ? frames.side : null}
            label={session?.running ? "Menunggu sumber video Tampak Samping..." : readOnly ? "Sesi scan belum aktif" : "Mulai sesi untuk melihat video"}
            warehouse={warehouse} sources={sources} onSaved={loadSources} sourceRef={sideSource} readOnly={readOnly}
          />
        </div>
      </section>

      <ScanQueue warehouse={warehouse} visible={visible} onEvent={onEvent} connected={connected}
        waitingEventsAvailable={waitingEventsAvailable} />
    </div>
  );
}

export async function refreshSession() {
  return api("/session/state").catch(() => null);
}


function VideoSection({ view, title, src, label, warehouse, sources, onSaved, sourceRef, readOnly }) {
  // rasio section mengikuti rasio frame sumber (diukur tiap frame masuk),
  // jadi demo / screen share / kamera selalu pas penuh — tanpa crop & distorsi
  const [ratio, setRatio] = useState("636 / 308");
  return (
    <section className="w-full min-w-0">
      <div className="video-source-header">
        <div className="flex items-center gap-2">
          <span className="w-2.5 h-2.5 rounded-full bg-[var(--cta)] border-2 border-[var(--text)]" />
          <h3 className="!mb-0 !text-[14px]">{title}</h3>
        </div>
        {!readOnly && <SourceSelect ref={sourceRef} key={`${warehouse}-${view}`} warehouse={warehouse} view={view} value={sources[view]} cameras={sources.cameras ?? []} onSaved={onSaved} />}
      </div>
      <div
        className="live-video-frame w-full rounded-[18px] overflow-hidden border-3 border-[var(--text)] bg-black shadow-[6px_6px_0_var(--text)]"
        style={{ aspectRatio: ratio }}
      >
        {src ? (
          <img
            className="block w-full h-full object-contain"
            alt={title}
            src={`data:image/jpeg;base64,${src}`}
            onLoad={(e) => {
              const r = `${e.target.naturalWidth} / ${e.target.naturalHeight}`;
              setRatio((prev) => (prev === r ? prev : r));
            }}
          />
        ) : (
          <div className="w-full h-full grid place-items-center px-3 text-center text-sm text-muted bg-[var(--bg-cream)]">{label}</div>
        )}
      </div>
    </section>
  );
}
