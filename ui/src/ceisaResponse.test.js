import assert from "node:assert/strict";
import { test } from "node:test";
import { ceisaResponseSteps, ceisaResponseTimestamp, formatCeisaResponse } from "./ceisaResponse.js";

test("extracts the CEISA message for CN1 and CN Duty and preserves other response formats", () => {
  const json = '{"message":"Sukses Kirim Foto Xray","code":"200"}';
  const format = (types, response = json) => formatCeisaResponse({
    clearance_types: types, ceisa_response: response,
  });

  assert.equal(format([" cn1 "]), "Sukses Kirim Foto Xray");
  assert.equal(format(["CN DUTTY"]), "Sukses Kirim Foto Xray");
  assert.equal(format(["CN Duty"]), "Sukses Kirim Foto Xray");
  assert.equal(format(["BC23"]), json);
  assert.equal(format(["CN5"]), "Sukses Kirim Foto Xray");
  assert.equal(format(["cn 10"]), "Sukses Kirim Foto Xray");
  assert.equal(format(["ON DUTY"]), "Sukses Kirim Foto Xray");
  assert.equal(format(["UN DUTY"]), json);
  assert.equal(format(undefined), json);
  assert.equal(format(["CN1"], "QUEUED"), "QUEUED");
  assert.equal(format(["CN1"], '{"code":"200"}'), '{"code":"200"}');
  assert.equal(format(["CN1"], null), null);
});

test("reads the CEISA timestamp without shifting the time", () => {
  const timestamp = (ceisa_response) => ceisaResponseTimestamp({ ceisa_response });
  assert.equal(timestamp('{"timestamp":"2026-12-08 17:40:24"}'), "2026-12-08 17:40:24");
  assert.equal(timestamp('{"message":"Sukses Kirim Foto Xray"}'), "");
  assert.equal(timestamp("QUEUED"), "");
  assert.equal(timestamp(null), "");
});

test("recognizes a CN type from nomorAju when the row has no clearance type", () => {
  const payload = {
    status: true,
    data: { nomorAju: "092901630103400000000020261207010680650820CN1" },
    timestamp: "2026-12-09 20:40:44",
    code: 200,
    message: "Sukses Kirim Foto Xray",
  };
  for (const ceisa_response of [payload, JSON.stringify(payload)]) {
    assert.equal(formatCeisaResponse({ ceisa_response }), payload.message);
    assert.equal(ceisaResponseTimestamp({ ceisa_response }), payload.timestamp);
  }
  const cn5 = { ...payload, data: { nomorAju: "092901630103400000000020261222010680650820CN5" } };
  assert.equal(formatCeisaResponse({ ceisa_response: cn5 }), payload.message);
});

test("shows the highest CEISA step in the list and sorts piece history by code", () => {
  const history = [
    { kode: 3, nama: "Menunggu Pencocokan", label: "WAITING_MATCHING", waktu: "2026-12-14 16:57:54" },
    { kode: "1", nama: "Tertunda", label: "PENDING", waktu: "2026-12-14 16:57:53" },
    { kode: 2, nama: "Menunggu Upload", label: "WAITING_UPLOAD", waktu: "2026-12-14 16:57:53" },
  ];
  for (const response of [history, JSON.stringify(history), { data: history }, history.map((step) => JSON.stringify(step)).join(",")]) {
    const item = { clearance_types: ["BC23"], ceisa_response: response };
    assert.deepEqual(ceisaResponseSteps(item).map((step) => step.code), [1, 2, 3]);
    assert.equal(formatCeisaResponse(item), "3 · Menunggu Pencocokan");
    assert.equal(ceisaResponseTimestamp(item), "2026-12-14 16:57:54");
  }
  for (const type of ["CN1", "ON DUTTY"]) {
    const item = { clearance_types: [type], ceisa_response: { message: "Berhasil", data: history } };
    assert.deepEqual(ceisaResponseSteps(item).map((step) => step.code), [1, 2, 3]);
    assert.equal(formatCeisaResponse(item), "3 · Menunggu Pencocokan");
    assert.equal(formatCeisaResponse({ ...item, ceisa_response: { message: "Berhasil" } }), "Berhasil");
  }
});

test("shows the CEISA rejection message instead of raw JSON for other clearance types", () => {
  const rejected = '{"status":false,"message":"Clearance type not found."}';
  assert.equal(formatCeisaResponse({ clearance_types: ["BC23"], ceisa_response: rejected }), "Clearance type not found.");
  assert.equal(formatCeisaResponse({ clearance_types: [], ceisa_response: JSON.parse(rejected) }), "Clearance type not found.");
  const failedHistory = [{ label: "FAILED", waktu: "2026-12-14 16:50:00", message: "Data tidak valid" }];
  assert.equal(formatCeisaResponse({ clearance_types: ["BC23"], ceisa_response: failedHistory }), "Data tidak valid");
  const ok = '{"status":true,"message":"OK"}';
  assert.equal(formatCeisaResponse({ clearance_types: ["BC23"], ceisa_response: ok }), ok);
});
