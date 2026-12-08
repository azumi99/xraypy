function parseCeisaResponse(response) {
  try {
    return JSON.parse(response);
  } catch {
    return null;
  }
}

export function formatCeisaResponse({ ceisa_response: response, clearance_types: types }) {
  if (!response || !types?.some((type) => type.trim().toUpperCase() === "CN1")) return response;

  const message = parseCeisaResponse(response)?.message;
  return typeof message === "string" && message.trim() ? message.trim() : response;
}

export function ceisaResponseTimestamp({ ceisa_response: response }) {
  const timestamp = parseCeisaResponse(response)?.timestamp;
  return typeof timestamp === "string" ? timestamp.trim() : "";
}
