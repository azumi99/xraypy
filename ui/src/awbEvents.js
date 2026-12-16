export function shouldRefreshAwbs(event) {
  return typeof event?.type === "string" && (event.type.startsWith("awb.") || event.type === "parcel.saved" || event.type === "parcel.review_resolved");
}

/** Events after which the rescan queue and its notifications may have changed. */
export function isRescanEvent(event) {
  const type = event?.type;
  if (typeof type !== "string" || !type.startsWith("awb.")) return false;
  if (type === "awb.waiting_live") return event.available === true; // reconnected: catch up on missed changes
  return type !== "awb.ceisa_changed";
}
