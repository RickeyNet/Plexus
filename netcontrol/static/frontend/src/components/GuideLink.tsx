import type { ReactNode } from 'react';
import { Link } from 'react-router';

interface Props {
  /** The Help guide to open, as `Page-Name` or `Page-Name#heading`. */
  guide: string;
  children?: ReactNode;
  /** Keep an open form and its unsaved values in the current tab. */
  newTab?: boolean;
}

/** A link to a Help guide. `tests/test_help_docs.py` checks every `guide` value resolves. */
export function GuideLink({ guide, children = 'Read the guide', newTab = false }: Props) {
  return (
    <Link
      className="page-help-guide"
      to={`/help/${guide}`}
      target={newTab ? '_blank' : undefined}
      rel={newTab ? 'noopener noreferrer' : undefined}
    >
      {children}
    </Link>
  );
}
