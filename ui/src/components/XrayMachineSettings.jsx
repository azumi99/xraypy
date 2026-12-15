import { useEffect, useId, useRef, useState } from "react";
import { XrayMachineIcon } from "../icons";
import SettingsSection from "./SettingsSection";

const endpoint = "/api/settings/xray-machines";

async function request(path = "", method = "GET", payload, signal) {
  const response = await fetch(endpoint + path, {
    method, signal, cache: "no-store",
    ...(payload && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) }),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Periksa kembali isian mesin.");
  return data;
}

const fieldGroups = [
  ["Jalur dan kecepatan", [
    ["entryLane", "text", "Jalur masuk"],
    ["entryGate", "text", "Gerbang masuk"],
    ["kodeCaraAngkut", "integer", "Kode cara angkut"],
    ["entrySpeed", "decimal", "Kecepatan masuk"],
    ["entrySpeedView", "text", "Tampilan kecepatan"],
  ]],
  ["Citra dan berat", [
    ["entryIdImage", "text", "ID citra"],
    ["entrySnImage", "text", "Nomor seri citra"],
    ["grossWeight", "decimal", "Berat bruto"],
    ["weightXray", "decimal", "Berat X-ray"],
  ]],
  ["RPM", [
    ["flagGambarRpm", "checkbox", "Gambar RPM"],
    ["flagRpmAlarm", "checkbox", "Alarm RPM"],
  ]],
];

const fields = fieldGroups.flatMap(([, group]) => group);

const emptyDraft = Object.fromEntries(fields.map(([key, type]) => [key, type === "checkbox" ? false : ""]));

export default function XrayMachineSettings() {
  const dialog = useRef(null);
  const dialogTitle = useId();
  const [formError, setFormError] = useState("");
  const [catalog, setCatalog] = useState(null);
  const [selected, setSelected] = useState("");
  const [draft, setDraft] = useState(emptyDraft);
  const [name, setName] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loadAttempt, setLoadAttempt] = useState(0);

  function openEditor(item) {
    setSelected(item?.machine_id ?? "");
    setName(item?.name ?? catalog.next_name);
    setDraft(item?.config ?? catalog.items[0]?.config ?? emptyDraft);
    setFormError("");
    setError("");
    setNotice("");
    dialog.current.showModal();
  }

  useEffect(() => {
    const controller = new AbortController();
    request("", "GET", undefined, controller.signal).then((data) => {
      setCatalog(data);
    }).catch(() => {
      if (!controller.signal.aborted) setError("Daftar mesin X-ray gagal dimuat.");
    });
    return () => controller.abort();
  }, [loadAttempt]);

  async function save(event) {
    event.preventDefault();
    const config = Object.fromEntries(fields.map(([key, type]) => [
      key, type === "integer" || type === "decimal" ? Number(draft[key]) : draft[key],
    ]));
    setSaving(true);
    setFormError("");
    try {
      await request(
        selected ? `/${selected}` : "", selected ? "PUT" : "POST",
        { config },
      );
      const updated = await request();
      setCatalog(updated);
      dialog.current.close();
      setNotice("Data mesin X-ray tersimpan.");
    } catch (cause) {
      setFormError(cause.message || "Data mesin belum tersimpan.");
    } finally {
      setSaving(false);
    }
  }

  async function setDefault(machineId) {
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const result = await request("/host-default", "PUT", { machine_id: machineId });
      setCatalog((previous) => ({ ...previous, ...result }));
      setNotice("Mesin default di PC ini tersimpan.");
    } catch (cause) {
      setError(cause.message || "Mesin default belum tersimpan.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <SettingsSection title="Data Mesin X-ray" status={
      catalog && <button type="button" className="btn-clay machine-settings-action" disabled={saving}
        onClick={() => openEditor(null)}><span aria-hidden="true">+</span> Tambah mesin</button>
    }>
      {!catalog ? (
        <div className="mt-4">
          {error ? <button type="button" className="btn-ghost" onClick={() => {
            setError("");
            setLoadAttempt((previous) => previous + 1);
          }}>Coba lagi</button> : <p role="status">Memuat data mesin X-ray…</p>}
        </div>
      ) : (
        <>
          <div className="machine-settings-list" role="table" aria-label="Daftar mesin X-ray">
            <div className="machine-table-header" role="row">
              <span role="columnheader">Mesin</span>
              <span role="columnheader">Nomor seri (SN)</span>
              <span role="columnheader">Gerbang masuk</span>
              <span role="columnheader">Aksi</span>
            </div>
            {catalog.items.map((item) => {
              const isHostDefault = catalog.can_set_default && item.machine_id === catalog.default_id;
              return (
                <div key={item.machine_id} className="machine-settings-item" role="row" data-default={isHostDefault}>
                  <div className="machine-settings-identity" role="cell">
                    <span className="machine-settings-icon" aria-hidden="true"><XrayMachineIcon /></span>
                    <div className="machine-title-line">
                      <span className="machine-name">{item.name}</span>
                      {isHostDefault && <span className="machine-settings-default">Default di PC ini</span>}
                    </div>
                  </div>
                  <div className="machine-table-value machine-table-serial" role="cell">
                    <span className="machine-mobile-label" aria-hidden="true">Nomor seri (SN)</span>
                    <span>{item.config.entrySnImage || "—"}</span>
                  </div>
                  <div className="machine-table-value" role="cell">
                    <span className="machine-mobile-label" aria-hidden="true">Gerbang masuk</span>
                    <span>{item.config.entryGate || "—"}</span>
                  </div>
                  <div className="machine-settings-row-actions" role="cell">
                    {catalog.can_set_default && !isHostDefault &&
                      <button type="button" className="btn-ghost machine-settings-action" disabled={saving}
                        aria-label={`Jadikan ${item.name} default di PC ini`}
                        onClick={() => setDefault(item.machine_id)}>Default</button>}
                    <button type="button" className="btn-ghost machine-settings-action" disabled={saving}
                      aria-label={`Edit ${item.name}`} onClick={() => openEditor(item)}>Edit</button>
                  </div>
                </div>
              );
            })}
          </div>
          {!catalog.can_set_default && <p className="mt-3">Atur mesin default dari aplikasi lokal di PC capture.</p>}
        </>
      )}
      {notice && <p className="mt-3" role="status">{notice}</p>}
      {error && <p role="alert" className="dashboard-error">{error}</p>}
      <dialog ref={dialog} aria-labelledby={dialogTitle}
        className="panel machine-settings-dialog backdrop:bg-black/60"
        onCancel={(event) => { if (saving) event.preventDefault(); }}>
        <header className="machine-dialog-header">
          <div className="machine-settings-identity">
            <span className="machine-settings-icon" aria-hidden="true"><XrayMachineIcon /></span>
            <div className="min-w-0">
              <h3 id={dialogTitle} className="font-extrabold">{selected ? "Edit mesin X-ray" : "Tambah mesin X-ray"}</h3>
              {selected && <p className="break-words">{name}</p>}
            </div>
          </div>
          <button type="button" className="btn-ghost machine-dialog-close" aria-label="Tutup"
            disabled={saving} onClick={() => dialog.current.close()}>×</button>
        </header>
        <form onSubmit={save}>
          <div className="machine-dialog-body">
            <fieldset disabled={saving}>
              <legend>Identitas mesin</legend>
              <div className="settings-xray-data">
                <label className="text-xs font-bold">Nama mesin
                  <input className="field mt-1" value={name} readOnly />
                </label>
              </div>
            </fieldset>
            {fieldGroups.map(([title, group]) => (
              <fieldset key={title} disabled={saving}>
                <legend>{title}</legend>
                <div className="settings-xray-data">
                  {group.map(([key, type, label]) => {
                    const checkbox = type === "checkbox";
                    const numeric = type === "integer" || type === "decimal";
                    function change(event) {
                      const value = checkbox ? event.target.checked : event.target.value;
                      setDraft((previous) => ({ ...previous, [key]: value }));
                    }
                    return checkbox ? (
                      <label key={key} className="machine-settings-check">
                        <input type="checkbox" checked={draft[key]} onChange={change} />{label}
                      </label>
                    ) : (
                      <label key={key} className="text-xs font-bold">
                        {label}
                        <input className="field mt-1" type={numeric ? "number" : "text"}
                          value={draft[key]} onChange={change} required
                          min={numeric ? 0 : undefined} step={type === "decimal" ? "any" : undefined}
                          maxLength={numeric ? undefined : 128} />
                      </label>
                    );
                  })}
                </div>
              </fieldset>
            ))}
            {formError && <p role="alert" className="dashboard-error">{formError}</p>}
          </div>
          <footer className="machine-dialog-footer">
            <button type="button" className="btn-ghost machine-settings-action" disabled={saving}
              onClick={() => dialog.current.close()}>Batal</button>
            <button type="submit" className="btn-clay machine-settings-action" disabled={saving}>
              {saving ? "Menyimpan…" : "Simpan mesin"}
            </button>
          </footer>
        </form>
      </dialog>
    </SettingsSection>
  );
}
