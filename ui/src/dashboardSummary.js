export const PERIODS = [
  { value: "today", label: "Hari ini", previous: "kemarin" },
  { value: "7d", label: "7 hari", previous: "7 hari sebelumnya" },
  { value: "30d", label: "30 hari", previous: "30 hari sebelumnya" },
];

const number = new Intl.NumberFormat("id-ID");
const time = new Intl.DateTimeFormat("id-ID", { timeZone: "Asia/Jakarta", hour: "2-digit", minute: "2-digit" });
const day = new Intl.DateTimeFormat("id-ID", { timeZone: "Asia/Jakarta", day: "numeric", month: "short" });
const dayKey = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Jakarta" });

export const formatNumber = (value) => value == null ? "—" : number.format(value);

/** "HH:MM" for today in WIB, else "16 Des HH:MM". */
export function formatMoment(iso, now = new Date()) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  const clock = time.format(date).replace(".", ":");
  return dayKey.format(date) === dayKey.format(now) ? clock : `${day.format(date)} ${clock}`;
}

export function formatDay(isoDate) {
  const [year, month, date] = isoDate.split("-").map(Number);
  return day.format(new Date(Date.UTC(year, month - 1, date, 5)));
}

/** "38 menit", "2 jam 5 menit", "3 hari" since iso. */
export function formatAge(iso, now = new Date()) {
  if (!iso) return null;
  const minutes = Math.max(0, Math.floor((now - new Date(iso)) / 60_000));
  if (!Number.isFinite(minutes)) return null;
  if (minutes < 60) return `${minutes} menit`;
  if (minutes < 24 * 60) {
    const rest = minutes % 60;
    return `${Math.floor(minutes / 60)} jam${rest ? ` ${rest} menit` : ""}`;
  }
  return `${Math.floor(minutes / (24 * 60))} hari`;
}

/** Change against the previous period: { text, tone } or null when there is nothing to compare. */
export function compareTo(current, previous, label) {
  if (current == null || previous == null) return null;
  if (previous === 0) return current === 0 ? { text: `sama dengan ${label}`, tone: "muted" } : { text: `baru vs ${label} (0)`, tone: "muted" };
  const change = Math.round(((current - previous) / previous) * 100);
  if (change === 0) return { text: `sama dengan ${label}`, tone: "muted" };
  return { text: `${change > 0 ? "+" : ""}${change}% vs ${label}`, tone: change > 0 ? "up" : "down" };
}

/** Backlog items that need someone, most urgent first; only non-zero entries. */
export function dashboardActions(actions, now = new Date()) {
  if (!actions) return [];
  return [
    actions.ceisa_failed > 0 && {
      key: "ceisa_failed", tone: "danger", target: "ceisa",
      text: `${formatNumber(actions.ceisa_failed)} koli CEISA gagal`,
      detail: actions.ceisa_failed_last_at ? `terakhir ${formatMoment(actions.ceisa_failed_last_at, now)}` : null,
    },
    actions.rescan > 0 && {
      key: "rescan", tone: "warning", target: "rescan", text: `${formatNumber(actions.rescan)} koli menunggu rescan`,
    },
    actions.rewaiting > 0 && {
      key: "rewaiting", tone: "warning", target: "rewaiting", text: `${formatNumber(actions.rewaiting)} koli rewaiting`,
      detail: "sudah masuk antrean X-ray",
    },
    actions.incomplete_mawb > 0 && {
      key: "incomplete", tone: "warning", target: "awb", text: `${formatNumber(actions.incomplete_mawb)} MAWB incomplete`,
      detail: "di periode ini",
    },
  ].filter(Boolean);
}

export function sessionStart(batchId) {
  const match = batchId?.match(/(?:^|\/)(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})-/);
  if (!match) return null;
  const [, year, month, date, hour, minute, second] = match.map(Number);
  return new Date(Date.UTC(year, month - 1, date, hour, minute, second)).toISOString();
}

export function shouldRefreshDashboard(event) {
  const type = event?.type;
  return typeof type === "string" && ["awb.", "parcel.", "session.", "machine."].some((prefix) => type.startsWith(prefix));
}
