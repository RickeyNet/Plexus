import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { Certificate } from '@/api/certificates';

import { CertificatesTab } from './CertificatesTab';
import { certIdOfKey, certificateAlertsLink, certificateReasons, parseCertFilter, parseCertKey } from './certificates';

// Invented certificates in the shape of GET /api/monitoring/certificates.
function cert(over: Partial<Certificate>): Certificate {
  return {
    key: 'scan:12',
    id: 12,
    source: 'scan',
    host_id: 7,
    hostname: 'fw-edge-01.example.com',
    ip_address: '192.0.2.20',
    port: 443,
    name: '',
    location: '',
    notes: '',
    status: 'ok',
    detail: '',
    subject: 'CN=fw-edge-01.example.com',
    common_name: 'fw-edge-01.example.com',
    issuer: 'CN=Example CA',
    issuer_common_name: 'Example CA',
    sans: [],
    serial: '01',
    signature_algorithm: 'sha256WithRSAEncryption',
    signature_hash: 'sha256',
    key_type: 'RSA',
    key_bits: 2048,
    not_before: '2026-01-01 00:00:00',
    not_after: '2026-03-20 00:00:00',
    days_left: 9,
    tier: 'critical',
    fingerprint_sha256: 'ab'.repeat(32),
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

const CERTS = [
  cert({}),
  cert({ key: 'manual:3', id: 3, source: 'manual', host_id: null, hostname: null, ip_address: null, port: null, name: 'VPN portal', tier: 'valid', days_left: 200, trusted: null, self_signed: false }),
  cert({
    key: 'bigip:4:cert:/Common/portal.crt', id: null, source: 'bigip', status: 'tracked', read_only: true,
    host_id: null, hostname: null, ip_address: null, port: null, name: 'gateway /Common/portal.crt',
    location: 'BIG-IP virtual server /Common/portal', tier: 'expiring', days_left: 20, trusted: null, self_signed: false,
  }),
];

vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children }: { isOpen: boolean; title?: string; children: ReactNode }) =>
    isOpen ? <div role="dialog"><h3>{title}</h3>{children}</div> : null,
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: { role: 'admin' } }) }));
vi.mock('@/api/certificates', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/certificates')>()),
  useCertificates: () => ({
    isError: false,
    isPending: false,
    data: { certificates: CERTS, warning_days: 30, critical_days: 14, enabled: true },
  }),
  // The detail is still loading: the modal shows the list row.
  useCertificateDetail: () => ({ isError: false, isPending: true, data: undefined }),
  useDeleteCertificate: () => ({ mutateAsync: async () => ({}) }),
}));

function render(url: string): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <CertificatesTab />
    </MemoryRouter>,
  );
}

describe('CertificatesTab', () => {
  it('links each certificate to its device and says why it is flagged', () => {
    const html = render('/monitoring/devices/certificates');
    expect(html).toContain('href="/devices/7"');
    expect(html).toMatch(/Expires on .+, in 9 days \(critical window\)/);
    expect(html).not.toContain('role="dialog"');
  });

  it('opens the detail named by ?cert= with why, the device and the alerts', () => {
    const html = render('/monitoring/devices/certificates?cert=scan%3A12');
    expect(html).toContain('role="dialog"');
    expect(html).toContain('Certificate fw-edge-01.example.com:443');
    expect(html).toContain('Not trusted: self-signed');
    expect(html).toContain('href="/devices/7"');
    // The certificate's alerts by its key, not a name search.
    expect(html).toContain(
      'href="/monitoring/alerts?subject_kind=certificate&amp;subject_ref=scan%3A12&amp;about=fw-edge-01.example.com%3A443&amp;ack=all"',
    );
  });

  it('opens a certificate the filter hides, and keeps the filter from the URL', () => {
    const html = render('/monitoring/devices/certificates?filter=expired&cert=manual%3A3');
    expect(html).toContain('Certificate VPN portal');
    expect(html).toContain('None (not on an inventory device)');
    expect(html).toContain('aria-pressed="true"');
    expect(html).toMatch(/aria-pressed="true"[^>]*>Expired/);
  });

  it('opens a virtual server certificate and links to its own expiry alerts', () => {
    const key = encodeURIComponent('bigip:4:cert:/Common/portal.crt');
    const html = render(`/monitoring/devices/certificates?cert=${key}`);
    expect(html).toContain('Certificate gateway /Common/portal.crt');
    expect(html).toContain('BIG-IP virtual server /Common/portal');
    expect(html).toContain(`subject_kind=certificate&amp;subject_ref=${key}`);
  });
});

describe('certificate helpers', () => {
  it('reads keys and filters from the URL', () => {
    expect(parseCertKey('scan:12')).toBe('scan:12');
    expect(parseCertKey('opnsense:4:abc')).toBe('opnsense:4:abc');
    expect(parseCertKey('other:1')).toBeNull();
    expect(parseCertKey(null)).toBeNull();
    expect(certIdOfKey('manual:3')).toBe(3);
    expect(certIdOfKey('opnsense:4:abc')).toBeNull();
    expect(parseCertFilter('weak')).toBe('weak');
    expect(parseCertFilter('all')).toBeNull();
    expect(parseCertFilter('bogus')).toBeNull();
  });

  it('writes one line per finding', () => {
    expect(certificateReasons(CERTS[1])).toEqual([]);
    const expired = cert({ tier: 'expired', days_left: -3, trusted: true, self_signed: false, weak: ['RSA 1024'], covered_by: 'OPNsense' });
    const lines = certificateReasons(expired);
    expect(lines[0]).toMatch(/^Expired on .+ \(3 days ago\)$/);
    expect(lines.slice(1)).toEqual(['Weak: RSA 1024', 'Expiry alerts raised by OPNsense']);
    expect(certificateReasons(cert({ tier: 'valid', status: 'missing', detail: 'connection refused', trusted: true, self_signed: false }))).toEqual([
      'No longer served on port 443 (connection refused)',
    ]);
    expect(certificateAlertsLink(CERTS[1])).toBe(
      `/monitoring/alerts?subject_kind=certificate&subject_ref=${encodeURIComponent(CERTS[1].key)}&about=VPN+portal&ack=all`,
    );
  });
});
