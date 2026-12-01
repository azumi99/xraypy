export default function TableFilterSection({ label, title, children }) {
  return (
    <section className="panel" aria-label={label ?? title}>
      {title && <h3 className="mb-4">{title}</h3>}
      {children}
    </section>
  );
}
