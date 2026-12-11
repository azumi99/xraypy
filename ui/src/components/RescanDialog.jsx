import { useEffect, useRef, useState } from "react";
import { RESCAN_PRIORITIES, RESCAN_REASONS } from "../awbRescans";

export default function RescanDialog({ item, onSubmit, onClose }) {
  const dialog = useRef(null);
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const element = dialog.current;
    if (!element.open) element.showModal();
  }, []);

  const submit = async (event) => {
    event.preventDefault();
    if (!reason || saving) return;
    const form = new FormData(event.currentTarget);
    setSaving(true);
    setError("");
    try {
      await onSubmit({ reason, priority: form.get("priority"), notes: form.get("notes").trim() });
      dialog.current?.close();
    } catch (cause) {
      setError(cause.message || "Pengajuan rescan gagal.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <dialog ref={dialog} aria-labelledby="rescan-title" aria-describedby="rescan-piece"
      className="panel m-auto max-h-[calc(100%_-_2rem)] w-[30rem] max-w-[calc(100%_-_2rem)] overflow-y-auto text-[var(--text)] backdrop:bg-black/60"
      onClose={onClose} onCancel={(event) => { if (saving) event.preventDefault(); }}>
      <h3 id="rescan-title">Rescan X-ray</h3>
      <p id="rescan-piece" className="muted mt-2 break-words text-sm">
        HAWB <strong>{item.hawb_number || "—"}</strong> · Koli <strong>{item.part ?? "—"} / {item.total ?? "—"}</strong>
      </p>
      <form className="mt-5 grid gap-4" onSubmit={submit}>
        <fieldset>
          <legend className="text-sm font-bold">Alasan rescan<span className="text-bad" aria-hidden="true">*</span></legend>
          <div className="mt-2 flex flex-wrap gap-2">
            {RESCAN_REASONS.map((option) => (
              <label className="rescan-reason" key={option}>
                <input type="radio" className="sr-only" name="reason" value={option} required
                  checked={reason === option} onChange={() => setReason(option)} />
                <span className="badge">{option}</span>
              </label>
            ))}
          </div>
        </fieldset>
        <label className="grid gap-2 text-sm font-bold">
          <span>Prioritas<span className="text-bad" aria-hidden="true">*</span></span>
          <select name="priority" className="select-clay w-full" defaultValue="Normal" required>
            {RESCAN_PRIORITIES.map((option) => <option key={option}>{option}</option>)}
          </select>
        </label>
        <label className="grid gap-2 text-sm font-bold">
          <span>Catatan <span className="muted font-normal">(opsional)</span></span>
          <textarea name="notes" rows={3} maxLength={500}
            className="w-full resize-y rounded-lg border border-[var(--border)] bg-[var(--bg-cream)] p-3 font-normal focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--cta)]" />
        </label>
        {error && <p className="text-bad text-xs" role="alert">{error}</p>}
        <div className="flex flex-wrap justify-end gap-3">
          <button type="button" className="btn-ghost" disabled={saving} onClick={() => dialog.current.close()}>Batal</button>
          <button type="submit" className="btn-clay disabled:cursor-not-allowed disabled:opacity-50" disabled={!reason || saving}>{saving ? "Menyimpan…" : "Rescan"}</button>
        </div>
      </form>
    </dialog>
  );
}
