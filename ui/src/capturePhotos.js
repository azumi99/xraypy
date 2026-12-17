// Oversized cargo cannot pass through the X-ray machine; two phone photos of the
// physical goods are stored as its capture (top/side) on a parcel flagged oversized_cargo.
export const OVERSIZED_LABEL = "OVERSIZED CARGO";

const SOURCE_LABELS = { camera: "dari kamera", gallery: "dari galeri" };

export function isOversized(item) {
  return Boolean(item?.parcel?.oversized_cargo);
}

export function capturePhotos(item, parcel = item?.parcel) {
  const oversized = Boolean(parcel?.oversized_cargo);
  return {
    oversized,
    top: parcel?.crop_ref,
    side: parcel?.crop_ref_side,
    at: parcel?.created_at,
    sources: oversized ? [SOURCE_LABELS[parcel.photo_source] ?? "", SOURCE_LABELS[parcel.photo_source_side] ?? ""] : ["", ""],
    capturedBy: oversized ? parcel.captured_by : null,
  };
}

export function captureTimestamp(item) {
  const photos = capturePhotos(item);
  return photos.top || photos.side ? Date.parse(photos.at) : NaN;
}
