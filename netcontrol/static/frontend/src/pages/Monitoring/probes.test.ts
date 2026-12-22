import { describe, expect, it } from 'vitest';

import type { Probe, ProbeResult } from '@/api/serviceMonitoring';

import {
  certExpiryState,
  emptyProbeForm,
  failedChecks,
  isExpectedStatus,
  latencyPoints,
  probeFormBody,
  probeFormFrom,
  probeReasonLine,
  probeTargetText,
  validateProbeForm,
  visibleOptionFields,
  type ProbeForm,
} from './probes';

// An invented probe in the shape of GET /api/monitoring/probes.
function probe(over: Partial<Probe> = {}): Probe {
  return {
    id: 1,
    name: 'Portal health page',
    probe_type: 'http',
    target: 'https://portal.example.com/health',
    port: null,
    host_id: null,
    hostname: null,
    enabled: true,
    interval_seconds: 60,
    timeout_seconds: 5,
    failures_to_alert: 2,
    severity: 'critical',
    latency_warn_ms: null,
    options: {},
    status: 'up',
    status_since: '2026-11-30T10:00:00Z',
    last_checked_at: '2026-11-30T10:05:00Z',
    last_latency_ms: 41.2,
    last_packet_loss_pct: null,
    last_detail: 'HTTP 200',
    consecutive_failures: 0,
    cert_expires_at: null,
    created_by: 'admin',
    created_at: '2026-11-30T09:00:00Z',
    updated_at: '2026-11-30T09:00:00Z',
    ...over,
  };
}

const form = (over: Partial<ProbeForm>): ProbeForm => ({ ...emptyProbeForm(), name: 'Check', ...over });

describe('probe form per type', () => {
  it('starts with the contract defaults', () => {
    const f = emptyProbeForm();
    expect([f.probe_type, f.interval_seconds, f.timeout_seconds, f.failures_to_alert, f.severity]).toEqual(['http', '60', '5', '2', 'critical']);
    expect([f.method, f.expected_status, f.verify_tls, f.cert_warn_days, f.record_type, f.count]).toEqual(['GET', '200-399', true, '21', 'A', '3']);
  });

  it('sends the HTTP options, and no body match for HEAD', () => {
    const body = probeFormBody(form({ target: ' https://portal.example.com/ ', body_contains: 'ok', latency_warn_ms: '300' }));
    expect(body).toMatchObject({ probe_type: 'http', target: 'https://portal.example.com/', port: null, latency_warn_ms: 300 });
    expect(body.options).toEqual({ method: 'GET', expected_status: '200-399', body_contains: 'ok', verify_tls: true, cert_warn_days: 21 });
    expect(probeFormBody(form({ target: 'https://portal.example.com/', method: 'HEAD', body_contains: 'ok' })).options)
      .toEqual({ method: 'HEAD', expected_status: '200-399', verify_tls: true, cert_warn_days: 21 });
  });

  it('sends the TCP port and the TLS options only with TLS', () => {
    expect(probeFormBody(form({ probe_type: 'tcp', target: '192.0.2.10', port: '443', tls: true, cert_warn_days: '14' })))
      .toMatchObject({ port: 443, options: { tls: true, verify_tls: true, cert_warn_days: 14 } });
    expect(probeFormBody(form({ probe_type: 'tcp', target: '192.0.2.10', port: '22' })).options).toEqual({ tls: false });
  });

  it('sends the DNS and ICMP options', () => {
    expect(probeFormBody(form({ probe_type: 'dns', target: 'www.example.com', server: '198.51.100.53', record_type: 'MX', expected: 'mail' })).options)
      .toEqual({ server: '198.51.100.53', record_type: 'MX', expected: 'mail' });
    expect(probeFormBody(form({ probe_type: 'icmp', target: '192.0.2.1', count: '5' }))).toMatchObject({ port: null, options: { count: 5 } });
  });

  it('reads a probe back, with defaults for the options it does not set', () => {
    const f = probeFormFrom(probe({ probe_type: 'tcp', target: '203.0.113.5', port: 8443, options: { tls: true }, latency_warn_ms: 120 }));
    expect([f.port, f.tls, f.verify_tls, f.cert_warn_days, f.latency_warn_ms]).toEqual(['8443', true, true, '21', '120']);
    expect(probeFormBody(probeFormFrom(probe({ options: { method: 'HEAD', expected_status: '200,301-302' } }))).options)
      .toEqual({ method: 'HEAD', expected_status: '200,301-302', verify_tls: true, cert_warn_days: 21 });
  });

  it('shows only the option fields of the type', () => {
    expect(visibleOptionFields(form({}))).toEqual(['method', 'expected_status', 'body_contains', 'verify_tls', 'cert_warn_days']);
    expect(visibleOptionFields(form({ method: 'HEAD' }))).not.toContain('body_contains');
    expect(visibleOptionFields(form({ probe_type: 'tcp' }))).toEqual(['tls']);
    expect(visibleOptionFields(form({ probe_type: 'tcp', tls: true }))).toEqual(['tls', 'verify_tls', 'cert_warn_days']);
    expect(visibleOptionFields(form({ probe_type: 'dns' }))).toEqual(['server', 'record_type', 'expected']);
    expect(visibleOptionFields(form({ probe_type: 'icmp' }))).toEqual(['count']);
  });
});

describe('probe validation', () => {
  it('accepts a valid form of each type', () => {
    expect(validateProbeForm(form({ target: 'https://portal.example.com/health' }))).toEqual({});
    expect(validateProbeForm(form({ probe_type: 'tcp', target: 'db.example.com', port: '5432' }))).toEqual({});
    expect(validateProbeForm(form({ probe_type: 'dns', target: 'www.example.com' }))).toEqual({});
    expect(validateProbeForm(form({ probe_type: 'icmp', target: '2001:db8::1' }))).toEqual({});
  });

  it('checks the target by type', () => {
    expect(validateProbeForm(form({ target: 'portal.example.com' })).target).toContain('http://');
    expect(validateProbeForm(form({ target: `https://example.com/${'a'.repeat(2000)}` })).target).toContain('2000');
    expect(validateProbeForm(form({ probe_type: 'icmp', target: 'a b' })).target).toContain('host name');
    expect(validateProbeForm(form({ probe_type: 'icmp', target: '' })).target).toBe('Target is required');
  });

  it('checks the ranges of the contract', () => {
    const e = validateProbeForm(form({
      target: 'https://portal.example.com',
      interval_seconds: '20',
      timeout_seconds: '31',
      failures_to_alert: '0',
      latency_warn_ms: '-1',
      cert_warn_days: '400',
      expected_status: '200-',
    }));
    expect(Object.keys(e).sort()).toEqual(['cert_warn_days', 'expected_status', 'failures_to_alert', 'interval_seconds', 'latency_warn_ms', 'timeout_seconds']);
    expect(validateProbeForm(form({ probe_type: 'tcp', target: '192.0.2.1', port: '70000' })).port).toContain('65535');
    expect(validateProbeForm(form({ probe_type: 'icmp', target: '192.0.2.1', count: '11' })).count).toContain('1 to 10');
  });

  it('allows only A and AAAA without a DNS server', () => {
    expect(validateProbeForm(form({ probe_type: 'dns', target: 'example.com', record_type: 'MX' })).record_type).toContain('A and AAAA');
    expect(validateProbeForm(form({ probe_type: 'dns', target: 'example.com', record_type: 'MX', server: '198.51.100.53' }))).toEqual({});
    expect(validateProbeForm(form({ probe_type: 'dns', target: 'example.com', server: 'dns.example.com' })).server).toContain('IP address');
  });

  it('reads expected status lists', () => {
    expect(isExpectedStatus('200-399')).toBe(true);
    expect(isExpectedStatus('200, 301-302')).toBe(true);
    expect(isExpectedStatus('2xx')).toBe(false);
    expect(isExpectedStatus('')).toBe(false);
  });
});

describe('probe list and results', () => {
  it('shows host:port for a TCP target', () => {
    expect(probeTargetText(probe({ probe_type: 'tcp', target: '192.0.2.10', port: 443 }))).toBe('192.0.2.10:443');
    expect(probeTargetText(probe())).toBe('https://portal.example.com/health');
  });

  it('places a certificate expiry against the probe warning window', () => {
    const now = Date.parse('2026-11-30T00:00:00Z');
    expect(certExpiryState(probe(), now)).toBeNull();
    expect(certExpiryState(probe({ cert_expires_at: '2026-12-10T00:00:00Z' }), now)).toBe('soon');
    expect(certExpiryState(probe({ cert_expires_at: '2027-02-10T00:00:00Z' }), now)).toBe('ok');
    expect(certExpiryState(probe({ cert_expires_at: '2026-11-29T00:00:00Z' }), now)).toBe('expired');
    expect(certExpiryState(probe({ cert_expires_at: '2026-12-10T00:00:00Z', options: { cert_warn_days: 5 } }), now)).toBe('ok');
    expect(certExpiryState(probe({ cert_expires_at: '2026-12-01T00:00:00Z', options: { cert_warn_days: 0 } }), now)).toBe('ok');
  });

  it('picks the latency points and the newest failed checks', () => {
    const r = (t: string, status: 'up' | 'down', latency: number | null): ProbeResult =>
      ({ checked_at: t, status, latency_ms: latency, packet_loss_pct: null, detail: status === 'up' ? 'HTTP 200' : 'timeout' });
    const results = [r('t1', 'up', 40), r('t2', 'down', null), r('t3', 'up', 42), r('t4', 'down', null)];
    expect(latencyPoints(results)).toEqual([{ time: 't1', value: 40 }, { time: 't3', value: 42 }]);
    expect(failedChecks(results).map((x) => x.checked_at)).toEqual(['t4', 't2']);
    expect(failedChecks(results, 1).map((x) => x.checked_at)).toEqual(['t4']);
  });
});

describe('application probes', () => {
  it('sends the application options and the credential only when typed or cleared', () => {
    const base = form({ probe_type: 'app', target: 'https://ha.example.com:8123', credential: 'invented-token' });
    const body = probeFormBody(base);
    expect(body.options).toEqual({ app: 'home_assistant', verify_tls: true, cert_warn_days: 21 });
    expect(body.credential).toBe('invented-token');
    expect('credential' in probeFormBody({ ...base, credential: '', has_credential: true })).toBe(false);
    expect(probeFormBody({ ...base, app: 'jellyfin', credential: '', clear_credential: true }).credential).toBe('');
    expect('credential' in probeFormBody(form({ credential: 'ignored' }))).toBe(false);
  });

  it('reads an application probe back without its credential', () => {
    const f = probeFormFrom(probe({ probe_type: 'app', target: 'http://media.example.com:8096', options: { app: 'jellyfin' }, has_credential: true }));
    expect([f.app, f.credential, f.has_credential, f.clear_credential]).toEqual(['jellyfin', '', true, false]);
    expect(visibleOptionFields(f)).toEqual(['verify_tls', 'cert_warn_days']);
  });

  it('requires a Home Assistant token unless one is stored, and a base URL', () => {
    const ha = form({ probe_type: 'app', target: 'https://ha.example.com:8123' });
    expect(validateProbeForm(ha).credential).toContain('long-lived access token');
    expect(validateProbeForm({ ...ha, has_credential: true }).credential).toBeUndefined();
    expect(validateProbeForm({ ...ha, has_credential: true, clear_credential: true }).credential).toBeDefined();
    expect(validateProbeForm({ ...ha, credential: 'two words' }).credential).toContain('no spaces');
    expect(validateProbeForm({ ...ha, app: 'jellyfin' })).toEqual({});
    expect(validateProbeForm({ ...ha, app: 'jellyfin', target: 'https://ha.example.com/?a=1' }).target).toContain('base URL');
  });
});

describe('probeReasonLine', () => {
  const now = Date.parse('2026-11-30T12:00:00Z');

  it('says since when a probe is down, its last error and the failures against the alert count', () => {
    const p = probe({ status: 'down', status_since: '2026-11-30T11:30:00Z', last_detail: 'HTTP 503', consecutive_failures: 1, failures_to_alert: 3 });
    expect(probeReasonLine(p, now)).toBe('Down since 30m ago: HTTP 503 · 1 failed check in a row (alerts at 3)');
    expect(probeReasonLine(probe({ status: 'down', status_since: null, last_detail: '' }), now)).toBe('Down: the last check failed');
  });

  it('flags high latency and a certificate expiring, and is empty for a healthy probe', () => {
    expect(probeReasonLine(probe({ last_latency_ms: 310, latency_warn_ms: 200 }), now)).toBe('Latency 310.0 ms above the 200.0 ms warning');
    expect(probeReasonLine(probe({ cert_expires_at: '2026-12-02T00:00:00Z' }), now)).toMatch(/^Certificate expires /);
    expect(probeReasonLine(probe({ cert_expires_at: '2026-11-01T00:00:00Z' }), now)).toMatch(/^Certificate expired /);
    expect(probeReasonLine(probe({ last_latency_ms: 20, latency_warn_ms: 200 }), now)).toBe('');
  });
});
