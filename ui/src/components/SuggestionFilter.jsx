import { useEffect, useId, useRef, useState } from "react";

const suggestionLimit = 10;
const noOptions = [];

export default function SuggestionFilter({ label, value, options, onChange, onFocus }) {
  const hasSuggestions = options != null;
  const availableOptions = options ?? noOptions;
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const list = useRef(null);
  const listId = useId();
  const query = value.trim().toLowerCase();
  const matches = [];
  if (open) {
    for (const option of availableOptions) {
      if (String(option).toLowerCase().includes(query)) matches.push(option);
      if (matches.length === suggestionLimit) break;
    }
  }
  const expanded = open && matches.length > 0;

  function close() {
    setOpen(false);
    setActive(-1);
  }

  function choose(option) {
    onChange(option);
    close();
  }

  function onKeyDown(event) {
    if (event.key === "Escape" && open) {
      event.preventDefault();
      close();
    } else if (event.key === "Enter" && expanded && matches[active] !== undefined) {
      event.preventDefault();
      choose(matches[active]);
    } else if (["ArrowDown", "ArrowUp"].includes(event.key)) {
      if (!open) {
        if (availableOptions.some((option) => String(option).toLowerCase().includes(query))) {
          event.preventDefault();
          setOpen(true);
          setActive(0);
        }
        return;
      }
      if (!matches.length) return;
      event.preventDefault();
      const next = active < 0
        ? (event.key === "ArrowDown" ? 0 : matches.length - 1)
        : Math.max(0, Math.min(matches.length - 1, active + (event.key === "ArrowDown" ? 1 : -1)));
      setOpen(true);
      setActive(next);
    }
  }

  useEffect(() => {
    list.current?.children[active]?.scrollIntoView({ block: "nearest" });
  }, [active, expanded]);

  return <div className="relative min-w-0">
    <label className="block text-xs font-bold">{label}
      <input className="field mt-1" value={value} autoComplete="off"
        role={hasSuggestions ? "combobox" : undefined}
        aria-autocomplete={hasSuggestions ? "list" : undefined} aria-expanded={hasSuggestions ? expanded : undefined}
        aria-controls={expanded ? listId : undefined}
        aria-activedescendant={expanded && matches[active] !== undefined ? `${listId}-${active}` : undefined}
        onFocus={hasSuggestions ? () => { setOpen(true); onFocus?.(); } : undefined}
        onClick={hasSuggestions ? () => setOpen(true) : undefined}
        onBlur={hasSuggestions ? close : undefined} onKeyDown={hasSuggestions ? onKeyDown : undefined}
        onChange={(event) => {
          onChange(event.target.value);
          if (hasSuggestions) { setOpen(true); setActive(-1); }
        }} />
    </label>
    {expanded && <ul ref={list} id={listId} role="listbox" aria-label={`Saran ${label}`}
      className="filter-suggestions">
      {matches.map((option, index) => (
        <li key={option} id={`${listId}-${index}`} role="option" aria-selected={active === index}
          onMouseDown={(event) => event.preventDefault()} onClick={() => choose(option)}>{option}</li>
      ))}
    </ul>}
  </div>;
}
