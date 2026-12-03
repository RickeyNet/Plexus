import { type ReactNode, useState } from 'react';

interface DisclosureProps {
  title: ReactNode;
  /** Status shown beside the title while closed and open (a <Badge>). */
  badge?: ReactNode;
  /** One muted line beside the title: what opening it gives. */
  summary?: ReactNode;
  /** Open on first render. Later changes are ignored: the user owns the state. */
  defaultOpen?: boolean;
  children: ReactNode;
}

/**
 * Collapsible block for a provider, an optional feature or a long form that
 * most visits do not need. The body stays mounted while closed, so a form
 * inside keeps its draft.
 */
export function Disclosure({ title, badge, summary, defaultOpen = false, children }: DisclosureProps) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <details className="disclosure" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="disclosure-summary">
        <span className="disclosure-chevron" aria-hidden="true" />
        <span>{title}</span>
        {badge}
        {summary && <span className="disclosure-meta">{summary}</span>}
      </summary>
      <div className="disclosure-body">{children}</div>
    </details>
  );
}
