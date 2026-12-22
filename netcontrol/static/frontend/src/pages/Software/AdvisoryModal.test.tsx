import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { SoftwareAdvisory } from '@/api/software';
import { expectFormWiring } from '@/components/modalFormTesting';

import { AdvisoryModal } from './AdvisoryModal';

// The real Modal portals into document.body; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ children, footer }: { children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

const SEVERITIES = ['critical', 'high', 'medium', 'low', 'info'];
const CVE_PLACEHOLDER = 'CVE-2026-0001, CVE-2026-0002';

function render(node: ReactNode): string {
  return renderToStaticMarkup(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
}

const fieldNotice: SoftwareAdvisory = {
  advisory_id: 'FN74035',
  kind: 'field-notice',
  source: 'manual',
  title: 'Example hardware notice',
  severity: 'medium',
  cvss: null,
  platform: '',
  product_match: 'C9300',
  affected_versions: ['*'],
  fixed_versions: [],
  cves: [],
  bug_ids: ['CSCwf67316'],
  url: '',
  published: '',
  summary: '',
  enabled: true,
};

describe('AdvisoryModal', () => {
  it('starts as a security advisory, with the CVE and bug ID fields', () => {
    const html = render(<AdvisoryModal advisory={null} platforms={[]} severities={SEVERITIES} onClose={() => {}} />);
    expectFormWiring(html, 'Add Advisory');
    expect(html).toContain('<option value="advisory" selected="">Security advisory</option>');
    expect(html).toContain('Advisory ID');
    expect(html).toContain(CVE_PLACEHOLDER);
    expect(html).toContain('Bug IDs');
    expect(html).toContain('CVSS');
  });

  it('a new field notice asks for its number and impact rating, and has no CVE field', () => {
    const html = render(
      <AdvisoryModal advisory={null} defaultKind="field-notice" platforms={[]} severities={SEVERITIES} onClose={() => {}} />,
    );
    expectFormWiring(html, 'Add Field Notice');
    expect(html).toContain('<option value="field-notice" selected="">Field notice</option>');
    expect(html).toContain('Field notice number');
    expect(html).toContain('placeholder="FN74035"');
    expect(html).toContain('FN74035 or 74035');
    expect(html).toContain('Impact rating');
    expect(html).toContain('Bug IDs');
    expect(html).not.toContain(CVE_PLACEHOLDER);
    expect(html).not.toContain('CVSS');
  });

  it('an edited field notice keeps its kind and its bug IDs', () => {
    const html = render(
      <AdvisoryModal advisory={fieldNotice} platforms={[]} severities={SEVERITIES} onClose={() => {}} />,
    );
    expectFormWiring(html, 'Save Field Notice');
    expect(html).toContain('<option value="field-notice" selected="">Field notice</option>');
    expect(html).toContain('value="CSCwf67316"');
    expect(html).not.toContain(CVE_PLACEHOLDER);
  });
});
