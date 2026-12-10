function parseCeisaResponse(response) {
  if (response && typeof response === "object") return response;
  try {
    return JSON.parse(response);
  } catch {
    return null;
  }
}

export function formatCeisaResponse({ ceisa_response: response, clearance_types: types }) {
  const payload = parseCeisaResponse(response);
  const nomorAju = payload?.data?.nomorAju;
  const showMessage = types?.some((type) => /^(CN1|CNDUTTY|CNDUTY)$/.test(type.replace(/[\s_-]+/g, "").toUpperCase()))
    || (typeof nomorAju === "string" && nomorAju.trim().toUpperCase().endsWith("CN1"));
  const message = showMessage ? payload?.message : null;
  if (typeof message === "string" && message.trim()) return message.trim();
  return typeof response === "object" && response !== null ? JSON.stringify(response) : response;
}

export function ceisaResponseTimestamp({ ceisa_response: response }) {
  const timestamp = parseCeisaResponse(response)?.timestamp;
  return typeof timestamp === "string" ? timestamp.trim() : "";
}
