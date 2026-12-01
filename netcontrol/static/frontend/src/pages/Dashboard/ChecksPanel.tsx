import { useMemo } from 'react';

import { useDashboardChecks } from '@/api/dashboard';
import { Badge } from '@/components/Badge';
import { StatGrid, StatTile } from '@/components/StatTile';

import { checkTiles } from './checks';
import { CountLink } from './CountLink';

/**
 * The checks row: services, synthetic probes, path tests, SLA compliance and
 * software advisories (GET /api/dashboard/checks, one request, refreshed with
 * the Dashboard). Each tile counts what is in trouble and opens the page that
 * lists it. Renders nothing while loading, on a failed request, or when the
 * caller has none of these checks (or none of their features).
 */
export function ChecksPanel() {
  const { data } = useDashboardChecks();
  const tiles = useMemo(() => checkTiles(data), [data]);
  if (tiles.length === 0) return null;

  return (
    <div className="glass-card card dashboard-overview-card">
      <div className="dashboard-overview-header">
        <h3 className="dashboard-overview-title">Checks</h3>
      </div>
      <StatGrid compact>
        {tiles.map((t) => (
          <StatTile
            key={t.key}
            label={t.label}
            tone={t.tone}
            value={
              <CountLink to={t.link} label={t.linkLabel}>
                {t.value}
              </CountLink>
            }
            hint={
              t.critical ? (
                <>
                  <Badge tone="danger" size="sm">
                    {t.critical} critical or high
                  </Badge>{' '}
                  {t.hint}
                </>
              ) : (
                t.hint
              )
            }
          />
        ))}
      </StatGrid>
    </div>
  );
}
