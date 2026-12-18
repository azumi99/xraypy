import { useCallback, useEffect, useRef, useState } from "react";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import api from "../api";
import {
  PERIODS, compareTo, dashboardActions, formatAge, formatDay, formatMoment, formatNumber, sessionStart,
  shouldRefreshDashboard,
} from "../dashboardSummary";
import Badge, { StatusBadge } from "./Badge";

const REFRESH_DELAY = 1500;
const FALLBACK_POLL_INTERVAL = 30000;
const CLOCK_TICK = 60000;
const TOOLTIP = { background: "var(--bg)", border: "1px solid var(--border)", borderRadius: 10, color: "var(--text)", fontSize: 12 };
const AXIS = { fill: "var(--text-muted)", fontSize: 11 };

/** Loads the summary on WebSocket events; polls only while the realtime path is down. */
function useDashboardSummary(period, onEvent, realtime) {
  const [state, setState] = useState({ data: null, error: false, loading: true });
  const request = useRef(null);
  const realtimeRef = useRef(realtime);
  realtimeRef.current = realtime;
  const load = useCallback(async () => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setState((current) => ({ ...current, loading: true }));
    try {
      const data = await api(`/dashboard/summary?period=${period}`, { signal: controller.signal, cache: "no-store" });
      if (!controller.signal.aborted) setState({ data, error: false, loading: false });
    } catch {
      if (!controller.signal.aborted) setState((current) => ({ ...current, error: true, loading: false }));
    }
  }, [period]);

  useEffect(() => {
    load();
    let timer;
    const unsubscribe = onEvent((event) => {
      if (!shouldRefreshDashboard(event)) return;
      clearTimeout(timer);
      timer = setTimeout(load, REFRESH_DELAY);
    });
    const poll = setInterval(() => {
      if (!realtimeRef.current && document.visibilityState === "visible") load();
    }, FALLBACK_POLL_INTERVAL);
    return () => {
      request.current?.abort();
      clearTimeout(timer);
      clearInterval(poll);
      unsubscribe();
    };
  }, [load, onEvent]);
  return { ...state, reload: load };
}

function Panel({ eyebrow, title, aside, children, className = "" }) {
  return <section className={`dashboard-panel ${className}`}>
    <div className="dashboard-panel-heading">
      <div>{eyebrow && <span className="awb-eyebrow">{eyebrow}</span>}<h3>{title}</h3></div>
      {aside}
    </div>
    {children}
  </section>;
}

function Kpi({ label, value, hint, trend, children }) {
  return <div className="dashboard-kpi">
    <span className="dashboard-card-label">{label}</span>
    <strong>{value}</strong>
    {children}
    {trend && <span className="dashboard-kpi-hint" data-trend={trend.tone}>{trend.text}</span>}
    {hint && <span className="dashboard-kpi-hint">{hint}</span>}
  </div>;
}

function ActionStrip({ actions, onOpen, now }) {
  const items = dashboardActions(actions, now);
  if (!actions) return null;
  if (!items.length) {
    return <div className="dashboard-actions-clear" role="status">Tidak ada yang perlu ditindaklanjuti saat ini.</div>;
  }
  return <section className="dashboard-actions" aria-label="Perlu tindakan">
    <span className="dashboard-actions-title">Perlu tindakan</span>
    {items.map((item) => {
      const open = onOpen(item.target);
      const content = <>
        <strong>{item.text}</strong>
        {item.detail && <span>{item.detail}</span>}
        {open && <span aria-hidden="true">→</span>}
      </>;
      return open
        ? <button key={item.key} type="button" className="dashboard-action" data-tone={item.tone} onClick={open}>{content}</button>
        : <span key={item.key} className="dashboard-action" data-tone={item.tone}>{content}</span>;
    })}
    {actions.unavailable_mawb > 0 && <span className="dashboard-actions-note">
      {formatNumber(actions.unavailable_mawb)} MAWB belum bisa dicek karena data manifest tidak tersedia.
    </span>}
  </section>;
}

const TREND_SERIES = [
  ["paired", "Complete", "#22a65a", "complete"],
  ["paired_submitted", "Submited", "#b577d1", "ceisa"],
  ["paired_matched", "Matched", "#579be5", "ceisa"],
  ["paired_failed", "Failed", "#e0707a", "ceisa"],
  ["paired_queued", "Belum respons", "#8796a5", "ceisa"],
  ["oversized", "Oversized", "#d99a24", "oversized"],
];

function TrendPanel({ trend }) {
  const rows = trend.map((row) => ({ ...row, label: formatDay(row.date) }));
  return <Panel eyebrow="TREN" title="Koli complete dan oversized per hari"
    aside={<div className="dashboard-chart-legend">
      {TREND_SERIES.map(([key, name, color]) => <span key={key}><i style={{ background: color }} />{name}</span>)}
    </div>}>
    <div className="dashboard-bar-chart" role="img" aria-label="Grafik koli complete, oversized, dan status CEISA per hari">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={rows} margin={{ top: 12, right: 4, left: -24, bottom: 0 }} barGap={3} barCategoryGap="30%">
          <CartesianGrid vertical={false} stroke="var(--border)" strokeDasharray="3 3" />
          <XAxis dataKey="label" tickLine={false} axisLine={false} tick={AXIS} tickMargin={8} minTickGap={8} />
          <YAxis allowDecimals={false} tickLine={false} axisLine={false} tick={AXIS} />
          <Tooltip contentStyle={TOOLTIP} cursor={{ fill: "var(--border)", opacity: 0.4 }} />
          {TREND_SERIES.map(([key, name, color, stack]) =>
            <Bar key={key} dataKey={key} name={name} fill={color} stackId={stack} maxBarSize={18} />)}
        </BarChart>
      </ResponsiveContainer>
    </div>
    <div className="dashboard-xray-trend">
      <div>
        <span className="dashboard-card-label">Foto X-ray per hari</span>
        <strong>{formatNumber(rows.reduce((total, row) => total + row.xray, 0))}</strong>
        <span className="dashboard-kpi-hint">dalam {rows.length} hari</span>
      </div>
      <div className="dashboard-sparkline" role="img" aria-label="Grafik jumlah foto X-ray per hari">
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={rows} margin={{ top: 4, right: 0, left: 0, bottom: 0 }}>
            <Tooltip contentStyle={TOOLTIP} labelFormatter={(_, payload) => payload?.[0]?.payload.label} />
            <Area type="monotone" dataKey="xray" name="Foto X-ray" stroke="#dcaa43" fill="#dcaa43" fillOpacity={0.18} strokeWidth={2} />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </div>
  </Panel>;
}

function FieldPanel({ machines, session, now }) {
  const started = sessionStart(session?.batch_id);
  return <Panel eyebrow="LAPANGAN" title="Mesin X-ray" className="dashboard-field">
    {machines == null
      ? <p className="dashboard-empty">Status mesin hanya tersedia di server monitor.</p>
      : <ul className="dashboard-machines">
        {machines.map((machine) => <li key={machine.machine_id}>
          <div>
            <strong>{machine.name}</strong>
            <span>{machine.waiting ? `${formatNumber(machine.waiting)} koli menunggu` : "Antrean kosong"}</span>
          </div>
          {machine.status === "live"
            ? <Badge tone="success">Live</Badge>
            : <Badge tone="neutral">{machine.last_frame_at ? `Offline · ${formatMoment(machine.last_frame_at, now)}` : "Offline"}</Badge>}
        </li>)}
      </ul>}
    <div className="dashboard-session">
      <span className="dashboard-card-label">Sesi pemindaian</span>
      {session?.running
        ? <>
          <strong>{formatNumber(session.parcel_count)} parcel</strong>
          <span>
            {[session.machine_name, started && `mulai ${formatMoment(started, now)}`, started && formatAge(started, now)]
              .filter(Boolean).join(" · ")}
          </span>
        </>
        : <span>Tidak ada sesi berjalan.</span>}
    </div>
  </Panel>;
}

function FunnelRow({ label, value, total, note, tone, sub = false }) {
  const percent = total ? Math.round((value / total) * 100) : 0;
  return <li className="dashboard-funnel-row" data-tone={tone} data-sub={sub || undefined}>
    <div className="dashboard-funnel-label">
      <span>{label}</span>
      {note && <small>{note}</small>}
    </div>
    <span className="dashboard-funnel-bar" aria-hidden="true"><i style={{ width: `${percent}%` }} /></span>
    <strong>{formatNumber(value)}</strong>
    <span className="dashboard-funnel-percent">{total ? `${percent}%` : "—"}</span>
  </li>;
}

function FunnelStat({ label, value, tone, open }) {
  const body = <><strong>{formatNumber(value)}</strong><span>{label}</span></>;
  const active = value > 0 ? tone : undefined;
  return open && value > 0
    ? <button type="button" className="dashboard-funnel-stat" data-tone={active} onClick={open}>{body}<span aria-hidden="true">→</span></button>
    : <div className="dashboard-funnel-stat" data-tone={active}>{body}</div>;
}

function Funnel({ funnel, onOpen }) {
  const openCeisa = onOpen("ceisa");
  const total = funnel.awb;
  return <Panel eyebrow="ALUR" title="Koli dari antrean sampai CEISA">
    <ol className="dashboard-funnel">
      <FunnelRow label="Koli masuk" value={funnel.awb} total={total} />
      <FunnelRow label="Koli complete" value={funnel.paired} total={total} />
      <FunnelRow label="Oversized" value={funnel.oversized ?? 0} total={total} sub />
      <FunnelRow label="CEISA selesai" value={funnel.ceisa_done} total={total}
        note={`${formatNumber(funnel.ceisa_done_submitted)} submited · ${formatNumber(funnel.ceisa_done_matched)} matched`} />
      <FunnelRow label="Belum submit" value={funnel.ceisa_waiting_submit} total={total} tone="warning" sub
        note="CN1/ON DUTY sudah matched" />
    </ol>
    <div className="dashboard-funnel-stats">
      <FunnelStat label="belum diproses CEISA" value={funnel.ceisa_queued} tone="warning"
        open={openCeisa && (() => openCeisa("QUEUED"))} />
      <FunnelStat label="CEISA gagal" value={funnel.ceisa_failed} tone="danger"
        open={openCeisa && (() => openCeisa("FAILED"))} />
    </div>
    <p className="dashboard-funnel-rule">CN1 dan ON DUTY selesai saat SUBMITED; tipe lain saat MATCHED.</p>
  </Panel>;
}

function Activity({ items, now }) {
  return <Panel eyebrow="AKTIVITAS" title="Terbaru">
    {items.length === 0
      ? <p className="dashboard-empty">Belum ada aktivitas.</p>
      : <ul className="dashboard-activity">
        {items.map((item, index) => <li key={`${item.kind}-${item.at}-${index}`}>
          <time dateTime={item.at}>{formatMoment(item.at, now)}</time>
          <div>
            <strong>{item.title}</strong>
            {item.detail && <span>{item.detail}</span>}
          </div>
          {item.status && <StatusBadge status={item.status}>{item.status === "PAIRED" ? "COMPLETE" : item.status}</StatusBadge>}
        </li>)}
      </ul>}
  </Panel>;
}

function useClock(interval) {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), interval);
    return () => clearInterval(timer);
  }, [interval]);
  return now;
}

export default function Dashboard({ session, onEvent, realtime = false, onOpenQueue }) {
  const [period, setPeriod] = useState("today");
  const { data, error, loading, reload } = useDashboardSummary(period, onEvent, realtime);
  const periodInfo = PERIODS.find((item) => item.value === period);
  const now = useClock(CLOCK_TICK); // keeps "tertua 38 menit" and similar ages current without a request

  const opener = (target) => {
    if (target === "ceisa") return onOpenQueue && ((status = "FAILED") => onOpenQueue("/awb", status));
    if (target === "rescan" || target === "rewaiting") return onOpenQueue && (() => onOpenQueue("/awb/rescan", target));
    if (target === "awb") return onOpenQueue && (() => onOpenQueue("/awb"));
    return null;
  };
  const actionOpener = (target) => {
    const open = opener(target);
    return open && (() => open());
  };

  const kpi = data?.kpi;
  return <div className="dashboard">
    <header className="dashboard-header">
      <div>
        <span className="awb-eyebrow">{data?.warehouse ? `GUDANG ${data.warehouse.toUpperCase()}` : "RINGKASAN"}</span>
        <p className="muted text-xs">
          {data ? `Diperbarui ${formatMoment(data.generated_at, now)} WIB · ${realtime ? "realtime" : "cek berkala tiap 30 detik"}` : "Memuat ringkasan…"}
          {loading && data && " · memperbarui…"}
        </p>
      </div>
      <div className="dashboard-periods" role="group" aria-label="Periode">
        {PERIODS.map((item) => <button key={item.value} type="button" aria-pressed={period === item.value}
          onClick={() => setPeriod(item.value)}>{item.label}</button>)}
      </div>
    </header>

    {error && <div role="alert" className="dashboard-error">
      {data ? "Ringkasan terbaru gagal dimuat; angka di bawah mungkin sudah lama." : "Ringkasan dashboard tidak dapat dimuat."}{" "}
      <button type="button" onClick={reload}>Coba lagi</button>
    </div>}

    {data && <>
      <ActionStrip actions={data.actions} onOpen={actionOpener} now={now} />

      <section className="dashboard-kpis" aria-label={`Ringkasan ${periodInfo.label.toLowerCase()}`}>
        <Kpi label="Koli masuk" value={formatNumber(kpi.awb)} trend={compareTo(kpi.awb, kpi.awb_previous, periodInfo.previous)}
          hint={`dari ${formatNumber(kpi.hawb)} HAWB · ${formatNumber(kpi.mawb)} MAWB`} />
        <Kpi label="Complete" value={kpi.complete_percent == null ? "—" : `${kpi.complete_percent}%`}
          hint={`${formatNumber(kpi.paired)} dari ${formatNumber(kpi.awb)} koli`}>
          <span className="dashboard-progress" aria-hidden="true"><i style={{ width: `${kpi.complete_percent ?? 0}%` }} /></span>
        </Kpi>
        <Kpi label="Koli waiting saat ini" value={formatNumber(kpi.waiting)}
          hint={kpi.oldest_waiting_at ? `tertua ${formatAge(kpi.oldest_waiting_at, now)}` : "antrean kosong"} />
        <Kpi label="Foto X-ray" value={formatNumber(kpi.xray)} trend={compareTo(kpi.xray, kpi.xray_previous, periodInfo.previous)}
          hint={`${formatNumber(kpi.batches)} batch`} />
      </section>

      <div className="dashboard-content">
        <TrendPanel trend={data.trend} />
        <FieldPanel machines={data.machines} session={session} now={now} />
      </div>
      <div className="dashboard-content dashboard-content-even">
        <Funnel funnel={data.funnel} onOpen={opener} />
        <Activity items={data.activity} now={now} />
      </div>
    </>}
  </div>;
}
