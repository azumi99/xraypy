import assert from "node:assert/strict";
import test from "node:test";
import { capturePhotos, captureTimestamp, isOversized } from "./capturePhotos.js";

const xray = { status: "PAIRED", parcel: { crop_ref: "a/seq_1_top.png", crop_ref_side: "a/seq_1_side.png", created_at: "2026-12-17T03:00:00Z" } };
const oversized = {
  status: "PAIRED",
  parcel: {
    crop_ref: "oversized-x/seq_1_top.png", crop_ref_side: "oversized-x/seq_1_side.png", created_at: "2026-12-17T04:00:00Z",
    oversized_cargo: true, photo_source: "camera", photo_source_side: "gallery", captured_by: "op@example.com",
  },
};

test("x-ray koli keeps its parcel photos and capture time", () => {
  assert.equal(isOversized(xray), false);
  assert.deepEqual(capturePhotos(xray), {
    oversized: false, top: "a/seq_1_top.png", side: "a/seq_1_side.png", at: "2026-12-17T03:00:00Z", sources: ["", ""], capturedBy: null,
  });
  assert.equal(captureTimestamp(xray), Date.parse("2026-12-17T03:00:00Z"));
  assert.ok(Number.isNaN(captureTimestamp({ status: "WAITING", parcel: null })));
});

test("oversized cargo shows its phone photos, their sources and the operator", () => {
  const photos = capturePhotos(oversized);
  assert.equal(isOversized(oversized), true);
  assert.deepEqual([photos.top, photos.side], ["oversized-x/seq_1_top.png", "oversized-x/seq_1_side.png"]);
  assert.deepEqual(photos.sources, ["dari kamera", "dari galeri"]);
  assert.equal(photos.capturedBy, "op@example.com");
  assert.equal(captureTimestamp(oversized), Date.parse("2026-12-17T04:00:00Z"));
  // A REWAITING koli shows no current capture even if its parcel was oversized.
  assert.equal(capturePhotos(oversized, null).oversized, false);
});
