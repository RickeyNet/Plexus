// Tests of the integrations Outages table: the Site column, the Muted badge
// and the name that opens the entity's detail.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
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

function render(outages: TopologyAvailabilityOutage[]): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={['/monitoring/availability/integrations?days=30']}>
      <TopologyOutagesTable outages={outages} />
    </MemoryRouter>,
  );
}

describe('TopologyOutagesTable', () => {
  it('names the site of each outage', () => {
    const html = render([OUTAGE, { ...OUTAGE, site: '' }]);
    expect(html).toContain('<th>Site</th>');
    expect(html).toContain('<td>Branch-12</td>');
    expect(html).toContain('<td>-</td>');
    expect(html).toContain('Ongoing');
  });

  it('marks the outages of muted entities', () => {
    const plain = render([OUTAGE]);
    expect(plain).not.toContain('Muted');
    const muted = render([{ ...OUTAGE, muted: true }]);
    expect(muted).toMatch(/Branch-12 - Partner VPN<\/a><span[^>]*>Muted<\/span>/);
  });

  it('opens the entity detail from its name, the period kept', () => {
    expect(render([OUTAGE])).toContain(
      '<a href="/monitoring/availability/integrations?days=30&amp;entity=meraki%3A7%3Atunnel%3Avpn%3Apeer%3E12" data-discover="true">Branch-12 - Partner VPN</a>',
    );
  });
});
