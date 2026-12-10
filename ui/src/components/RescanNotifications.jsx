import { useEffect, useId, useRef, useState } from "react";
import { BellIcon } from "../icons";
import { RESCAN_STATUSES } from "../awbRescans";
import Badge from "./Badge";

export default function RescanNotifications({ items, count, push, onOpenDetail, onOpenList }) {
  const [open, setOpen] = useState(false);
  const root = useRef(null);
  const trigger = useRef(null);
  const panelId = useId();

  useEffect(() => {
    if (!open) return;
    const dismissOutside = (event) => {
      if (!root.current?.contains(event.target)) setOpen(false);
    };
    const dismissWithEscape = (event) => {
      if (event.key !== "Escape") return;
      setOpen(false);
      if (root.current?.contains(document.activeElement)) trigger.current?.focus();
    };
    document.addEventListener("pointerdown", dismissOutside);
    document.addEventListener("keydown", dismissWithEscape);
    return () => {
      document.removeEventListener("pointerdown", dismissOutside);
      document.removeEventListener("keydown", dismissWithEscape);
    };
  }, [open]);

  return <div ref={root} className="relative shrink-0">
    <button ref={trigger} type="button" className="rescan-notification-button"
      aria-label={`Notifikasi, ${count} notifikasi belum dibaca`}
      aria-expanded={open} aria-controls={open ? panelId : undefined}
      onClick={() => setOpen((current) => !current)}>
      <BellIcon />
      {count > 0 && <span className="rescan-tab-count" aria-hidden="true"><Badge tone="warning">{count}</Badge></span>}
    </button>
    {open && <section id={panelId} aria-label="Notifikasi" className="rescan-notifications">
      <h3 className="px-4 py-3 text-sm font-bold">Notifikasi</h3>
      {push?.available && push.permission === "default" && <button type="button"
        className="rescan-notification-footer" onClick={push.requestPermission}>Aktifkan push notification</button>}
      {push?.status === "ready" && <p className="muted px-4 py-2 text-xs">Push browser aktif.</p>}
      {push?.permission === "denied" && <p className="muted px-4 py-2 text-xs">Izin notifikasi browser diblokir.</p>}
      {push?.status === "error" && <p className="muted px-4 py-2 text-xs" role="status">
        Push notification belum tersambung.
      </p>}
      {items.length ? <ul className="rescan-notification-list">
        {items.map((item) => {
          const [label, tone] = RESCAN_STATUSES[item.status];
          return <li key={item.notification_id}>
            <button type="button" className="rescan-notification-row" onClick={() => {
              setOpen(false);
              onOpenDetail(item.id);
            }}>
              <span className="min-w-0">
                <span className="flex items-center gap-2">
                  {!item.read_at && <span className="h-2 w-2 shrink-0 rounded-full bg-orange-500" aria-label="Belum dibaca" role="img" />}
                  <strong className="block break-words text-xs">{item.hawb_number || item.awb_number}</strong>
                </span>
                <span className="muted block break-words text-xs">
                  Koli {item.part ?? "—"} / {item.total ?? "—"}
                  {item.reason && <> · {item.reason}</>}
                </span>
              </span>
              <Badge tone={tone}>{label}</Badge>
            </button>
          </li>;
        })}
      </ul> : <p className="muted px-4 py-3 text-xs">Belum ada pengajuan rescan.</p>}
      <button type="button" className="rescan-notification-footer" onClick={() => {
        setOpen(false);
        onOpenList();
      }}>Lihat semua pengajuan</button>
    </section>}
  </div>;
}
