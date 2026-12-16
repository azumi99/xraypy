import assert from "node:assert/strict";
import { test } from "node:test";
import { filterRecipients, recipientError, scopeLabels } from "./whatsappRecipients.js";

const recipients = [
  { name: "Supervisor CAS", phone: "6281111111111", all_warehouses: false, warehouses: ["cas"], active: true },
  { name: "IT", phone: "6282222222222", all_warehouses: true, warehouses: [], active: true },
  { name: "Gudang BGD", phone: "6283333333333", all_warehouses: false, warehouses: ["bgd"], active: false },
];
const names = (filters) => filterRecipients(recipients, filters).map((recipient) => recipient.name);

test("filters recipients by name or number, followed warehouse and status", () => {
  assert.deepEqual(names({}), ["Supervisor CAS", "IT", "Gudang BGD"]);
  assert.deepEqual(names({ query: "supervisor" }), ["Supervisor CAS"]);
  assert.deepEqual(names({ query: "0822-2222" }), ["IT"]);
  assert.deepEqual(names({ warehouse: "bgd" }), ["IT", "Gudang BGD"]);
  assert.deepEqual(names({ warehouse: "cas", status: "active" }), ["Supervisor CAS", "IT"]);
  assert.deepEqual(names({ status: "inactive" }), ["Gudang BGD"]);
});

test("labels the warehouse scope and validates the draft", () => {
  assert.deepEqual(scopeLabels(recipients[1]), ["Semua warehouse"]);
  assert.deepEqual(scopeLabels({ all_warehouses: false, warehouses: ["bgd", "cas"] }), ["BGD", "CAS"]);
  assert.equal(recipientError({ phone: "", all_warehouses: true, warehouses: [] }), "Isi nomor WhatsApp.");
  assert.match(recipientError({ phone: "0812", all_warehouses: false, warehouses: [] }), /minimal satu warehouse/);
  assert.equal(recipientError({ phone: "0812", all_warehouses: false, warehouses: ["cas"] }), "");
});
