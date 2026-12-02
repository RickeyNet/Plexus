import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import { SourceReadTimes } from './SourceReadTimes';

describe('SourceReadTimes', () => {
  it('lists the last full collection and status read of each source', () => {
    const html = renderToStaticMarkup(
      <SourceReadTimes
        orgs={[
          {
            provider: 'meraki',
            org_ref: 1,
            org_name: 'Branch org',
            entity_count: 4,
            last_collection_at: '2026-01-01T00:00:00+00:00',
            last_status_read_at: '2026-01-01T00:05:00+00:00',
            last_status_ok_at: '2026-01-01T00:05:00+00:00',
            status_read_error: '',
          },
          {
            provider: 'aws',
            org_ref: -1,
            org_name: 'AWS',
            entity_count: 2,
            last_collection_at: null,
            last_status_read_at: '2026-01-01T00:06:00+00:00',
            last_status_ok_at: null,
            status_read_error: 'Throttled: ec2:DescribeVpnConnections',
          },
          { provider: 'cato', org_ref: 2, org_name: 'Account', entity_count: 1 },
        ]}
      />,
    );
    expect(html).toContain('aria-label="When each source was last read"');
    expect(html).toContain('Branch org');
    expect(html).toContain('title="Throttled: ec2:DescribeVpnConnections"');
    expect(html).toContain('>Failed<');
    // The Cato source has never had a status read.
    expect(html).toContain('>None<');
    expect(html.match(/<tr>/g)).toHaveLength(4);
  });

  it('renders nothing without sources', () => {
    expect(renderToStaticMarkup(<SourceReadTimes orgs={[]} />)).toBe('');
  });
});
