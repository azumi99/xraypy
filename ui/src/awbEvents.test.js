import { test } from "node:test";
import assert from "node:assert/strict";
import { isRescanEvent, shouldRefreshAwbs } from "./awbEvents.js";

test("refreshes AWBs only for changes affecting the list", () => {
  for (const type of ["awb.inserted", "awb.deleted", "awb.updated", "parcel.saved", "parcel.review_resolved"]) assert.equal(shouldRefreshAwbs({ type }), true);
  for (const type of ["frame", "session.started", "parcel.duplicate"]) assert.equal(shouldRefreshAwbs({ type }), false);
  assert.equal(shouldRefreshAwbs(null), false);
});

test("rescan data refreshes on AWB queue events, not on CEISA results", () => {
  assert.ok(isRescanEvent({ type: "awb.rescan_requested", id: 1 }));
  assert.ok(isRescanEvent({ type: "awb.waiting_changed" }));
  assert.ok(isRescanEvent({ type: "awb.waiting_live", available: true }));
  assert.ok(!isRescanEvent({ type: "awb.waiting_live", available: false }));
  assert.ok(!isRescanEvent({ type: "awb.ceisa_changed" }));
  assert.ok(!isRescanEvent({ type: "parcel.saved" }));
});
