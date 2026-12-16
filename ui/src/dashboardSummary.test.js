import assert from "node:assert/strict";
import { test } from "node:test";
import {
  compareTo, dashboardActions, formatAge, formatDay, formatMoment, sessionStart, shouldRefreshDashboard,
} from "./dashboardSummary.js";

const NOW = new Date("2026-12-16T05:00:00Z"); // 12:00 WIB

test("moments show only the clock for today in WIB", () => {
  assert.equal(formatMoment("2026-12-16T03:12:00Z", NOW), "10:12");
  assert.match(formatMoment("2026-12-15T03:12:00Z", NOW), /^15 Des 10:12$/);
  assert.equal(formatMoment(null, NOW), "—");
  assert.match(formatDay("2026-12-16"), /^16 Des$/);
});

test("ages read as minutes, hours, or days", () => {
  assert.equal(formatAge("2026-12-16T04:22:00Z", NOW), "38 menit");
  assert.equal(formatAge("2026-12-16T02:55:00Z", NOW), "2 jam 5 menit");
  assert.equal(formatAge("2026-12-16T03:00:00Z", NOW), "2 jam");
  assert.equal(formatAge("2026-12-13T05:00:00Z", NOW), "3 hari");
  assert.equal(formatAge(null, NOW), null);
});

test("comparisons against the previous period", () => {
  assert.deepEqual(compareTo(110, 100, "kemarin"), { text: "+10% vs kemarin", tone: "up" });
  assert.deepEqual(compareTo(50, 100, "kemarin"), { text: "-50% vs kemarin", tone: "down" });
  assert.equal(compareTo(5, 5, "kemarin").tone, "muted");
  assert.equal(compareTo(3, 0, "kemarin").text, "baru vs kemarin (0)");
  assert.equal(compareTo(null, 3, "kemarin"), null);
});

test("actions list only non-zero backlog, most urgent first", () => {
  const actions = dashboardActions({
    ceisa_failed: 3, ceisa_failed_last_at: "2026-12-16T03:12:00Z", rescan: 0, rewaiting: 2, incomplete_mawb: 1,
  }, NOW);
  assert.deepEqual(actions.map((action) => action.key), ["ceisa_failed", "rewaiting", "incomplete"]);
  assert.equal(actions[0].detail, "terakhir 10:12");
  assert.deepEqual(dashboardActions({ ceisa_failed: 0, rescan: 0, rewaiting: 0, incomplete_mawb: 0 }), []);
  assert.deepEqual(dashboardActions(null), []);
});

test("session start comes from the batch id", () => {
  assert.equal(sessionStart("cas/20261216-013000-ab"), "2026-12-16T01:30:00.000Z");
  assert.equal(sessionStart(null), null);
});

test("refresh on AWB, parcel, and session events", () => {
  assert.ok(shouldRefreshDashboard({ type: "awb.updated" }));
  assert.ok(shouldRefreshDashboard({ type: "session.stopped" }));
  assert.ok(shouldRefreshDashboard({ type: "machine.status", machine_id: "M2", status: "live" }));
  assert.ok(shouldRefreshDashboard({ type: "awb.ceisa_changed" }));
  assert.ok(!shouldRefreshDashboard({ type: "notification.created" }));
});
