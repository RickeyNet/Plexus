import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import type { ProblemChange, ProblemTopology } from '@/api/monitoring';

import { ProblemChanges } from './ProblemChanges';

const change = (kind: ProblemChange['kind'], id: number): ProblemChange => ({
  kind, id, at: '2026-01-02T03:00:00+00:00', title: `${kind} change`, devices: ['core-sw-1'], status: '',
});

function render(changes: ProblemChange[], total = changes.length): string {
  const data: ProblemTopology = {
    nodes: [], links: [], total: 0, limit: 150, truncated: false, omitted: 0,
    changes, changes_total: total, changes_hours: 24,
  };
  return renderToStaticMarkup(
    <MemoryRouter>
      <ProblemChanges data={data} />
    </MemoryRouter>,
  );
}

describe('ProblemChanges', () => {
  it('links each kind to its page', () => {
    const html = render([change('config', 1), change('deployment', 2), change('upgrade', 3), change('topology', 4)]);
    expect(html).toContain('href="/configuration/drift?event=1"');
    expect(html).toContain('href="/change-management/deployments?deployment=2"');
    expect(html).toContain('href="/software/upgrades?campaign=3"');
    expect(html).toContain('href="/topology?changes=4"');
  });

  it('says when there is none and when the list is cut', () => {
    expect(render([])).toContain('No changes are recorded');
    expect(render([change('config', 1)], 120)).toContain('newest 1 of 120');
  });
});
