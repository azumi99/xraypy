import assert from "node:assert/strict";
import test from "node:test";
import { formatTableDate, formatWibTimestamp } from "./tableDates.js";

test("formats API timestamps in WIB", () => {
  assert.equal(formatWibTimestamp("2026-12-21T08:36:25.028817+00:00"), "21-12-2026 15:36 WIB");
  assert.equal(formatWibTimestamp("2026-12-21T20:05:00Z"), "22-12-2026 03:05 WIB");
  assert.equal(formatWibTimestamp("2026-12-21 15:36:00"), "21-12-2026 15:36 WIB");
});

test("leaves missing timestamps empty", () => {
  for (const value of [null, undefined, "", "bukan tanggal"]) assert.equal(formatWibTimestamp(value), null);
});

test("formats plain and compact manifest dates", () => {
  assert.equal(formatTableDate("2026-12-27"), "27-12-2026");
  assert.equal(formatTableDate("20261227"), "27-12-2026");
  for (const value of ["2026-1227", "TBA", "", null, undefined]) assert.equal(formatTableDate(value), value);
});
