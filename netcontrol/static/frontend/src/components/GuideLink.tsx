import type { ReactNode } from 'react';
import { Link } from 'react-router';

interface Props {
  /** The Help guide to open, as `Page-Name` or `Page-Name#heading`. */
  guide: string;
  children?: ReactNode;
}

/** A link to a Help guide. `tests/test_help_docs.py` checks every `guide` value resolves. */
export function GuideLink({ guide, children = 'Read the guide' }: Props) {
  return (
    <Link className="page-help-guide" to={`/help/${guide}`}>
      {children}
    </Link>
  );
}
