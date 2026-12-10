import assert from "node:assert/strict";
import { test } from "node:test";
import { ceisaResponseTimestamp, formatCeisaResponse } from "./ceisaResponse.js";

test("extracts the CEISA message for CN1 and CN Duty and preserves other response formats", () => {
  const json = '{"message":"Sukses Kirim Foto Xray","code":"200"}';
  const format = (types, response = json) => formatCeisaResponse({
    clearance_types: types, ceisa_response: response,
  });

  assert.equal(format([" cn1 "]), "Sukses Kirim Foto Xray");
  assert.equal(format(["CN DUTTY"]), "Sukses Kirim Foto Xray");
  assert.equal(format(["CN Duty"]), "Sukses Kirim Foto Xray");
  assert.equal(format(["BC23"]), json);
  assert.equal(format(["CN10"]), json);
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

test("recognizes CN1 from nomorAju when the row has no clearance type", () => {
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
});
