import { parseWibDateTime } from "./tableDates.js";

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

// Any clearance type containing "CN" (CN1, CN5, CN DUTY, …) or ON DUTY; same rule as app/dashboard.py.
function isCnClearanceType(type) {
  return typeof type === "string" && /CN|ONDUTT?Y/.test(type.replace(/[\s_-]+/g, "").toUpperCase());
}

function usesCeisaMessage(types, payload) {
  const nomorAju = payload?.data?.nomorAju;
  return types?.some(isCnClearanceType)
    || (typeof nomorAju === "string" && nomorAju.toUpperCase().includes("CN"));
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
  const message = usesCeisaMessage(types, payload) ? ceisaResponseMessage(item) : ceisaFailureMessage(payload);
  if (message) return message;
  return typeof response === "object" && response !== null ? JSON.stringify(response) : response;
}

function text(value) {
  return typeof value === "string" ? value.trim() : "";
}

// Rejections such as {"status":false,"message":"..."} or a history entry without kode that carries a message.
function ceisaFailureMessage(payload) {
  if (!payload || typeof payload !== "object") return "";
  if (!Array.isArray(payload) && payload.status === false && text(payload.message)) return text(payload.message);
  const entries = Array.isArray(payload) ? payload : Array.isArray(payload.data) ? payload.data : [];
  const failures = entries.filter((entry) => entry && typeof entry === "object" && entry.kode == null
    && text(entry.message ?? entry.response?.message));
  const last = failures.at(-1);
  return last ? text(last.message ?? last.response?.message) : "";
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

export function ceisaTiming(item) {
  const payload = parseCeisaResponse(item.ceisa_response);
  const entries = Array.isArray(payload) ? payload : Array.isArray(payload?.data) ? payload.data : [payload];
  const history = entries.map((entry) => parseWibDateTime(entry?.waktu)).filter((time) => time !== null);
  const timestamp = parseWibDateTime(payload?.timestamp);
  return {
    sent: history.length ? Math.min(...history) : timestamp,
    latest: history.length ? Math.max(...history, timestamp ?? -Infinity) : timestamp,
  };
}
