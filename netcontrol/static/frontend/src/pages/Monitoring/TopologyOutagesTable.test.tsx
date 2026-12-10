// Tests of the integrations Outages table: the Site column and the Muted badge.
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { TopologyAvailabilityOutage } from '@/api/monitoring';

import { TopologyOutagesTable } from './TopologyOutagesTable';

const OUTAGE: TopologyAvailabilityOutage = {
  provider: 'meraki',
  org_ref: 7,
  org_name: 'Example Org',
  entity_type: 'tunnel',
  entity_id: 'vpn:peer>12',
  name: 'Branch-12 - Partner VPN',
  site: 'Branch-12',
  host_id: null,
  started_at: '2026-12-01 10:00:00',
  ended_at: null,
  ongoing: true,
  duration_seconds: null,
  muted: false,
};

describe('TopologyOutagesTable', () => {
  it('names the site of each outage', () => {
    const html = renderToStaticMarkup(<TopologyOutagesTable outages={[OUTAGE, { ...OUTAGE, site: '' }]} />);
    expect(html).toContain('<th>Site</th>');
    expect(html).toContain('<td>Branch-12</td>');
    expect(html).toContain('<td>-</td>');
    expect(html).toContain('Ongoing');
  });

  it('marks the outages of muted entities', () => {
    const plain = renderToStaticMarkup(<TopologyOutagesTable outages={[OUTAGE]} />);
    expect(plain).not.toContain('Muted');
    const muted = renderToStaticMarkup(<TopologyOutagesTable outages={[{ ...OUTAGE, muted: true }]} />);
    expect(muted).toMatch(/Branch-12 - Partner VPN<span[^>]*>Muted<\/span>/);
  });
});
