export const RESCAN_REASONS = ["Objek tertutup", "Citra kabur", "Anomali lainnya", "Tertukar"];
export const RESCAN_PRIORITIES = ["Normal", "Tinggi", "Mendesak"];
export const RESCAN_STATUSES = {
  rescan: ["Rescan", "warning"],
  rewaiting: ["Rewaiting", "pending"],
};
export const RESCAN_REQUESTS_CHANGED = "awb-rescan:changed";

export function rescanFromAwb(item) {
  const status = item?.status?.toLowerCase();
  return Object.hasOwn(RESCAN_STATUSES, status) && item.rescan
    ? { ...item, ...item.rescan, status }
    : null;
}
