import { useId } from "react";

export default function SettingsSection({ title, description, status, children }) {
  const titleId = useId();

  return (
    <section className="dashboard-panel settings-panel" aria-labelledby={titleId}>
      <header className="settings-panel-heading">
        <div>
          <h3 id={titleId}>{title}</h3>
          {description && <p>{description}</p>}
        </div>
        {status}
      </header>
      {children}
    </section>
  );
}
