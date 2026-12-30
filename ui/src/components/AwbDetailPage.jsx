import { ceisaResponseMessage, ceisaResponseSteps, ceisaResponseTimestamp, formatCeisaResponse } from "../ceisaResponse";
import { OVERSIZED_LABEL, capturePhotos } from "../capturePhotos";
import Badge, { StatusBadge } from "./Badge";
import RescanDialog from "./RescanDialog";
import XrayPhotoPreview from "./XrayPhotoPreview";
import { rescanFromAwb, RESCAN_REQUESTS_CHANGED, RESCAN_STATUSES } from "../awbRescans";
import { useEffect, useState } from "react";
import api, { del } from "../api";
import { useAwbDisplayStore } from "../store/awbDisplay";
import { photoPath, photoRefs, photoSyncLabel, photoSyncPaths, photoSyncStatus } from "../photoSync";
import { formatTableDate, formatTableDateTime, formatWibTimestamp } from "../tableDates";

const photoUrl = (ref) => `/api/sync/photo?ref=${encodeURIComponent(ref)}`;
const syncTones = { synced: "success", pending: "pending", failed: "danger", stored: "info", missing: "warning" };

function PhotoSyncBadge({ enabled, items, reference }) {
  const tone = enabled === true ? syncTones[photoSyncStatus(items, reference)] : undefined;
  return <div className="awb-photo-status"><Badge tone={tone}>{photoSyncLabel(enabled, items, reference)}</Badge></div>;
}

function RescanInfo({ item }) {
  const [label, tone] = RESCAN_STATUSES[item.status];
  const fields = [
    ["Alasan", item.reason], ["Prioritas", item.priority], ["Catatan", item.notes],
    ["Pemohon", item.requestedBy],
    ["Waktu pengajuan (WIB)", item.requestedAt ? formatTableDateTime(Date.parse(item.requestedAt)) : null],
  ];
  return <section className="panel label-workspace" aria-labelledby="rescan-info-title">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h3 id="rescan-info-title">Keterangan Rescan</h3>
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={tone}>{label}</Badge>
      </div>
    </div>
    <dl className="awb-info-list">
      {fields.map(([name, value]) => <div key={name}><dt>{name}</dt><dd className="whitespace-pre-wrap">{value || "—"}</dd></div>)}
    </dl>
  </section>;
}

function PhotoImage({ reference, alt, zoomable = false, compact = false }) {
  const sources = [...new Set([photoUrl(reference), photoPath(reference)].filter(Boolean))];
  const [sourceIndex, setSourceIndex] = useState(0);
  const [previewOpen, setPreviewOpen] = useState(false);
  const src = sources[sourceIndex];

  if (!src) return <div className="awb-scan-empty" role="status">Foto tidak dapat dimuat</div>;
  const image = <img src={src} alt={alt} loading="lazy" decoding="async"
    onError={() => setSourceIndex((index) => index + 1)} />;
  if (zoomable) return <>
    <button type="button" className={compact ? "awb-archive-photo" : "awb-scan-image awb-scan-preview-trigger"} aria-haspopup="dialog"
      aria-label={`Buka preview ${alt}`} onClick={() => setPreviewOpen(true)}>
      {compact ? <>
        <img src={src} alt="" loading="lazy" decoding="async"
          onError={() => setSourceIndex((index) => index + 1)} />
        <span>{alt}</span>
      </> : image}
    </button>
    {previewOpen && <XrayPhotoPreview src={src} alt={alt} onClose={() => setPreviewOpen(false)} />}
  </>;
  return (
    <a className="awb-scan-image" href={src} target="_blank" rel="noopener noreferrer" title="Lihat ukuran penuh">
      {image}
    </a>
  );
}

/** Halaman detail AWB (route /awb/:id) — foto 2 POV + info parcel + audit. */
// Same layout as CAS; the BGD manifest (imp_hostawb) has no Nomor AJU.
const BGD_MANIFEST_FIELDS = [
  ["Rute pengiriman", [
    ["MAWB", "mawb"], ["HAWB", "hawb"], ["Tanggal HAWB", "hawb_date"], ["Airlines", "airlines_code"], ["Flight", "flight_no"],
    ["Tanggal penerbangan", "date_of_flight"], ["Pelabuhan asal", "origin"], ["Pelabuhan akhir", "destination"],
  ]],
  ["Kargo", [
    ["Jumlah kemasan", "quantity"], ["Berat bruto", "weight"], ["Volume", "volume"],
    ["HS code", "hs_code"], ["Nomor bag", "bag_number"], ["Deskripsi barang", "description_goods"],
  ]],
  ["Pengirim & Penerima", [
    ["Pengirim", "shipper_name"], ["Alamat pengirim", "shipper_address"],
    ["Kota pengirim", "shipper_city"], ["Negara pengirim", "shipper_country"],
    ["Penerima", "consignee_name"], ["Alamat penerima", "consignee_address"],
    ["Kota penerima", "consignee_city"], ["Negara penerima", "consignee_country"],
  ]],
  ["Dokumen", [
    ["BC11", "bc11"], ["Tanggal BC11", "tgl_bc"], ["Nomor pos", "no_pos"], ["Nomor subpos", "no_sub_pos"],
    ["Nomor sub-subpos", "no_sub_sub_pos"], ["SPPB", "sppb"], ["Tanggal SPPB", "tgl_sppb"],
    ["Tanggal masuk", "date_entry"], ["Waktu masuk", "time_entry"],
  ]],
];

const CAS_MANIFEST_FIELDS = [
  ["Rute pengiriman", [
    ["MAWB", "mawb"], ["Tanggal MAWB", "mawb_date"],
    ["HAWB", "hawb"], ["Tanggal HAWB", "hawb_date"], ["Tanggal penerbangan", "date_of_flight"],
    ["Pelabuhan asal", "origin"], ["Pelabuhan akhir", "destination"],
  ]],
  ["Kargo", [
    ["Jumlah kemasan", "quantity"], ["Jenis kemasan", "package_type"],
    ["Berat bruto", "weight"], ["Volume", "volume"], ["Deskripsi barang", "description_goods"],
  ]],
  ["Pengirim & Penerima", [
    ["Pengirim", "shipper_name"], ["Alamat pengirim", "shipper_address"], ["Negara pengirim", "shipper_country"],
    ["Penerima", "consignee_name"], ["Alamat penerima", "consignee_address"], ["Negara penerima", "consignee_country"],
  ]],
  ["Dokumen", [
    ["Nomor AJU", "nomor_aju"], ["Nomor pos", "no_pos"],
    ["Nomor subpos", "no_sub_pos"], ["Status detail", "status_detail"],
  ]],
];

export default function AwbDetailPage({ id, onBack, onChanged, warehouse, readOnly = false, canRescan = false, rescanDetail = false }) {
  const [rescanTarget, setRescanTarget] = useState(null);
  const [data, setData] = useState(null);
  const awbId = id;
  const rescanRequest = rescanFromAwb(data);
  const saveRescan = async (details) => {
    const response = await fetch(`/api/awb/${rescanTarget.id}/rescan`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(details),
    });
    const updated = await response.json();
    if (!response.ok) throw new Error(typeof updated.detail === "string" ? updated.detail : "Pengajuan rescan gagal.");
    const apply = (item) => item?.id === updated.id ? { ...item, ...updated } : item;
    setData(apply);
    setGroupItems((items) => items.map(apply));
    window.dispatchEvent(new Event(RESCAN_REQUESTS_CHANGED));
  };
  const [notFound, setNotFound] = useState(false);
  const [audit, setAudit] = useState([]);
  const [manifest, setManifest] = useState(null);
  // BGD imports all land at Soekarno-Hatta; the AWB table shows the same IDCGK.
  const manifestData = manifest?.status === "found"
    ? (warehouse === "bgd" ? { destination: "IDCGK", ...manifest.data } : manifest.data) : null;
  // Only fields the manifest actually filled in; the goods description always shows.
  const manifestFields = (warehouse === "cas" ? CAS_MANIFEST_FIELDS : BGD_MANIFEST_FIELDS)
    .map(([title, fields]) => [title, fields.filter(([, key]) => {
      if (key === "description_goods") return true;
      const value = manifestData?.[key];
      return value != null && !["", "-", "—"].includes(String(value).trim());
    })]).filter(([, fields]) => fields.length);
  const [manifestAttempt, setManifestAttempt] = useState(0);
  const [error, setError] = useState(false);
  const [groupItems, setGroupItems] = useState([]);
  const [syncItems, setSyncItems] = useState({});
  const [syncEnabled, setSyncEnabled] = useState(null);
  const groupByHawb = useAwbDisplayStore((state) => state.grouped);
  const grouped = groupByHawb && !rescanDetail;

  const displayedItems = data && !notFound && !error && String(data.id) === String(awbId)
    ? (grouped && groupItems.length ? groupItems.map((item) => String(item.id) === String(data.id) ? data : item) : [data]) : [];
  const refsKey = JSON.stringify(photoRefs(displayedItems));

  useEffect(() => {
    const refs = JSON.parse(refsKey);
    let active = true;
    let inFlight = false;
    setSyncItems({});
    setSyncEnabled(null);
    if (!refs.length) return () => { active = false; };
    const refresh = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const queue = photoSyncPaths(refs);
        const results = [];
        const worker = async () => { while (queue.length) results.push(await api(queue.shift())); };
        await Promise.all(Array.from({ length: Math.min(3, queue.length) }, worker));
        if (active) {
          setSyncItems(Object.assign({}, ...results.map((result) => result?.items ?? {})));
          setSyncEnabled(results.every((result) => result?.enabled === true) ? true : results.every((result) => result?.enabled === false) ? false : null);
        }
      } catch {
        if (active) { setSyncItems({}); setSyncEnabled(null); }
      } finally {
        inFlight = false;
      }
    };
    refresh();
    const timer = setInterval(refresh, 15000);
    return () => { active = false; clearInterval(timer); };
  }, [refsKey]);

  const load = async () => {
    try {
      const d = await api(`/awb/${awbId}`);
      setData(d);
      setNotFound(false);
      setError(false);
      setAudit(d.audit ?? []);
    } catch (e) {
      if (e.message.includes("404")) setNotFound(true);
      else setError(true);
    }
  };

  useEffect(() => { load(); }, [awbId]);
  useEffect(() => {
    let active = true;
    setManifest(null);
    api(`/awb/${awbId}/manifest`, { cache: "no-store" }).then((result) => { if (active) setManifest(result); })
      .catch(() => { if (active) setManifest({ status: "unavailable" }); });
    return () => { active = false; };
  }, [awbId, warehouse, manifestAttempt]);

  useEffect(() => {
    let active = true;
    setGroupItems([]);
    if (!grouped || !data?.awb_number || String(data.id) !== String(id)) return () => { active = false; };
    api("/awb").then(async (result) => {
      if (!active) return;
      const hawb = data.hawb_number?.trim();
      const members = hawb ? result.items.filter((item) =>
        item.awb_number?.trim() === data.awb_number.trim() && item.hawb_number?.trim() === hawb,
      ).sort((x, y) => (x.part ?? Infinity) - (y.part ?? Infinity) || x.id - y.id) : [data];
      const details = await Promise.all(members.map(async (item) => {
        if (String(item.id) === String(data.id) || !item.rescan) return item;
        try {
          const detail = await api(`/awb/${item.id}`);
          return { ...item, rescan_archive: detail.rescan_archive };
        } catch {
          return item;
        }
      }));
      if (active) setGroupItems(details.length ? details : [data]);
    }).catch(() => { if (active) setGroupItems([data]); });
    return () => { active = false; };
  }, [id, data?.id, data?.awb_number, data?.hawb_number, grouped]);

  const forceDelete = async () => {
    if (!confirm("Hapus AWB ini dengan force? Paket terkait akan menjadi TANPA AWB dan tercatat di audit log.")) return;
    await del(`/awb/${id}?force=true`);
    onChanged?.();
    onBack();
  };

  if (notFound || (rescanDetail && data && !rescanRequest)) {
    return (
      <div className="panel">
        <p className="muted">{rescanDetail ? "Pengajuan rescan tidak ditemukan." : "AWB tidak ditemukan."}</p>
        <button className="btn-ghost mt-3" onClick={onBack}>← Kembali</button>
      </div>
    );
  }
  if (error) return <div className="panel" role="alert">Detail AWB tidak dapat dimuat. <button onClick={load}>Coba lagi</button></div>;
  if (!data) return <div className="panel muted">memuat…</div>;


  return (
    <div className="awb-detail awb-detail-redesign">
      <div className="awb-detail-header">
        <div className="awb-shipment-heading">
          <span className="muted text-xs">HAWB</span>
          <h2 className="awb-detail-title">{data.hawb_number || data.awb_number}</h2>
          <p className="muted text-sm">MAWB <strong>{data.awb_number}</strong></p>
        </div>
        {!readOnly && !rescanDetail && (data.status !== "PAIRED" ? (
          <button className="awb-delete" onClick={async () => { await del(`/awb/${id}`); onChanged?.(); onBack(); }}>
            Hapus AWB
          </button>
        ) : (
          <button className="awb-delete" onClick={forceDelete}>
            Hapus dengan Force
          </button>
        ))}
      </div>

      {rescanRequest && <RescanInfo item={rescanRequest} />}
      <section className="awb-scan-panel" aria-labelledby="awb-captures-title">
        <div className="awb-detail-section-title">
          <h3 id="awb-captures-title">Hasil pemindaian</h3>
          <span className="awb-capture-summary">
            <strong>{displayedItems.filter((item) => {
              const photos = capturePhotos(item);
              return item.status !== "REWAITING" && photos.top && photos.side;
            }).length} / {displayedItems.length}</strong> bagian dengan dua foto
          </span>
        </div>
        {displayedItems.map((item) => {
          const ceisaSteps = ceisaResponseSteps(item);
          const ceisaMessage = ceisaResponseMessage(item)
            || (!ceisaSteps.length ? formatCeisaResponse(item) : "");
          const ceisaTime = ceisaMessage && ceisaResponseTimestamp(item);
          const rewaiting = item.status === "REWAITING";
          const parcel = rewaiting ? null : item.parcel;
          const previous = rewaiting ? item.parcel : null;
          const archive = item.rescan_archive?.length ? item.rescan_archive
            : (previous?.crop_ref || previous?.crop_ref_side)
              ? [{ ...previous, captured_at: previous.created_at }] : [];
          const status = item.status === "PAIRED" ? "COMPLETE" : item.status;
          const photos = capturePhotos(item, parcel);
          const views = photos.oversized
            ? [["Foto atas", photos.top, "foto atas barang"], ["Foto samping", photos.side, "foto samping barang"]]
            : [["Tampak Atas", photos.top, "X-ray tampak atas"], ["Tampak Samping", photos.side, "X-ray tampak samping"]];
          const rescan = rescanFromAwb(item);
          const rescanBadge = rescan && RESCAN_STATUSES[rescan.status];
          return (
            <article className="awb-capture-card" key={item.id} aria-labelledby={`awb-capture-${item.id}`}>
              <header className="awb-detail-section-title awb-capture-heading">
                <h4 id={`awb-capture-${item.id}`}>Part {item.part ?? "—"} / {item.total ?? "—"}</h4>
                <div className="flex flex-wrap items-center justify-end gap-2">
                  {rescanBadge ? <Badge tone={rescanBadge[1]}>{rescanBadge[0]}</Badge> : <StatusBadge status={status} />}
                  {photos.oversized && <Badge tone="info">{OVERSIZED_LABEL}</Badge>}
                  <span className="inline-flex items-center gap-1.5">
                    <span className="muted text-xs font-bold">Status CEISA</span>
                    <StatusBadge status={(item.status_ceisa ?? "queued").toUpperCase()} />
                  </span>
                  {canRescan && !rescanDetail && item.status === "PAIRED" && (parcel?.crop_ref || parcel?.crop_ref_side) &&
                      <button type="button" className="btn-ghost awb-rescan-button" aria-haspopup="dialog"
                        aria-label={`Rescan koli ${item.part ?? item.id}`}
                        onClick={() => setRescanTarget(item)}>Rescan</button>}
                </div>
              </header>
              {rescan && !rescanDetail && <p className="muted mt-3 whitespace-pre-wrap break-words text-xs" role="status">
                {rescan.reason} · Prioritas {rescan.priority}{rescan.notes && <> · {rescan.notes}</>}
              </p>}
              <div className="awb-detail-grid awb-capture-grid">
                <div className="awb-scans">
                  {views.map(([label, reference, alt], index) => <div className="awb-scan" key={label}>
                    <h5 className="awb-scan-label">{label}{photos.sources[index] && <span className="muted font-normal"> · {photos.sources[index]}</span>}</h5>
                    {reference ? (
                      <PhotoImage key={reference} reference={reference} alt={`${alt} ${item.hawb_number ?? item.id}`} zoomable />
                    ) : <div className="awb-scan-empty">Belum ada foto {label.toLowerCase()}</div>}
                    {reference && <PhotoSyncBadge enabled={syncEnabled} items={syncItems} reference={reference} />}
                  </div>)}
                </div>
                <section className="awb-capture-info" aria-label={`Informasi AWB #${item.id}`}>
                  <h5>Informasi AWB</h5>
                  <dl className="awb-info-list">
                    {[
                      ["MAWB", item.awb_number], ["HAWB", item.hawb_number],
                      ["Dibuat", formatWibTimestamp(item.created_at)], ["Paired", formatWibTimestamp(item.paired_at)],
                      [photos.oversized ? "Waktu foto fisik" : "Waktu capture", formatWibTimestamp(photos.at)],
                      ...(photos.oversized ? [["Ditandai oleh", photos.capturedBy]] : []),
                    ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd className="tabular-nums">{value ?? "—"}</dd></div>)}
                  </dl>
                  {(ceisaMessage || ceisaSteps.length > 0) && <details className="awb-capture-disclosure">
                    <summary>Riwayat CEISA</summary>
                    {ceisaMessage && <div className="mt-3 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2">
                      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                        <p className="min-w-0 break-words text-xs font-bold">{ceisaMessage}</p>
                        {ceisaTime && <span className="muted text-[11px] tabular-nums">{ceisaTime}</span>}
                      </div>
                    </div>}
                    {ceisaSteps.length > 0 && <ol className="mt-3 grid gap-0">
                      {ceisaSteps.map((step, index) => {
                        const latest = index === ceisaSteps.length - 1;
                        return <li key={`${step.code}:${step.time}:${index}`}
                          className="relative grid grid-cols-[1.75rem_minmax(0,1fr)] gap-2.5 pb-3 last:pb-0">
                          {!latest && <span aria-hidden="true"
                            className="absolute bottom-0 left-[13px] top-7 w-px bg-[var(--border)]" />}
                          <span aria-label={`Kode ${step.code}`}
                            className={`grid h-7 w-7 place-items-center rounded-full border text-xs font-bold tabular-nums ${latest
                              ? "border-[var(--cta)] bg-[#146c43] text-white" : "border-[var(--border)] bg-[var(--bg)]"}`}>
                            {step.code}
                          </span>
                          <div className="min-w-0 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2">
                            <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                              <strong className="min-w-0 break-words text-xs">{step.name || step.label}</strong>
                              {step.time && <span className="muted text-[11px] tabular-nums">{step.time}</span>}
                            </div>
                            {step.label && <div className="mt-1.5"><StatusBadge status={step.label} /></div>}
                          </div>
                        </li>;
                      })}
                    </ol>}
                  </details>}
                  {parcel && <details className="awb-capture-disclosure">
                    <summary>Data teknis</summary>
                    <dl className="awb-info-list">
                      {[
                        ["Parcel ID", parcel.id], ["Idx / seq track", `${parcel.idx ?? "—"} / ${parcel.track_id ?? "—"}`],
                        ["Status paket", parcel.status], ["Batch", parcel.batch_id], ["Mesin X-ray", parcel.device_name],
                        ["Similarity", parcel.sim_score != null ? Number(parcel.sim_score).toFixed(4) : null],
                      ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value ?? "—"}</dd></div>)}
                    </dl>
                  </details>}
                  {item.label_photo_ref && <details className="awb-capture-disclosure">
                    <summary>Foto label QR</summary>
                    <PhotoImage key={item.label_photo_ref} reference={item.label_photo_ref} alt={`Foto label hasil scan QR ${item.hawb_number ?? item.id}`} />
                    <PhotoSyncBadge enabled={syncEnabled} items={syncItems} reference={item.label_photo_ref} />
                  </details>}
                  {archive.length > 0 && (
                    <details className="awb-capture-disclosure">
                      <summary>Arsip Foto X-ray ({archive.length})</summary>
                      {archive.map((entry) => (
                        <div key={entry.queued_at ?? entry.id} className="mt-2 space-y-1">
                          <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 text-xs">
                            {(entry.captured_at || entry.queued_at) && <span className="muted">
                              {formatTableDateTime(Date.parse(entry.captured_at ?? entry.queued_at))} WIB
                            </span>}
                            <span className="min-w-0 break-words">
                              <span className="muted">Mesin X-ray</span> <strong>{entry.device_name || "—"}</strong>
                            </span>
                          </div>
                          <div className="grid grid-cols-2 gap-2">
                            {[["Tampak Atas", entry.crop_ref], ["Tampak Samping", entry.crop_ref_side]].map(([label, ref]) => (
                              <div key={label} className="min-w-0">
                                {ref && <PhotoImage reference={ref} alt={label} zoomable compact />}
                              </div>
                            ))}
                          </div>
                        </div>
                      ))}
                    </details>
                  )}
                </section>
              </div>
            </article>
          );
        })}
      </section>
      {canRescan && rescanTarget && displayedItems.some((item) => item.id === rescanTarget.id) &&
        <RescanDialog item={rescanTarget} onSubmit={saveRescan} onClose={() => setRescanTarget(null)} />}

      <section className="panel manifest-panel">
        <div className="manifest-heading"><div><span className="awb-eyebrow">DATA PENGIRIMAN</span><h3>Manifest</h3><p>Informasi berdasarkan MAWB dan HAWB.</p></div><span className="manifest-reference">{data.awb_number} <span>/</span> {data.hawb_number ?? "—"}</span></div>
        {manifest?.status !== "found" && <div className="manifest-empty" role={manifest?.status === "unavailable" ? "alert" : undefined}>
          <span>{!manifest ? "Memuat manifest..." : manifest.status === "missing_numbers" ? "MAWB dan HAWB diperlukan untuk mencari manifest." : manifest.status === "not_found" ? "Manifest tidak ditemukan untuk MAWB dan HAWB ini." : "Manifest tidak tersedia saat ini."}</span>
          {manifest?.status === "unavailable" && <button className="manifest-retry" onClick={() => setManifestAttempt((n) => n + 1)}>Coba lagi</button>}
        </div>}
        {manifest?.status === "found" && (manifestData && manifestFields.length ? (
          <div className="manifest-groups">
            {manifestFields.map(([title, fields]) => (
              <div className="manifest-group" key={title}>
                <h4>{title}</h4>
                <dl>
                  {fields.map(([label, key]) => <div key={key}>
                    <dt>{label}</dt>
                    <dd className={key === "description_goods" ? "whitespace-pre-line" : undefined}>
                      {(key === "date_of_flight" ? formatTableDate(manifestData[key]) : manifestData[key]) ?? (key === "description_goods" ? "Belum tersedia" : "—")}
                    </dd>
                  </div>)}
                </dl>
              </div>
            ))}
          </div>
        ) : <div className="manifest-empty">Record manifest ditemukan, tetapi detailnya belum terisi.</div>)}
      </section>

      {audit.length > 0 && (
        <div className="panel">
          <h3>Riwayat Audit</h3>
          <table>
            <thead><tr><th>Waktu</th><th>Aksi</th><th>Operator</th><th>Alasan</th></tr></thead>
            <tbody>
              {audit.map((a) => (
                <tr key={a.id}>
                  <td className="muted">{a.at}</td>
                  <td>{a.action}</td>
                  <td>{a.operator}</td>
                  <td>{a.reason ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
