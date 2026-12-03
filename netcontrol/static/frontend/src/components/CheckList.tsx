import { useId, type ReactNode } from 'react';

export interface CheckItem {
  id: number;
  name: string;
  disabled?: boolean;
  /** Muted remarks after the name, e.g. "(no API key)". */
  notes?: string[];
}

/**
 * A labelled, scrollable checkbox list with a tri-state "Select all" over the
 * enabled items. `placeholder`, when set, replaces the items (loading, error,
 * nothing to choose).
 */
export function CheckList({
  label,
  items,
  selected,
  onChange,
  placeholder,
}: {
  label: string;
  items: CheckItem[];
  selected: ReadonlySet<number>;
  onChange: (next: Set<number>) => void;
  placeholder?: ReactNode;
}) {
  const labelId = useId();
  const usable = items.filter((i) => !i.disabled);
  const chosen = usable.filter((i) => selected.has(i.id)).length;
  return (
    <div className="form-group">
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '0.5rem',
        }}
      >
        <span className="form-label" id={labelId}>{label}</span>
        {!placeholder && usable.length > 0 && (
          <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.85em', cursor: 'pointer' }}>
            <input
              type="checkbox"
              aria-label={`Select all ${label}`}
              checked={chosen === usable.length}
              ref={(el) => {
                if (el) el.indeterminate = chosen > 0 && chosen < usable.length;
              }}
              onChange={(e) => onChange(new Set(e.target.checked ? usable.map((i) => i.id) : []))}
            />
            Select all
          </label>
        )}
      </div>
      <div
        role="group"
        aria-labelledby={labelId}
        style={{
          maxHeight: 200,
          overflowY: 'auto',
          border: '1px solid var(--border)',
          borderRadius: '0.5rem',
          padding: '0.5rem 0.75rem',
        }}
      >
        {placeholder ||
          items.map((i) => (
            <label
              key={i.id}
              style={{
                display: 'flex',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: '0.5rem',
                padding: '0.35rem 0',
                cursor: i.disabled ? 'default' : 'pointer',
                opacity: i.disabled ? 0.6 : 1,
              }}
            >
              <input
                type="checkbox"
                disabled={i.disabled}
                checked={selected.has(i.id)}
                onChange={(e) => {
                  const next = new Set(selected);
                  if (e.target.checked) next.add(i.id);
                  else next.delete(i.id);
                  onChange(next);
                }}
              />
              <span>{i.name}</span>
              {i.notes?.map((n) => (
                <span key={n} style={{ fontSize: '0.8em', color: 'var(--text-muted)' }}>{n}</span>
              ))}
            </label>
          ))}
      </div>
    </div>
  );
}
