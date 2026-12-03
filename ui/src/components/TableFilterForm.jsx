import SuggestionFilter from "./SuggestionFilter";
import TableActionButton from "./TableActionButton";

export default function TableFilterForm({
  children, fields, values, suggestions, onChange, onFieldFocus,
  onApply, onReset, applyDisabled = false, applyLabel = "Apply Filters", actions, invalidNativeFields = false,
}) {
  return (
    <form onSubmit={(event) => {
      event.preventDefault();
      onApply();
    }}>
      {fields && <div className="grid grid-cols-1 items-end gap-3 mt-4 sm:grid-cols-2 lg:grid-cols-4 [&_.field]:block [&_.field]:h-9 [&_.field]:min-w-0">
        {fields.map(([key, label, type, options]) => options ? (
          <label key={key} className="block min-w-0 text-xs font-bold">
            {label}
            <select className="field mt-1" value={values[key]} onChange={(event) => onChange(key, event.target.value)}>
              {options.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
            </select>
          </label>
        ) : type ? (
          <label key={key} className="block min-w-0 text-xs font-bold">
            {label}
            <input className="field mt-1" type={type} value={values[key]} aria-invalid={invalidNativeFields || undefined}
              onChange={(event) => onChange(key, event.target.value)} />
          </label>
        ) : (
          <SuggestionFilter key={key} label={label} value={values[key]} options={suggestions[key]}
            onFocus={() => onFieldFocus?.(key)} onChange={(value) => onChange(key, value)} />
        ))}
      </div>}
      {children}
      <div className="mt-4 flex flex-wrap gap-3">
        <TableActionButton type="submit" primary disabled={applyDisabled}>{applyLabel}</TableActionButton>
        {onReset && <TableActionButton onClick={onReset}>Reset</TableActionButton>}
        {actions}
      </div>
    </form>
  );
}
