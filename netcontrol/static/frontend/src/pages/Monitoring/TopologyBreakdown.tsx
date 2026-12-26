import { useState } from 'react';

import type { TopologyAvailabilityEntity } from '@/api/monitoring';
import { Pager } from '@/components/Pager';
import { countLabel, formatCount } from '@/lib/formatCount';
import { useFilterOffset } from '@/lib/useFilterOffset';

import { BREAKDOWN_CHOICES, type BreakdownBy, type BreakdownGroup, topologyBreakdown } from './topologyBreakdownGroups';

const PAGE_SIZE = 10;

/**
 * What is down or alerting among the items listed, counted by site, type,
 * source, organization or status reported, the largest first. `onStop`, when
 * the account may make rules, opens the rule form for one group.
 */
export function TopologyBreakdown({
  entities,
  onStop,
}: {
  entities: readonly TopologyAvailabilityEntity[];
  onStop?: (chosen: BreakdownGroup) => void;
}) {
  const [by, setBy] = useState<BreakdownBy>('site');
  const groups = topologyBreakdown(entities, by);
  const [offset, setOffset] = useFilterOffset({ by });
  // The list can shrink under the page shown (a new rule, a filter).
  const start = offset < groups.length ? offset : 0;
  if (groups.length === 0) return null;
  const total = groups.reduce((sum, g) => sum + g.count, 0);

  return (
    <section aria-labelledby="topo-breakdown" className="stack stack-sm" style={{ marginBottom: 'var(--space-4)' }}>
      <div className="toolbar">
        <h3 id="topo-breakdown" style={{ margin: 0 }}>Down or alerting: {formatCount(total)}</h3>
        <label className="text-muted" htmlFor="topo-breakdown-by">Count by:</label>
        <select
          id="topo-breakdown-by"
          className="form-select"
          value={by}
          onChange={(e) => setBy(e.target.value as BreakdownBy)}
        >
          {BREAKDOWN_CHOICES.map((c) => (
            <option key={c.value} value={c.value}>{c.label}</option>
          ))}
        </select>
        <span className="text-muted">{countLabel(groups.length, 'group', 'groups')}, largest first</span>
      </div>
      <ul className="stack stack-sm" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {groups.slice(start, start + PAGE_SIZE).map((row) => (
          <li
            key={row.id}
            className="card card-sm"
            style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: '0.4rem' }}
          >
            <span style={{ fontWeight: 600, flex: 1 }}>{row.name}</span>
            <span>{formatCount(row.count)}</span>
            {onStop && row.conditions && (
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                aria-label={`Stop monitoring: ${row.name}`}
                onClick={() => onStop(row)}
              >
                Stop monitoring
              </button>
            )}
          </li>
        ))}
      </ul>
      <Pager offset={start} pageSize={PAGE_SIZE} total={groups.length} onChange={setOffset} />
    </section>
  );
}
