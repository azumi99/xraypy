import TablePagination from "./TablePagination";

export default function PaginatedTable({ label, children, page, totalPages, onPageChange, recordCount, groupCount, recordLabel, compact = false }) {
  const mode = groupCount == null ? "Non-Grouping" : `${groupCount} grup`;
  return (
    <div className="label-workspace min-w-0">
      <div className="awb-table-scroll" tabIndex={0} role="region" aria-label={label}>
        <table className={`awb-data-table w-full${compact ? " data-table-compact" : ""}`}>{children}</table>
      </div>
      <TablePagination page={page} totalPages={totalPages} onPageChange={onPageChange}
        summary={`${recordCount} ${recordLabel} · ${mode}`} />
    </div>
  );
}
