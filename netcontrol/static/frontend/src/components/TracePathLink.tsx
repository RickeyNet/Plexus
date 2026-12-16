import type { ReactNode } from 'react';
import { Link } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { canUseFeature } from '@/lib/tabGating';

/**
 * A link to a trace or a run on the Topology map (`to` from
 * lib/tracePath.ts); nothing for a user who may not open the map.
 */
export function TracePathLink({ to, className, title, children }: { to: string; className?: string; title?: string; children: ReactNode }) {
  const auth = useAuthStatus().data;
  if (!canUseFeature('topology', auth)) return null;
  return (
    <Link to={to} className={className} title={title}>
      {children}
    </Link>
  );
}
