import assert from "node:assert/strict";
import { test } from "node:test";
import { filterUsers } from "./userFilters.js";

const users = [
  { email: "admin@x.id", role: "admin", access: "cas", active: true },
  { email: "ops@x.id", role: "operator", access: "bgd", active: true, pjt_code: "DHL" },
  { email: "bc@x.id", role: "bc", access: "cas", active: false },
  { email: "multi@x.id", role: "multiple_warehouse", access: "all", warehouses: ["cas", "bgd"], active: true },
];
const emails = (filters) => filterUsers(users, filters).map((user) => user.email);

test("filters users by email or PJT, role, warehouse and status", () => {
  assert.deepEqual(emails({}), users.map((user) => user.email));
  assert.deepEqual(emails({ email: " OPS " }), ["ops@x.id"]);
  assert.deepEqual(emails({ email: "dhl" }), ["ops@x.id"]);
  assert.deepEqual(emails({ role: "bc" }), ["bc@x.id"]);
  assert.deepEqual(emails({ warehouse: "bgd" }), ["admin@x.id", "ops@x.id", "multi@x.id"]);
  assert.deepEqual(emails({ status: "inactive" }), ["bc@x.id"]);
  assert.deepEqual(emails({ status: "active", warehouse: "cas" }), ["admin@x.id", "multi@x.id"]);
});
