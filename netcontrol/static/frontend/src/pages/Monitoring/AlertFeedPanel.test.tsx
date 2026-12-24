import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { AlertFeedSource } from '@/api/vendorAlerts';

import { AlertFeedPanel } from './AlertFeedPanel';
import { EMPTY_FEED_FILTER, type AlertFeedFilter, type AlertFeedRow } from './alertFeed';

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: { role: 'operator' } }) }));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ alert: vi.fn() }) }));

// Invented rows in the shape the Meraki and vendor feed panels pass.
function row(title: string, source: string, orgRef = 1, muted = false, hostId: number | null = null): AlertFeedRow {
  return {
    key: title,
    severity: 'warning',
    status: 'open',
    title,
    message: '',
    subject: 'ap-lobby-01',
    where: 'Lobby',
    source,
    orgRef,
    startedAt: '2026-11-20 08:00:00',
    lastAt: '2026-11-20 08:00:00',
    via: 'poll',
    alertVia: 'notification',
    muted,
    hostId,
    searchText: `${title}\nap-lobby-01\nlobby\n${source}`.toLowerCase(),
  };
}

function render(
  rows: AlertFeedRow[] | undefined,
  over: { filter?: AlertFeedFilter; total?: number; sources?: AlertFeedSource[] } = {},
) {
  return renderToStaticMarkup(
    <MemoryRouter>
      <AlertFeedPanel
        title="Meraki alerts"
        description="Alerts from the dashboard."
        what="Meraki alerts"
        emptyText="No Meraki alerts."
        rows={rows}
        total={over.total}
        sources={over.sources}
        filter={over.filter ?? EMPTY_FEED_FILTER}
        onFilterChange={vi.fn()}
        query={{ isPending: false, error: null, refetch: vi.fn() } as never}
        includeResolved={false}
        onIncludeResolved={vi.fn()}
      />
    </MemoryRouter>,
  );
}

describe('AlertFeedPanel', () => {
  it('has a search, a severity filter and sortable columns', () => {
    const html = render([row('APs went down', 'Example Org A')]);
    expect(html).toContain('aria-label="Search Meraki alerts"');
    expect(html).toContain('placeholder="Search Meraki alerts: name, device / network, organization…"');
    expect(html).toContain('aria-label="Filter Meraki alerts by severity"');
    for (const heading of ['Severity', 'Alert', 'Device / network', 'Organization', 'Started', 'Last seen']) {
      expect(html).toContain(`class="th-sort">${heading}<span`);
    }
    // Sorted by severity until a header is clicked.
    expect(html).toContain('aria-sort="ascending"');
    // One organization: nothing to choose between.
    expect(html).not.toContain('by organization');
    expect(html).not.toContain('Clear filters');
    expect(html).not.toContain('Showing');
  });

  it('links an entry matched to an inventory device to its page; Poll Now is under Configure now', () => {
    const html = render([row('APs went down', 'Example Org A', 1, false, 7), row('Uplink down', 'Example Org A')]);
    expect(html).toContain('href="/devices/7"');
    expect(html).toContain('>ap-lobby-01</a>');
    expect(html).not.toContain('Poll Now');
    expect(html).not.toContain('Open in Alerts');
  });

  it('shows what Azure reported of a failed backup under the rule description, or that it gave no reason', () => {
    const base = { ...row('Backup failure', 'Example Azure'), message: 'Fires when a scheduled backup fails' };
    let html = render([{ ...base, note: 'Item: app-vm-01 · Azure reported: 400042 The VM agent is not responding' }]);
    expect(html).toContain('Fires when a scheduled backup fails');
    expect(html).toContain('Azure reported: 400042 The VM agent is not responding');
    html = render([{ ...base, note: "Azure gave no specific reason; see the vault's Backup Jobs view" }]);
    expect(html).toContain('Azure gave no specific reason; see the vault&#x27;s Backup Jobs view');
    expect(render([base])).not.toContain('Azure reported');
  });

  it('links an entry about a tracked entity to its detail view, not its Source', () => {
    const entity = { ...row('Site down', 'Example Org A'), subject: 'Branch One', entityKey: 'cato:1:site:s-9' };
    let html = render([entity]);
    expect(html).toContain('href="/monitoring/availability/integrations?entity=cato%3A1%3Asite%3As-9"');
    expect(html).toContain('>Branch One</a>');
    // Matched to an inventory device too: the device page, and the entity view beside it.
    html = render([{ ...entity, hostId: 7 }]);
    expect(html).toContain('href="/devices/7"');
    expect(html).toContain('>Availability of Branch One</a>');
    // Neither: the name as text.
    expect(render([{ ...entity, entityKey: '' }])).not.toContain('availability/integrations');
  });

  it('offers the organizations when the alerts come from more than one', () => {
    const html = render([row('APs went down', 'Example Org B', 2), row('Uplink down', 'Example Org A', 1)]);
    expect(html).toContain('aria-label="Filter Meraki alerts by organization"');
    expect(html).toContain('All organizations');
    expect(html.indexOf('<option value="1">Example Org A')).toBeLessThan(html.indexOf('<option value="2">Example Org B'));
  });

  it('offers every organization the server lists, the one chosen selected', () => {
    const sources = [
      { org_ref: 1, org_name: 'Example Org A', count: 30 },
      { org_ref: 2, org_name: 'Example Org B', count: 10 },
    ];
    const filter = { ...EMPTY_FEED_FILTER, orgRef: 2 };
    const html = render([row('Uplink down', 'Example Org B', 2)], { filter, total: 1, sources });
    expect(html).toContain('<option value="1">Example Org A</option>');
    expect(html).toContain('<option value="2" selected="">Example Org B</option>');
    // Filtered on the server: how many of the feed's alerts are shown.
    expect(html).toContain('Showing 1 of 40 alerts.');
    expect(html).toContain('Clear filters');
  });

  it('says when the server cut the list off', () => {
    const html = render([row('APs went down', 'Example Org A')], { total: 1200 });
    expect(html).toContain(`Showing the first 1 of ${(1200).toLocaleString()} matching alerts - narrow the search.`);
  });

  it('keeps the empty and all-muted states, and says when a search matches nothing', () => {
    expect(render([])).toContain('No Meraki alerts.');
    expect(render([row('Port flapping', 'Example Org A', 1, true)])).toContain('Every alert listed is muted');
    const searched = render([], { filter: { ...EMPTY_FEED_FILTER, search: 'nothing like it' }, total: 0 });
    expect(searched).toContain('No alert matches the search and filters.');
    expect(searched).not.toContain('No Meraki alerts.');
  });
});
