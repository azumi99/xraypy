export const WAREHOUSE_OPTIONS = [["cas", "CAS"], ["bgd", "BGD"]];
export const EMPTY_RECIPIENT = { name: "", phone: "", all_warehouses: false, warehouses: [], notify_stop: false, active: true };
export const EMPTY_RECIPIENT_FILTERS = { query: "", warehouse: "", status: "" };
export const MESSAGE_KINDS = { live_started: ["Live aktif", "success"], live_stopped: ["Live berhenti", "danger"], test: ["Tes", "info"] };
export const MESSAGE_STATUSES = { pending: ["Menunggu", "pending"], sent: ["Terkirim", "success"], failed: ["Gagal", "danger"] };

export function formatPhone(phone) {
  return phone ? `+${phone}` : "—";
}

export function scopeLabels(recipient) {
  return recipient.all_warehouses ? ["Semua warehouse"] : recipient.warehouses.map((warehouse) => warehouse.toUpperCase());
}

export function followsWarehouse(recipient, warehouse) {
  return recipient.all_warehouses || recipient.warehouses.includes(warehouse);
}

export function filterRecipients(recipients, { query = "", warehouse = "", status = "" }) {
  const text = query.trim().toLowerCase();
  const digits = text.replace(/\D/g, "").replace(/^0/, "62");
  return recipients.filter((recipient) => (!text || recipient.name.toLowerCase().includes(text) || (digits && recipient.phone.includes(digits)))
    && (!warehouse || followsWarehouse(recipient, warehouse))
    && (!status || (status === "active") === recipient.active));
}

export function recipientError(draft) {
  if (!draft.phone.trim()) return "Isi nomor WhatsApp.";
  if (!draft.all_warehouses && !draft.warehouses.length) return "Pilih minimal satu warehouse atau Semua warehouse.";
  return "";
}
