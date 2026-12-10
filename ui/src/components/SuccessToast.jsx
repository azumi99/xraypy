import { useEffect } from "react";
import { createPortal } from "react-dom";

export default function SuccessToast({ title, children, onClose, error = false, action, durationMs = 60_000 }) {
  useEffect(() => {
    if (durationMs == null) return;
    const timeout = setTimeout(onClose, durationMs);
    return () => clearTimeout(timeout);
  }, [onClose, durationMs]);

  return createPortal(
    <div className={error ? "success-toast toast-error" : "success-toast"}>
      <div role={error ? "alert" : "status"}>
        <strong>{title}</strong>
        <p>{children}</p>
        {action}
      </div>
      <button type="button" className="success-toast-close" aria-label="Tutup notifikasi" onClick={onClose}>×</button>
    </div>,
    document.body,
  );
}
