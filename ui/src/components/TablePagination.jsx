export default function TablePagination({ page, totalPages, onPageChange, summary }) {
  const start = Math.max(1, Math.min(page, totalPages - 1));
  const end = Math.min(totalPages, start + 1);

  function control(label, target, disabled, content = label) {
    return <button type="button" className="btn-ghost !py-1 !px-3" disabled={disabled}
      aria-label={label} title={label} onClick={() => onPageChange(target)}>{content}</button>;
  }

  return (
    <div className="mt-4 flex flex-wrap items-center gap-3 text-xs">
      {summary && <span className="muted">{summary}</span>}
      <nav aria-label="Pagination tabel" className="ml-auto flex flex-wrap items-center gap-1">
        {control("Awal", 1, page <= 1)}
        {control("Sebelumnya", page - 1, page <= 1, "<")}
        {Array.from({ length: end - start + 1 }, (_, index) => start + index).map((number) => (
          <button type="button" key={number}
            className={`${number === page ? "btn-clay" : "btn-ghost"} !py-1 !px-3`}
            aria-label={`Halaman ${number}`} aria-current={number === page ? "page" : undefined}
            onClick={() => onPageChange(number)}>
            {number}
          </button>
        ))}
        {control("Berikutnya", page + 1, page >= totalPages, ">")}
        {control("Akhir", totalPages, page >= totalPages)}
        <span className="muted ml-2" aria-live="polite">Halaman {page} dari {totalPages}</span>
      </nav>
    </div>
  );
}
