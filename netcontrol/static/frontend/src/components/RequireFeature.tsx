import type { ReactNode } from 'react';

import type { AuthStatus } from '@/api/auth';
import { useAuthStatus } from '@/api/auth';
import { EmptyState } from '@/components/EmptyState';
import { PageHeader } from '@/components/PageHeader';
import { canUseFeature } from '@/lib/tabGating';

/** The page body for a signed-in user: the children, or a no-access message. */
export function FeatureGate({
  feature,
  title,
  auth,
  children,
}: {
  feature: string;
  title: string;
  auth: AuthStatus | undefined;
  children: ReactNode;
}) {
  if (canUseFeature(feature, auth)) return <>{children}</>;
  return (
    <div className="stack">
      <PageHeader title={title} />
      <EmptyState
        message="You do not have access to this page"
        description="Ask an administrator to give your account access to it."
      />
    </div>
  );
}

/**
 * Wraps a page whose sidebar entry is gated on `feature`, so opening its
 * address directly shows a no-access message and not the page's load errors.
 */
export function RequireFeature({ feature, title, children }: { feature: string; title: string; children: ReactNode }) {
  const { data: auth } = useAuthStatus();
  return (
    <FeatureGate feature={feature} title={title} auth={auth}>
      {children}
    </FeatureGate>
  );
}
