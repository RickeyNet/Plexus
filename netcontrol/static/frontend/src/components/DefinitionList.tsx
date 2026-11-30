import type { ReactNode } from 'react';

// The label column takes its text's width, up to 60% of the list: a long
// label wraps instead of leaving the value no room on a narrow screen.
const DL_STYLE = {
  display: 'grid',
  gridTemplateColumns: 'fit-content(60%) minmax(0, 1fr)',
  gap: '0.3rem 1rem',
  margin: 0,
} as const;

export interface DefinitionListProps {
  /** One `[label, value]` pair per row; labels must be unique. */
  rows: [string, ReactNode][];
  /** Accessible name of the list. */
  label?: string;
}

/** Read-only label / value rows: muted labels in one column, values wrapping beside them. */
export function DefinitionList({ rows, label }: DefinitionListProps) {
  return (
    <dl style={DL_STYLE} aria-label={label}>
      {rows.map(([name, value]) => (
        <div key={name} style={{ display: 'contents' }}>
          <dt className="text-muted" style={{ overflowWrap: 'anywhere' }}>{name}</dt>
          <dd style={{ margin: 0, overflowWrap: 'anywhere' }}>{value}</dd>
        </div>
      ))}
    </dl>
  );
}
