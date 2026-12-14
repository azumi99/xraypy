const statusTones = new Map([
  ["COMPLETE", "success"],
  ["SUBMITED", "success"],
  ["SUBMITTED", "success"],
  ["FAILED", "danger"],
  ["PENDING", "pending"],
  ["WAITING_UPLOAD", "warning"],
  ["WAITING_MATCHING", "info"],
  ["MATCHED", "success"],
  ["PAIRED", "success"],
  ["TERSIMPAN", "success"],
  ["INCOMPLETE", "warning"],
  ["QUEUED", "warning"],
  ["REVIEW", "warning"],
  ["WAITING", "pending"],
  ["RESCAN", "warning"],
  ["REWAITING", "pending"],
  ["LOADING", "pending"],
  ["OVER EXPECTED", "danger"],
]);

export default function Badge({ tone = "neutral", children, ...props }) {
  return <span {...props} className="badge" data-tone={tone}>{children}</span>;
}

export function StatusBadge({ status, children = status }) {
  return <Badge tone={statusTones.get(status?.trim().toUpperCase())}>{children}</Badge>;
}
