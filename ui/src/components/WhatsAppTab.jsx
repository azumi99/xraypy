import QRCode from "qrcode";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import api from "../api";
import {
  EMPTY_RECIPIENT, EMPTY_RECIPIENT_FILTERS, MESSAGE_KINDS, MESSAGE_STATUSES, WAREHOUSE_OPTIONS,
  filterRecipients, formatPhone, recipientError, scopeLabels,
} from "../whatsappRecipients";
import Badge from "./Badge";
import PaginatedTable from "./PaginatedTable";
import SuccessToast from "./SuccessToast";
import TableActionButton from "./TableActionButton";
import TableFilterForm from "./TableFilterForm";
import TableWorkspace from "./TableWorkspace";

const BASE = "/api/users/whatsapp";
const STATUS_REFRESH_MS = 5000;
const OUTBOX_PAGE_SIZE = 25;
const CONNECTION = {
  disabled: ["Belum diaktifkan", "neutral"],
  stopped: ["Berhenti", "neutral"],
  connecting: ["Menghubungkan…", "pending"],
  unpaired: ["Belum ditautkan", "warning"],
  connected: ["Terhubung", "success"],
  logged_out: ["Perlu ditautkan ulang", "danger"],
  replaced: ["Dipakai di tempat lain", "danger"],
  error: ["Error", "danger"],
};
const FILTER_FIELDS = [
  ["query", "Nama / Nomor", "text"],
  ["warehouse", "Warehouse", "select", [["", "Semua warehouse"], ...WAREHOUSE_OPTIONS]],
  ["status", "Status", "select", [["", "Semua status"], ["active", "Aktif"], ["inactive", "Nonaktif"]]],
];
const dateTime = new Intl.DateTimeFormat("id-ID", { dateStyle: "short", timeStyle: "medium", timeZone: "Asia/Jakarta" });

async function send(path, method = "GET", body) {
  const response = await fetch(`${BASE}${path}`, {
    method, cache: "no-store",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data?.detail;
    throw new Error(typeof detail === "string" ? detail : detail?.[0]?.msg?.replace(/^Value error, /, "") ?? "Permintaan gagal.");
  }
  return data;
}

function Stat({ label, value }) {
  return <div className="min-w-0 rounded-lg border border-[var(--border)] p-3">
    <p className="muted text-xs font-bold">{label}</p>
    <p className="mt-1 break-all text-xl font-bold">{value ?? "—"}</p>
  </div>;
}

function ConnectionPanel({ status, onChanged }) {
  const [testPhone, setTestPhone] = useState("");
  const [qrImage, setQrImage] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState(null);
  const closeNotice = useCallback(() => setNotice(null), []);
  const state = status?.state ?? "disabled";
  const [label, tone] = CONNECTION[state] ?? [state, "neutral"];
  const canPair = status?.enabled && state !== "connected";
  const qr = canPair ? status?.qr : null;

  useEffect(() => {
    let canceled = false;
    if (qr) {
      QRCode.toDataURL(qr, { width: 248, margin: 4 }).then((image) => {
        if (!canceled) setQrImage({ qr, image });
      }).catch(() => {
        if (!canceled) setError("QR gagal ditampilkan. Coba buat QR baru.");
      });
    }
    return () => { canceled = true; };
  }, [qr]);

  const run = async (name, action) => {
    setBusy(name);
    setError("");
    setNotice(null);
    try { await action(); onChanged(); }
    catch (err) { setError(err.message); }
    finally { setBusy(""); }
  };

  return <section className="panel label-workspace" aria-labelledby="wa-connection-title">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h3 id="wa-connection-title">Koneksi WhatsApp</h3>
        <p className="muted mt-1 text-xs">Nomor pengirim notifikasi Live X-ray. Live berhenti dikirim setelah offline {status?.offline_minutes ?? 5} menit.</p>
      </div>
      <Badge tone={tone}>{label}</Badge>
    </div>
    <div className="mt-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
      <Stat label="Nomor pengirim" value={status?.phone ? formatPhone(status.phone) : "—"} />
      <Stat label="Menunggu dikirim" value={status?.pending ?? "—"} />
      <Stat label="Terkirim 24 jam" value={status?.sent_24h ?? "—"} />
      <Stat label="Gagal 24 jam" value={status?.failed_24h ?? "—"} />
    </div>
    {!status?.enabled && status && <p className="muted mt-4 text-sm" role="status">
      Layanan WhatsApp belum dinyalakan di server. Aktifkan dengan <code>CV_WHATSAPP__ENABLED=true</code> lalu restart service.
      Daftar penerima tetap bisa disiapkan sekarang.
    </p>}
    {status?.error && <p className="text-bad mt-4 text-sm" role="alert">{status.error}</p>}
    {canPair && <div className="mt-4 grid gap-3 rounded-lg border border-[var(--border)] p-4 sm:grid-cols-[auto_1fr]">
      {qrImage?.qr === qr && qr && <img src={qrImage.image} width="248" height="248"
        alt="QR penautan perangkat WhatsApp" className="max-w-full rounded bg-white" />}
      <div className="self-center">
        <p className="text-sm font-bold">Tautkan dengan QR</p>
        <p className="muted my-2 text-sm">Di HP pengirim, buka WhatsApp → Perangkat tertaut → Tautkan perangkat, lalu pindai QR ini.</p>
        <TableActionButton primary disabled={Boolean(busy)} onClick={() => void run("qr", () => send("/qr", "POST"))}>
          {busy === "qr" ? "Memuat QR…" : "Buat QR baru"}
        </TableActionButton>
      </div>
    </div>}
    {state === "connected" && <div className="mt-4 flex flex-wrap items-end gap-3">
      <form className="flex flex-wrap items-end gap-3" onSubmit={(event) => {
        event.preventDefault();
        void run("test", async () => {
          await send("/test", "POST", { phone: testPhone });
          setNotice({ title: "Pesan tes dijadwalkan", message: "Pesan tes masuk antrean." });
        });
      }}>
        <label className="block min-w-64 text-xs font-bold">Kirim pesan tes ke
          <input className="field mt-1 block h-9" inputMode="tel" placeholder="0812xxxxxxxx" value={testPhone} required
            onChange={(event) => setTestPhone(event.target.value)} /></label>
        <TableActionButton type="submit" disabled={busy === "test"}>{busy === "test" ? "Mengirim…" : "Kirim tes"}</TableActionButton>
      </form>
      <TableActionButton disabled={Boolean(busy)} onClick={() => {
        if (window.confirm("Keluarkan nomor pengirim dari WhatsApp? Notifikasi berhenti sampai nomor ditautkan lagi.")) {
          void run("logout", () => send("/logout", "POST"));
        }
      }}>{busy === "logout" ? "Mengeluarkan…" : "Keluarkan perangkat"}</TableActionButton>
    </div>}
    {notice && <SuccessToast title={notice.title} onClose={closeNotice}>{notice.message}</SuccessToast>}
    {error && <p className="text-bad mt-3 text-sm" role="alert">{error}</p>}
  </section>;
}

function RecipientDialog({ draft, onChange, onSubmit, onClose, busy, error }) {
  const dialog = useRef(null);
  useEffect(() => { if (!dialog.current.open) dialog.current.showModal(); }, []);
  const set = (patch) => onChange({ ...draft, ...patch });
  const editing = draft.id != null;

  return <dialog ref={dialog} aria-labelledby="wa-recipient-title"
    className="panel m-auto max-h-[calc(100%_-_2rem)] w-[36rem] max-w-[calc(100%_-_2rem)] overflow-y-auto text-[var(--text)] backdrop:bg-black/60"
    onClose={onClose} onCancel={(event) => { if (busy) event.preventDefault(); }}>
    <h3 id="wa-recipient-title">{editing ? "Edit penerima" : "Tambah penerima"}</h3>
    <form className="mt-5 grid gap-5" onSubmit={onSubmit}>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 [&_.field]:block [&_.field]:h-9">
        <label className="block text-xs font-bold">Nama<input className="field mt-1" maxLength={80} value={draft.name}
          autoFocus={!editing} placeholder="Contoh: Supervisor CAS" onChange={(event) => set({ name: event.target.value })} /></label>
        <label className="block text-xs font-bold">Nomor WhatsApp<input className="field mt-1" inputMode="tel" required
          placeholder="0812xxxxxxxx" value={draft.phone} onChange={(event) => set({ phone: event.target.value })} /></label>
      </div>
      <fieldset className="grid gap-2">
        <legend className="text-sm font-bold">Warehouse yang diikuti</legend>
        <div className="grid gap-2 rounded-lg border border-[var(--border)] p-3 text-sm">
          <label className="flex items-center gap-2"><input type="radio" name="wa-scope" checked={draft.all_warehouses}
            onChange={() => set({ all_warehouses: true })} /> Semua warehouse <span className="muted text-xs">(termasuk warehouse baru)</span></label>
          <label className="flex items-center gap-2"><input type="radio" name="wa-scope" checked={!draft.all_warehouses}
            onChange={() => set({ all_warehouses: false })} /> Pilih warehouse</label>
          {!draft.all_warehouses && <div className="ml-6 flex flex-wrap gap-4">
            {WAREHOUSE_OPTIONS.map(([value, text]) => <label key={value} className="flex items-center gap-2">
              <input type="checkbox" checked={draft.warehouses.includes(value)} onChange={(event) => set({
                warehouses: event.target.checked ? [...draft.warehouses, value] : draft.warehouses.filter((item) => item !== value),
              })} /> {text}
            </label>)}
          </div>}
        </div>
      </fieldset>
      <fieldset className="grid gap-2">
        <legend className="text-sm font-bold">Jenis notifikasi</legend>
        <div className="grid gap-2 rounded-lg border border-[var(--border)] p-3 text-sm">
          <label className="flex items-center gap-2"><input type="radio" name="wa-kind" checked={!draft.notify_stop}
            onChange={() => set({ notify_stop: false })} /> Live aktif saja</label>
          <label className="flex items-center gap-2"><input type="radio" name="wa-kind" checked={draft.notify_stop}
            onChange={() => set({ notify_stop: true })} /> Live aktif & berhenti <span className="muted text-xs">(untuk IT / supervisor)</span></label>
        </div>
      </fieldset>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={draft.active}
        onChange={(event) => set({ active: event.target.checked })} /> Penerima aktif</label>
      {error && <p className="text-bad text-xs" role="alert">{error}</p>}
      <div className="flex flex-wrap justify-end gap-3">
        <button type="button" className="btn-ghost" disabled={busy} onClick={() => dialog.current.close()}>Batal</button>
        <button type="submit" className="btn-clay" disabled={busy}>{busy ? "Menyimpan…" : "Simpan"}</button>
      </div>
    </form>
  </dialog>;
}

function RecipientsPanel({ onChanged }) {
  const [recipients, setRecipients] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [filters, setFilters] = useState(EMPTY_RECIPIENT_FILTERS);
  const [applied, setApplied] = useState(EMPTY_RECIPIENT_FILTERS);
  const [page, setPage] = useState(1);
  const [draft, setDraft] = useState(null);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState("");
  const [notice, setNotice] = useState(null);
  const closeNotice = useCallback(() => setNotice(null), []);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError("");
    try { setRecipients(await send("/recipients")); }
    catch (err) { setLoadError(err.message); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const filtered = useMemo(() => filterRecipients(recipients, applied), [recipients, applied]);
  const pageSize = 25;
  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const rows = filtered.slice((page - 1) * pageSize, page * pageSize);
  const activeCount = recipients.filter((recipient) => recipient.active).length;

  const save = async (event) => {
    event.preventDefault();
    const invalid = recipientError(draft);
    if (invalid) { setFormError(invalid); return; }
    setBusy(true);
    setFormError("");
    const { id, name, phone, all_warehouses, warehouses, notify_stop, active } = draft;
    try {
      const saved = await send(id == null ? "/recipients" : `/recipients/${id}`, id == null ? "POST" : "PUT",
        { name, phone, all_warehouses, warehouses, notify_stop, active });
      setRecipients((current) => [...current.filter((recipient) => recipient.id !== saved.id), saved]
        .sort((a, b) => a.name.localeCompare(b.name) || a.phone.localeCompare(b.phone)));
      setNotice({
        title: id == null ? "Penerima ditambahkan" : "Penerima diperbarui",
        message: formatPhone(saved.phone),
      });
      setDraft(null);
    } catch (err) { setFormError(err.message); }
    finally { setBusy(false); }
  };

  const remove = async (recipient) => {
    if (!window.confirm(`Hapus penerima ${recipient.name || formatPhone(recipient.phone)}? Log pengiriman lama tetap tersimpan.`)) return;
    setNotice(null);
    try {
      await send(`/recipients/${recipient.id}`, "DELETE");
      setRecipients((current) => current.filter((item) => item.id !== recipient.id));
      setNotice({ title: "Penerima dihapus", message: formatPhone(recipient.phone) });
    } catch (err) { setNotice({ title: "Aksi WhatsApp gagal", message: err.message, error: true }); }
  };

  const test = async (recipient) => {
    setNotice(null);
    try {
      await send("/test", "POST", { phone: recipient.phone });
      setNotice({ title: "Pesan tes dijadwalkan", message: `Pesan ke ${formatPhone(recipient.phone)} masuk antrean.` });
      onChanged();
    } catch (err) { setNotice({ title: "Aksi WhatsApp gagal", message: err.message, error: true }); }
  };

  return <>
    <section className="panel label-workspace">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3>Penerima Notifikasi</h3>
          <p className="muted mt-1 text-xs">{recipients.length} nomor · {activeCount} aktif · {recipients.length - activeCount} nonaktif</p>
        </div>
        <TableActionButton primary onClick={() => { setDraft({ ...EMPTY_RECIPIENT }); setFormError(""); setNotice(null); }}>+ Tambah penerima</TableActionButton>
      </div>
      <TableFilterForm fields={FILTER_FIELDS} values={filters}
        onChange={(key, value) => setFilters((current) => ({ ...current, [key]: value }))}
        onApply={() => { setApplied(filters); setPage(1); }}
        onReset={() => { setFilters(EMPTY_RECIPIENT_FILTERS); setApplied(EMPTY_RECIPIENT_FILTERS); setPage(1); }} />
    </section>
    <section className="panel awb-table-panel w-full">
      {notice && <SuccessToast title={notice.title} onClose={closeNotice} error={notice.error}>{notice.message}</SuccessToast>}
      {loadError && <p role="alert" className="text-bad my-2 text-sm">{loadError}{" "}
        <button type="button" className="manifest-retry" onClick={load}>Coba lagi</button></p>}
      <PaginatedTable label="Daftar penerima WhatsApp, dapat digeser horizontal" page={Math.min(page, totalPages)}
        totalPages={totalPages} onPageChange={setPage} summary={`${filtered.length} dari ${recipients.length} penerima`}>
        <thead><tr><th>#</th><th>Nama</th><th>Nomor</th><th>Warehouse</th><th>Notifikasi</th><th>Status</th><th>Aksi</th></tr></thead>
        <tbody>
          {rows.map((recipient, index) => <tr key={recipient.id}>
            <td className="muted">{(page - 1) * pageSize + index + 1}</td>
            <td><strong>{recipient.name || "—"}</strong></td>
            <td className="whitespace-nowrap">{formatPhone(recipient.phone)}</td>
            <td><div className="flex flex-wrap justify-center gap-1.5">
              {scopeLabels(recipient).map((label) => <Badge key={label} tone={recipient.all_warehouses ? "success" : "info"}>{label}</Badge>)}
            </div></td>
            <td>{recipient.notify_stop ? "Aktif & berhenti" : "Aktif saja"}</td>
            <td><Badge tone={recipient.active ? "success" : "danger"}>{recipient.active ? "Aktif" : "Nonaktif"}</Badge></td>
            <td><div className="flex flex-wrap justify-center gap-2">
              <button type="button" className="btn-ghost" onClick={() => { setDraft({ ...recipient }); setFormError(""); setNotice(null); }}>Edit</button>
              <button type="button" className="btn-ghost" onClick={() => test(recipient)}>Tes</button>
              <button type="button" className="btn-ghost text-bad" onClick={() => remove(recipient)}>Hapus</button>
            </div></td>
          </tr>)}
          {!rows.length && <tr><td colSpan={7} className="muted text-center !py-10">
            {loading ? "Memuat penerima…" : loadError ? "Daftar penerima belum tersedia."
              : recipients.length ? "Tidak ada penerima yang cocok dengan filter." : "Belum ada penerima. Tambahkan nomor yang akan menerima notifikasi."}
          </td></tr>}
        </tbody>
      </PaginatedTable>
    </section>
    {draft && <RecipientDialog draft={draft} onChange={setDraft} onSubmit={save} busy={busy} error={formError}
      onClose={() => { setDraft(null); setFormError(""); }} />}
  </>;
}

function OutboxPanel({ refreshKey }) {
  const [page, setPage] = useState(1);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    setError("");
    send(`/outbox?page=${page}`).then((data) => { if (active) setResult(data); })
      .catch((err) => { if (active) setError(err.message); });
    return () => { active = false; };
  }, [page, refreshKey]);

  return <section className="panel awb-table-panel w-full" aria-labelledby="wa-outbox-title">
    <div className="awb-toolbar"><h3 id="wa-outbox-title">Log Pengiriman</h3></div>
    {error ? <p role="alert" className="text-bad text-sm">{error}</p> : !result
      ? <p role="status" className="muted text-center !py-10">Memuat log…</p>
      : <PaginatedTable label="Log pengiriman WhatsApp, dapat digeser horizontal" page={page}
        totalPages={Math.max(1, Math.ceil(result.total / OUTBOX_PAGE_SIZE))} onPageChange={setPage} summary={`${result.total} pesan`}>
        <thead><tr><th>Waktu (WIB)</th><th>Jenis</th><th>Nomor</th><th>Gudang · Mesin</th><th>Status</th><th>Percobaan</th><th>Pesan</th><th>Keterangan</th></tr></thead>
        <tbody>
          {result.items.map((message) => {
            const [kind, kindTone] = MESSAGE_KINDS[message.kind] ?? [message.kind, "neutral"];
            const [state, stateTone] = MESSAGE_STATUSES[message.status] ?? [message.status, "neutral"];
            return <tr key={message.id}>
              <td className="whitespace-nowrap">{dateTime.format(new Date(message.created_at))}</td>
              <td><Badge tone={kindTone}>{kind}</Badge></td>
              <td className="whitespace-nowrap">{formatPhone(message.phone)}</td>
              <td>{message.warehouse ? `${message.warehouse.toUpperCase()} · ${message.machine_id}` : "—"}</td>
              <td><Badge tone={stateTone}>{state}</Badge>
                {message.sent_at && <div className="muted mt-1 text-xs">{dateTime.format(new Date(message.sent_at))}</div>}</td>
              <td>{message.attempts}</td>
              <td className="!text-left min-w-64 whitespace-pre-line text-xs">{message.body}</td>
              <td className="!text-left min-w-48 text-xs">{message.error ? <span className="text-bad">{message.error}</span> : "—"}</td>
            </tr>;
          })}
          {!result.items.length && <tr><td colSpan={8} className="muted text-center !py-10">Belum ada pesan yang dikirim.</td></tr>}
        </tbody>
      </PaginatedTable>}
  </section>;
}

export default function WhatsAppTab() {
  const [status, setStatus] = useState(null);
  const [statusError, setStatusError] = useState("");
  const [refreshKey, setRefreshKey] = useState(0);

  const loadStatus = useCallback(async () => {
    try {
      setStatus(await api("/users/whatsapp/status", { cache: "no-store" }));
      setStatusError("");
    } catch {
      setStatusError("Status WhatsApp gagal dimuat.");
    }
  }, []);

  useEffect(() => {
    let timer;
    let active = true;
    const tick = async () => {
      await loadStatus();
      if (active) timer = setTimeout(tick, STATUS_REFRESH_MS);
    };
    void tick();
    return () => { active = false; clearTimeout(timer); };
  }, [loadStatus]);

  const changed = () => { void loadStatus(); setRefreshKey((key) => key + 1); };

  return <TableWorkspace>
    {statusError && <p role="alert" className="panel text-bad text-sm">{statusError}</p>}
    <ConnectionPanel status={status} onChanged={changed} />
    <RecipientsPanel onChanged={changed} />
    <OutboxPanel refreshKey={refreshKey} />
  </TableWorkspace>;
}
