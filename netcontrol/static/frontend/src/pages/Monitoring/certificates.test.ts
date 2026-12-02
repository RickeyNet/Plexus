import { describe, expect, it } from 'vitest';

import type { Certificate } from '@/api/certificates';

import {
  checkResultText,
  daysLeftText,
  filterCounts,
  manualBody,
  parsePorts,
  trustText,
  validateCertificateSettings,
  validateManualForm,
  visibleCertificates,
  emptyManualForm,
} from './certificates';

function cert(over: Partial<Certificate>): Certificate {
  return {
    key: `scan:${over.id ?? 1}`,
    id: 1,
    source: 'scan',
    host_id: 1,
    hostname: 'fw1',
    ip_address: '192.0.2.10',
    port: 443,
    name: '',
    location: '',
    notes: '',
    status: 'ok',
    detail: '',
    subject: 'CN=fw1.example.com',
    common_name: 'fw1.example.com',
    issuer: 'CN=fw1.example.com',
    issuer_common_name: 'fw1.example.com',
    sans: [],
    serial: '1',
    signature_algorithm: 'ecdsa-with-SHA256',
    signature_hash: 'sha256',
    key_type: 'EC',
    key_bits: 256,
    not_before: null,
    not_after: '2027-01-01T00:00:00Z',
    days_left: 100,
    tier: 'valid',
    fingerprint_sha256: 'ab',
    trusted: false,
    self_signed: true,
    name_matches: true,
    weak: [],
    covered_by: '',
    first_seen_at: null,
    last_seen_at: null,
    last_checked_at: null,
    changed_at: null,
    created_by: '',
    read_only: false,
    ...over,
  };
}

const LIST = [
  cert({ id: 1, key: 'scan:1', days_left: 100 }),
  cert({ id: 2, key: 'scan:2', days_left: 5, tier: 'critical', self_signed: false, trusted: true }),
  cert({ id: 3, key: 'scan:3', days_left: -3, tier: 'expired', weak: ['SHA-1 signature'] }),
  cert({ id: 4, key: 'manual:4', source: 'manual', days_left: 20, tier: 'expiring', name: 'RADIUS', hostname: null, self_signed: false }),
  cert({ id: null, key: 'opnsense:1:cert:x', source: 'opnsense', days_left: null, tier: 'unknown', self_signed: false }),
];

describe('certificate list', () => {
  it('sorts by days left, no date last', () => {
    expect(visibleCertificates(LIST, 'all', '').map((c) => c.key)).toEqual([
      'scan:3',
      'scan:2',
      'manual:4',
      'scan:1',
      'opnsense:1:cert:x',
    ]);
  });

  it('filters expiring, expired, self-signed and weak', () => {
    expect(visibleCertificates(LIST, 'expiring', '').map((c) => c.key)).toEqual(['scan:2', 'manual:4']);
    expect(visibleCertificates(LIST, 'expired', '').map((c) => c.key)).toEqual(['scan:3']);
    expect(visibleCertificates(LIST, 'self-signed', '').map((c) => c.key)).toEqual(['scan:3', 'scan:1']);
    expect(visibleCertificates(LIST, 'weak', '').map((c) => c.key)).toEqual(['scan:3']);
    expect(filterCounts(LIST)).toEqual({ all: 5, expiring: 2, expired: 1, 'self-signed': 2, weak: 1 });
  });

  it('searches the name, host and port', () => {
    expect(visibleCertificates(LIST, 'all', 'radius').map((c) => c.key)).toEqual(['manual:4']);
    expect(visibleCertificates(LIST, 'all', '443')).toHaveLength(5);
  });

  it('labels days and trust', () => {
    expect(daysLeftText(1)).toBe('1 day');
    expect(daysLeftText(0)).toBe('today');
    expect(daysLeftText(-3)).toBe('3 days ago');
    expect(daysLeftText(null)).toBe('-');
    expect(trustText(LIST[1])).toBe('Trusted');
    expect(trustText(LIST[0])).toBe('Self-signed');
    expect(trustText(LIST[3])).toBe('-');
  });

  it('summarises a check', () => {
    expect(checkResultText({ host_id: 1, skipped: 'opted out', ports: [] })).toBe('Not checked: opted out.');
    expect(
      checkResultText({
        host_id: 1,
        skipped: '',
        ports: [
          { port: 443, status: 'ok', detail: '' },
          { port: 8443, status: 'none', detail: 'connection refused' },
        ],
      }),
    ).toBe('1 of 2 ports served a certificate (443: certificate read; 8443: connection refused).');
  });
});

describe('certificate forms', () => {
  it('validates a manual entry', () => {
    expect(validateManualForm(emptyManualForm())).toEqual({ name: 'Name is required', not_after: 'Enter the expiry date' });
    const form = { ...emptyManualForm(), name: ' VPN CA ', not_after: '2027-06-30' };
    expect(validateManualForm(form)).toEqual({});
    expect(manualBody(form).name).toBe('VPN CA');
  });

  it('parses ports', () => {
    expect(parsePorts('8443, 443 443')).toEqual({ ports: [443, 8443] });
    expect(parsePorts('')).toEqual({ ports: [] });
    expect(parsePorts('70000').error).toMatch(/65535/);
    expect(parsePorts('https').error).toMatch(/not a port/);
  });

  it('checks the thresholds', () => {
    const base = {
      enabled: true,
      interval_hours: 24,
      concurrency: 8,
      timeout_seconds: 5,
      ports: [443],
      warning_days: 30,
      critical_days: 7,
      weak_alerts: true,
      change_alerts: false,
    };
    expect(validateCertificateSettings(base)).toBeNull();
    expect(validateCertificateSettings({ ...base, critical_days: 30 })).toMatch(/Critical/);
  });
});
