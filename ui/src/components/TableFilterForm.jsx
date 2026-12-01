import SuggestionFilter from "./SuggestionFilter";

export default function TableFilterForm({
  children, fields, values, suggestions, onChange, onFieldFocus,
  onApply, onReset, applyDisabled = false, applyLabel = "Apply Filters",
}) {
  return (
    <form onSubmit={(event) => {
      event.preventDefault();
      onApply();
    }}>
      {fields && <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 mt-4">
        {fields.map(([key, label]) => <SuggestionFilter key={key} label={label}
          value={values[key]} options={suggestions[key]}
          onFocus={() => onFieldFocus?.(key)} onChange={(value) => onChange(key, value)} />)}
      </div>}
      {children}
      <div className="mt-4 flex flex-wrap gap-3">
        <button type="submit" className="btn-clay" disabled={applyDisabled}>{applyLabel}</button>
        <button type="button" className="btn-ghost" onClick={onReset}>Reset</button>
      </div>
    </form>
  );
}
