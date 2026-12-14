function parseCeisaResponse(response) {
  if (response && typeof response === "object") return response;
  try {
    return JSON.parse(response);
  } catch {
    if (typeof response === "string" && response.trim().startsWith("{")) {
      try {
        return JSON.parse(`[${response}]`);
      } catch {
        return null;
      }
    }
    return null;
  }
}

function usesCeisaMessage(types, payload) {
  const nomorAju = payload?.data?.nomorAju;
  return types?.some((type) => /^(CN1|CNDUTTY|CNDUTY|ONDUTTY|ONDUTY)$/.test(type.replace(/[\s_-]+/g, "").toUpperCase()))
    || (typeof nomorAju === "string" && nomorAju.trim().toUpperCase().endsWith("CN1"));
}

export function ceisaResponseSteps({ ceisa_response: response }) {
  const payload = parseCeisaResponse(response);
  if (!payload) return [];
  const entries = Array.isArray(payload) ? payload : Array.isArray(payload.data) ? payload.data : [payload];
  return entries.flatMap((entry) => {
    const rawCode = entry?.kode;
    const code = typeof rawCode === "number" || (typeof rawCode === "string" && /^\d+$/.test(rawCode.trim()))
      ? Number(rawCode) : NaN;
    const label = typeof entry?.label === "string" ? entry.label.trim() : "";
    const name = typeof entry?.nama === "string" ? entry.nama.trim() : "";
    const time = typeof entry?.waktu === "string" ? entry.waktu.trim() : "";
    return Number.isSafeInteger(code) && code >= 0 && (label || name) ? [{ code, label, name, time }] : [];
  }).sort((a, b) => a.code - b.code || a.time.localeCompare(b.time));
}

export function formatCeisaStep(step) {
  return `${step.code} · ${step.name || step.label}`;
}

export function formatCeisaResponse(item) {
  const { ceisa_response: response, clearance_types: types } = item;
  const payload = parseCeisaResponse(response);
  const step = ceisaResponseSteps(item).at(-1);
  if (step) return formatCeisaStep(step);
  const message = usesCeisaMessage(types, payload) ? ceisaResponseMessage(item) : "";
  if (message) return message;
  return typeof response === "object" && response !== null ? JSON.stringify(response) : response;
}

export function ceisaResponseMessage(item) {
  const message = parseCeisaResponse(item.ceisa_response)?.message;
  return typeof message === "string" ? message.trim() : "";
}

export function ceisaResponseTimestamp(item) {
  const step = ceisaResponseSteps(item).at(-1);
  if (step) return step.time;
  const timestamp = parseCeisaResponse(item.ceisa_response)?.timestamp;
  return typeof timestamp === "string" ? timestamp.trim() : "";
}
