import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { ReachabilityQuery, ReachabilityReport, ReachabilityRow } from '@/api/meraki';

import { RowTable } from './Reachability';

vi.mock('./PathTracePanel', () => ({ PathTrace: () => null }));

const PLACED =
  'Nothing collected says 203.0.113.77 is on Edge 01: it was placed there only because that was picked for the source. ' +
  'It is collected on Core 01.';
const ADDRESS_ONLY = 'Next hop 198.51.100.2 was matched to Core 01 by its address only: no link on the map joins them.';

function row(fields: Partial<ReachabilityRow>): ReachabilityRow {
  return {
    org_ref: 1,
    org_name: 'Example Org',
    provider: 'meraki',
    site_id: 'S1',
    site_name: 'Site 01',
    node_id: 'd:EDGE',
    source_node: 'meraki:1:d:EDGE',
    node_label: 'Edge 01',
    kind: 'vlan',
    vlan: 10,
    cidr: '192.0.2.0/25',
    name: 'Lan',
    in_vpn: null,
    verdict: 'allowed',
    summary: 'Every hop allows it: Edge 01 → Core 01.',
    traffic: 'tcp/443',
    decided_at: '',
    decided_by: '',
    notes: [],
    dst_cidr: '203.0.113.10',
    dst_name: '',
    dst_site_name: 'Site 02',
    dst_org_ref: null,
    dst_org_name: '',
    dst_provider: '',
    dst_node_id: '',
    dst_node_label: 'Core 01',
    dst_kind: '',
    dst_vlan: null,
    dst_in_vpn: null,
    destination_node: null,
    ...fields,
  };
}

function table(rows: ReachabilityRow[]): string {
  const report = { mode: 'one', rows } as unknown as ReachabilityReport;
  const query = { destination: '203.0.113.10' } as unknown as ReachabilityQuery;
  return renderToStaticMarkup(<RowTable report={report} query={query} rows={rows} open={null} onOpen={() => {}} />);
}

describe('the Reachability result table', () => {
  it('has a Notes column that shows how an end and a next hop were placed', () => {
    const html = table([row({ notes: [PLACED, ADDRESS_ONLY] })]);
    expect(html).toContain('Notes</th>');
    expect(html).toContain(PLACED);
    expect(html).toContain(ADDRESS_ONLY);
  });

  it('leaves the Notes cell empty for a row with no notes, or kept from before rows carried them', () => {
    const html = table([row({}), row({ cidr: '192.0.2.128/25', notes: undefined })]);
    expect(html).toContain('Notes</th>');
    expect(html).not.toContain('placed there only');
    expect(html).not.toContain('by its address only');
  });
});
