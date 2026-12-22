import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import type { CatoCheckFinding } from '@/api/monitoring';

import { CatoCheckPanel } from './CatoCheckPanel';

// Invented findings in the shape of GET /api/monitoring/cato-egress/findings.
function finding(over: Partial<CatoCheckFinding>): CatoCheckFinding {
  return {
    id: 1,
    finding_key: 'k1',
    cato_org_ref: 3,
    cato_org_name: 'Example Cato',
    provider: 'aws',
    resource_id: 'i-0example',
    resource_name: 'web-01',
    public_ip: '203.0.113.10',
    private_ip: '198.51.100.10',
    protocol: 'tcp',
    ports: '443',
    filter_name: 'sg-web',
    rule_name: 'https',
    rule_id: 'r1',
    kind: 'not_allowed',
    kind_label: 'Not allowed',
    severity: 'warning',
    message: 'Cato egress is not allowed in.',
    detail: {},
    status: 'open',
    first_seen: '2026-12-01 08:00:00',
    last_seen: '2026-12-01 09:00:00',
    resolved_at: '',
    ...over,
  };
}

function render(findings: CatoCheckFinding[]): string {
  const useFindings = () => ({ data: { findings }, isPending: false, error: null }) as never;
  return renderToStaticMarkup(
    <MemoryRouter>
      <CatoCheckPanel
        title="Cato egress check"
        description="Checks the cloud allow-lists."
        what="Cato egress findings"
        emptyText="No findings."
        ruleHeader="Allow-list"
        useFindings={useFindings}
      />
    </MemoryRouter>,
  );
}

describe('CatoCheckPanel', () => {
  it('links a finding to the tracked entity of its cloud resource, else names it as text', () => {
    let html = render([finding({ entity_key: 'aws:4:device:i:i-0example' })]);
    expect(html).toContain('href="/monitoring/availability/integrations?entity=aws%3A4%3Adevice%3Ai%3Ai-0example"');
    expect(html).toContain('>web-01</a>');
    html = render([finding({ entity_key: '' })]);
    expect(html).toContain('web-01');
    expect(html).not.toContain('availability/integrations');
  });
});
