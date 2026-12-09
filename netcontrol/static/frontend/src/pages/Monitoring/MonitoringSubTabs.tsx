import { Suspense, type ReactNode } from 'react';

import { useAuthStatus } from '@/api/auth';
import { PageLoader } from '@/components/PageLoader';
import { TabBar } from '@/components/TabBar';
import { visibleTabs } from '@/lib/tabGating';
import { usePathTab } from '@/lib/usePathTab';

import type { MonitoringSubTab } from './monitoringTabs';

interface MonitoringSubTabsProps<K extends string> {
  /** The parent tab's path: the first sub-tab shows there, the others at `<base>/<key>`. */
  base: string;
  tabs: readonly MonitoringSubTab<K>[];
  'aria-label': string;
  /** The open sub-tab's panel; lazy panels load inside this component's Suspense. */
  children: (tab: K) => ReactNode;
}

/**
 * A Monitoring tab that groups several views (Devices, Events, Availability &
 * SLA): the sub-tab row, driven by the URL and gated like the top row, the
 * open view's one-line description, and its panel.
 */
export function MonitoringSubTabs<K extends string>({
  base,
  tabs,
  'aria-label': ariaLabel,
  children,
}: MonitoringSubTabsProps<K>) {
  const { data: auth } = useAuthStatus();
  const shown = visibleTabs(tabs, auth);
  const [tab, selectTab] = usePathTab(
    base,
    tabs.map((t) => t.key),
    tabs[0].key,
    auth ? shown.map((t) => t.key) : undefined,
  );
  const note = tabs.find((t) => t.key === tab)?.note;

  return (
    <div>
      <TabBar tabs={shown} active={tab} onChange={selectTab} size="sm" aria-label={ariaLabel} />
      {/* The description shows while the view's chunk loads, so it sits outside the Suspense. */}
      {note && (
        <p className="text-muted" style={{ margin: '0 0 var(--space-3)', fontSize: 'var(--text-sm)' }}>
          {note}
        </p>
      )}
      <Suspense fallback={<PageLoader />}>{children(tab)}</Suspense>
    </div>
  );
}
