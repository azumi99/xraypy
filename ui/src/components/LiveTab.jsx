import ScanQueue from "./ScanQueue";
import { useEffect, useRef, useState } from "react";
import api, { post } from "../api";
import SourceSelect from "./SourceSelect";
import { useFrameCanvas } from "../hooks/useFrameCanvas";

export default function LiveTab({ warehouse, session, onSessionChange, onEvent, connected, waitingEventsAvailable, visible, readOnly = false, canDelete = false }) {
  const topSource = useRef(null);
  const sideSource = useRef(null);
  const [starting, setStarting] = useState(false);
  const [sessionError, setSessionError] = useState("");
  const [hostMachine, setHostMachine] = useState(null);
  const [captureDirection, setCaptureDirection] = useState("");
  const [savingDirection, setSavingDirection] = useState(false);
  const [directionMessage, setDirectionMessage] = useState("");
  const [directionLoadAttempt, setDirectionLoadAttempt] = useState(0);

  useEffect(() => {
    if (!visible || readOnly) return;
    const request = new AbortController();
    setDirectionMessage("");
    setHostMachine(null);
    setCaptureDirection("");
    api("/settings/capture-direction", { cache: "no-store", signal: request.signal })
      .then(({ direction, machine_id, machine_name }) => {
        if (!request.signal.aborted) {
          setCaptureDirection(direction);
          setHostMachine({ id: machine_id, name: machine_name });
        }
      })
      .catch(() => {
        if (!request.signal.aborted) setDirectionMessage("Arah capture gagal dimuat.");
      });
    return () => request.abort();
  }, [visible, readOnly, warehouse, directionLoadAttempt]);

  useEffect(() => {
    if (directionMessage !== "Arah tersimpan.") return;
    const timer = setTimeout(() => setDirectionMessage(""), 2500);
    return () => clearTimeout(timer);
  }, [directionMessage]);

  async function changeDirection(direction) {
    if (!hostMachine || direction === captureDirection || savingDirection) return;
    setSavingDirection(true);
    setDirectionMessage("");
    try {
      const { direction: saved } = await api(
        `/settings/capture-direction?direction=${encodeURIComponent(direction)}&machine_id=${encodeURIComponent(hostMachine.id)}`, { method: "PUT" },
      );
      setCaptureDirection(saved);
      setDirectionMessage(session?.running ? "Arah tersimpan. Restart sesi untuk menerapkan." : "Arah tersimpan.");
    } catch {
      setDirectionMessage("Arah capture gagal disimpan.");
    } finally {
      setSavingDirection(false);
    }
  }

  const start = async () => {
    if (!hostMachine || starting || savingDirection) return;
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
      await post(`/session/start?machine_id=${encodeURIComponent(hostMachine.id)}`);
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
        {!readOnly && <div className="mb-5 grid gap-4 border-b border-[var(--border)] pb-4 md:grid-cols-[1fr_auto]">
          <div className="grid content-start gap-2">
            {hostMachine?.name && <h3 className="text-sm font-extrabold break-words">{hostMachine.name}</h3>}
            <div className="flex flex-wrap gap-2">
              <button className="btn-clay !px-4 !py-2 !text-xs" onClick={start} disabled={!hostMachine || starting || savingDirection}>
                {starting ? "Menyiapkan…" : session?.running ? "Restart Session" : "Start Session"}
              </button>
              <button className="btn-clay-danger !px-4 !py-2 !text-xs" onClick={stop} disabled={starting}>
                Stop
              </button>
            </div>
          </div>
          <div className="grid min-w-0 content-start gap-2">
            <div id="capture-direction-label" className="text-xs font-bold">Arah Capture</div>
            <div role="group" aria-labelledby="capture-direction-label"
              className="grid grid-cols-2 rounded-lg border border-[var(--border)] p-1">
              {[["left_to_right", "Kiri → Kanan"], ["right_to_left", "Kanan → Kiri"]].map(([direction, label]) => (
                <button key={direction} type="button" aria-pressed={captureDirection === direction}
                  className="capture-direction-option rounded-md px-3 py-1.5 text-xs font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--cta)] disabled:cursor-not-allowed"
                  disabled={!captureDirection || savingDirection || starting}
                  onClick={() => changeDirection(direction)}>{label}</button>
              ))}
            </div>
            {(savingDirection || directionMessage) && <div className="flex flex-wrap items-center gap-2">
              <span role="status" className="muted text-xs">
                {savingDirection ? "Menyimpan arah…" : directionMessage}
              </span>
              {!captureDirection && directionMessage && <button type="button" className="btn-ghost !px-2 !py-1 !text-xs"
                onClick={() => setDirectionLoadAttempt((attempt) => attempt + 1)}>Coba lagi</button>}
            </div>}
          </div>
        </div>}
        {sessionError && <p role="alert" className="source-error mb-3">{sessionError}</p>}
        <div className="grid grid-cols-1 items-start gap-5 lg:grid-cols-2">
          <VideoSection
            view="top" title="Tampak Atas" live={visible && Boolean(session?.running)}
            label={session?.running ? "Menunggu sumber video Tampak Atas..." : readOnly ? "Sesi scan belum aktif" : "Mulai sesi untuk melihat video"}
            warehouse={warehouse} sources={sources} onSaved={loadSources} sourceRef={topSource} readOnly={readOnly}
          />
          <VideoSection
            view="side" title="Tampak Samping" live={visible && Boolean(session?.running)}
            label={session?.running ? "Menunggu sumber video Tampak Samping..." : readOnly ? "Sesi scan belum aktif" : "Mulai sesi untuk melihat video"}
            warehouse={warehouse} sources={sources} onSaved={loadSources} sourceRef={sideSource} readOnly={readOnly}
          />
        </div>
      </section>

      <ScanQueue warehouse={warehouse} machineId={session?.machine_id ?? hostMachine?.id} visible={visible}
        onEvent={onEvent} connected={connected} canDelete={canDelete}
        waitingEventsAvailable={waitingEventsAvailable} />
    </div>
  );
}

export async function refreshSession() {
  return api("/session/state").catch(() => null);
}


function FramePreview({ view, title, label, onSize }) {
  const [canvas, online, refused] = useFrameCanvas(`/ws/preview/${view}`, onSize);
  return <>
    <canvas ref={canvas} hidden={!online} className="w-full h-full object-contain" role="img" aria-label={title} />
    {!online && <VideoMessage>{refused
      ? "Preview tidak tersambung ke server. Muat ulang halaman (Ctrl+Shift+R). Jika tetap sama, restart service aplikasi di PC ini."
      : label}</VideoMessage>}
  </>;
}

function VideoMessage({ children }) {
  return <div className="w-full h-full grid place-items-center px-3 text-center text-sm text-muted bg-[var(--bg-cream)]">{children}</div>;
}

function VideoSection({ view, title, live, label, warehouse, sources, onSaved, sourceRef, readOnly }) {
  // rasio section mengikuti rasio frame sumber (diukur saat ukuran frame berubah),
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
        {live ? <FramePreview view={view} title={title} label={label} onSize={(width, height) => setRatio(`${width} / ${height}`)} />
          : <VideoMessage>{label}</VideoMessage>}
      </div>
    </section>
  );
}
