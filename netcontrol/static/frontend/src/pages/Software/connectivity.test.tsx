import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { ConnectivityReport, ConnectivitySource, ConnectivityStage } from '@/api/software';

import { ConnectivityResults, SourceRow } from './ConnectivityModal';
import {
  checkedFromText,
  connectivityStatusLabel,
  connectivityTone,
  sourceAddressError,
  stageNeedsAttention,
  stagesToShow,
  traceHopsText,
  traceVerdictLabel,
} from './connectivity';

function stage(partial: Partial<ConnectivityStage> & Pick<ConnectivityStage, 'key' | 'status'>): ConnectivityStage {
  return { label: partial.key, message: '', detail: '', hint: '', ...partial };
}

const blocked: ConnectivitySource = {
  key: 'nvd',
  label: 'NVD API',
  used_by: 'CVE enrichment',
  enabled: true,
  url: 'https://services.nvd.nist.gov/rest/json/cves/2.0',
  mirror: false,
  status: 'fail',
  summary: 'Path trace: blocked',
  stages: [
    stage({ key: 'address', label: 'Address', status: 'ok', message: 'services.nvd.nist.gov, TCP port 443' }),
    stage({ key: 'dns', label: 'DNS', status: 'ok', message: 'resolves' }),
    stage({ key: 'guard', label: 'Outbound address guard', status: 'ok', message: 'Allowed' }),
    stage({
      key: 'path',
      label: 'Path trace',
      status: 'fail',
      message: '203.0.113.10: blocked at HQ MX: Layer 3 firewall rules: Rule 1 (deny, Block feeds)',
      hint: 'Allow TCP/443 from 192.0.2.10 to 203.0.113.10 on HQ MX (Layer 3 firewall rules).',
      trace: {
        source: '192.0.2.10',
        target: 'services.nvd.nist.gov',
        protocol: 'tcp',
        port: 443,
        via_proxy: false,
        results: [
          {
            destination: '203.0.113.10',
            verdict: 'blocked',
            summary: 'Blocked',
            stopped_at: 'HQ MX',
            decided_by: 'Layer 3 firewall rules: Rule 1',
            hops: [{ label: 'HQ MX', in: 'VLAN 10', out: '', status: 'blocked' }],
          },
        ],
      },
    }),
    stage({
      key: 'request',
      label: 'Live request',
      status: 'fail',
      message: "No answer: the server's TLS certificate is not trusted",
      hint: 'Add its CA to the trust store (SSL_CERT_FILE).',
    }),
  ],
};

describe('connectivity helpers', () => {
  it('maps every status to a badge tone and label', () => {
    expect(connectivityTone('ok')).toBe('success');
    expect(connectivityTone('warn')).toBe('warning');
    expect(connectivityTone('fail')).toBe('danger');
    expect(connectivityTone('skipped')).toBe('neutral');
    expect(connectivityStatusLabel('fail')).toBe('Failed');
    expect(connectivityStatusLabel('skipped')).toBe('Skipped');
  });

  it('spells out the stages that need attention and a trace that ran', () => {
    expect(stageNeedsAttention({ status: 'warn' })).toBe(true);
    expect(stageNeedsAttention({ status: 'skipped' })).toBe(false);
    expect(stagesToShow(blocked.stages).map((s) => s.key)).toEqual(['path', 'request']);
  });

  it('writes the hops and the verdict of a trace', () => {
    expect(
      traceHopsText({
        hops: [
          { label: 'HQ MX', in: 'VLAN 10', out: 'wan1', status: 'ok' },
          { label: 'Internet', in: '', out: '', status: 'ok' },
        ],
      }),
    ).toBe('HQ MX (VLAN 10 → wan1) → Internet');
    expect(traceVerdictLabel({ verdict: 'allowed', internet: true })).toBe('Reaches the internet');
    expect(traceVerdictLabel({ verdict: 'unreachable' })).toBe('No path');
  });

  it('accepts one address or nothing as the source', () => {
    expect(sourceAddressError('')).toBeNull();
    expect(sourceAddressError('192.0.2.10')).toBeNull();
    expect(sourceAddressError('2001:db8::10')).toBeNull();
    expect(sourceAddressError('192.0.2.0/24')).not.toBeNull();
    expect(sourceAddressError('server.example.com')).not.toBeNull();
  });

  it('says where the traces were from', () => {
    expect(checkedFromText({ source_address: '192.0.2.10', source_user: '' })).toBe(' from 192.0.2.10');
    expect(checkedFromText({ source_address: '192.0.2.10', source_user: 'svc-plexus@example.com' })).toBe(
      ' from 192.0.2.10 as user svc-plexus@example.com',
    );
    expect(checkedFromText({ source_address: '', source_user: 'svc-plexus@example.com' })).toBe(
      ' (no source address: path traces skipped)',
    );
  });
});

describe('connectivity results', () => {
  it('shows a failed stage with its message and hint without a click', () => {
    const html = renderToStaticMarkup(<SourceRow source={blocked} />);
    expect(html).toContain('badge-danger');
    expect(html).toContain('Path trace: Failed');
    expect(html).toContain('blocked at HQ MX');
    expect(html).toContain('What to do:');
    expect(html).toContain('Allow TCP/443 from 192.0.2.10');
    expect(html).toContain('Stops at <strong>HQ MX</strong>');
    expect(html).toContain('TLS certificate is not trusted');
    expect(html).toContain('SSL_CERT_FILE');
    // An OK stage keeps to its badge.
    expect(html).not.toContain('Allowed</div>');
  });

  it('counts the sources of a report', () => {
    const report: ConnectivityReport = {
      checked_at: '2026-01-01 00:00:00',
      source_address: '',
      counts: { ok: 0, warn: 0, fail: 1 },
      sources: [blocked],
    };
    const html = renderToStaticMarkup(<ConnectivityResults report={report} />);
    expect(html).toContain('path traces skipped');
    expect(html).toContain('1 failed');

    const asUser = renderToStaticMarkup(
      <ConnectivityResults report={{ ...report, source_address: '192.0.2.10', source_user: 'Plexus Service' }} />,
    );
    expect(asUser).toContain('from 192.0.2.10 as user Plexus Service: 0 OK');
  });
});
