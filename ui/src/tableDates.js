const wibDateTime = new Intl.DateTimeFormat("id-ID", {
  day: "2-digit", month: "2-digit", year: "numeric",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "Asia/Jakarta",
});

export function formatTableDateTime(timestamp) {
  const parts = Object.fromEntries(wibDateTime.formatToParts(timestamp).map(({ type, value }) => [type, value]));
  return `${parts.day}-${parts.month}-${parts.year} ${parts.hour}:${parts.minute}`;
}

export function formatTableDate(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value ?? "");
  return match ? `${match[3]}-${match[2]}-${match[1]}` : value;
}

export function parseWibDateTime(value) {
  const time = typeof value === "string" ? value.trim().replace(" ", "T") : "";
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(time)) return null;
  const timestamp = Date.parse(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(time) ? time : `${time}+07:00`);
  return Number.isFinite(timestamp) ? timestamp : null;
}
