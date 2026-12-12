// Certificates (Monitoring -> Devices -> Certificates, the device page's Hardware
// tab, Settings -> Monitoring): the list filters, the labels and tones, the
// manual entry form and the port list of the settings.

import type {
  Certificate,
  CertificateCheckResult,
  CertificateSettings,
  CertificateTier,
  ManualCertificateInput,
} from '@/api/certificates';
import type { Tone } from '@/lib/severity';
import { formatBackendDate } from '@/lib/datetime';

import { ALERTS_HOST_PARAM, ALERTS_SEARCH_PARAM } from './helpers';
import { ALERTS_BASE } from './monitoringTabs';

export type CertificateFilter = 'all' | 'expiring' | 'expired' | 'self-signed' | 'weak';

export const CERTIFICATE_FILTERS: { key: CertificateFilter; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'expiring', label: 'Expiring' },
  { key: 'expired', label: 'Expired' },
  { key: 'self-signed', label: 'Self-signed' },
  { key: 'weak', label: 'Weak' },
];

/** Whether a certificate belongs in a filter: expiring is within the warning window and not yet expired. */
export function matchesFilter(cert: Certificate, filter: CertificateFilter): boolean {
  switch (filter) {
    case 'expiring':
      return cert.tier === 'expiring' || cert.tier === 'critical';
    case 'expired':
      return cert.tier === 'expired';
    case 'self-signed':
      return cert.self_signed;
    case 'weak':
      return cert.weak.length > 0;
    default:
      return true;
  }
}

/** Case-insensitive search over host, name, port, common name, issuer and location. */
export function matchesSearch(cert: Certificate, text: string): boolean {
  const needle = text.trim().toLowerCase();
  if (!needle) return true;
  return [cert.hostname, cert.ip_address, cert.name, cert.common_name, cert.issuer_common_name, cert.location, cert.port]
    .filter((v) => v != null && v !== '')
    .some((v) => String(v).toLowerCase().includes(needle));
}

/** The list as shown: filtered, searched, fewest days left first (no date last). */
export function visibleCertificates(certs: readonly Certificate[], filter: CertificateFilter, search: string): Certificate[] {
  return certs
    .filter((c) => matchesFilter(c, filter) && matchesSearch(c, search))
    .sort((a, b) => {
      if (a.days_left == null || b.days_left == null) return a.days_left == null ? (b.days_left == null ? 0 : 1) : -1;
      return a.days_left - b.days_left;
    });
}

/** How many certificates each filter holds (the filter chips' counts). */
export function filterCounts(certs: readonly Certificate[]): Record<CertificateFilter, number> {
  const counts = { all: 0, expiring: 0, expired: 0, 'self-signed': 0, weak: 0 } as Record<CertificateFilter, number>;
  for (const c of certs) {
    for (const f of CERTIFICATE_FILTERS) if (matchesFilter(c, f.key)) counts[f.key] += 1;
  }
  return counts;
}

export const TIER_TONE: Record<CertificateTier, Tone> = {
  valid: 'success',
  expiring: 'warning',
  critical: 'danger',
  expired: 'danger',
  unknown: 'neutral',
};

/** "12 days", "today", "3 days ago", or "-" without a date. */
export function daysLeftText(days: number | null): string {
  if (days == null) return '-';
  if (days === 0) return 'today';
  if (days < 0) return `${-days} day${days === -1 ? '' : 's'} ago`;
  return `${days} day${days === 1 ? '' : 's'}`;
}

/** Where a certificate is: `fw1:443`, a manual entry's name, an OPNsense entry's name. */
export function certificateWhere(cert: Certificate): string {
  if (cert.source === 'scan') return `${cert.hostname ?? cert.ip_address ?? `host ${cert.host_id}`}:${cert.port}`;
  return cert.name || cert.common_name || 'certificate';
}

export const SOURCE_LABEL: Record<string, string> = {
  scan: 'Checked',
  manual: 'Manual',
  opnsense: 'OPNsense',
};

/** "RSA 2048", "EC 256", or "-". */
export function keyText(keyType: string, bits: number | null): string {
  if (!keyType) return '-';
  return bits != null ? `${keyType} ${bits}` : keyType;
}

/** The trust column: trusted, not trusted (with self-signed), or unknown. */
export function trustText(cert: Certificate): string {
  if (cert.source !== 'scan') return '-';
  if (cert.trusted) return 'Trusted';
  return cert.self_signed ? 'Self-signed' : 'Not trusted';
}

/** "Name matches" / "Name does not match" / "" when not checked. */
export function nameMatchText(value: boolean | null): string {
  if (value == null) return '';
  return value ? 'Name matches' : 'Name does not match';
}

/** One line for the result of "Check now". */
export function checkResultText(result: CertificateCheckResult): string {
  if (result.skipped) return `Not checked: ${result.skipped}.`;
  if (!result.ports.length) return 'No port to check.';
  const read = result.ports.filter((p) => p.status === 'ok').length;
  const parts = result.ports.map((p) => `${p.port}: ${p.status === 'ok' ? 'certificate read' : p.detail || 'no certificate'}`);
  return `${read} of ${result.ports.length} port${result.ports.length === 1 ? '' : 's'} served a certificate (${parts.join('; ')}).`;
}

// ── Manual entry form ──────────────────────────────────────────────────────

export interface ManualForm {
  name: string;
  not_after: string;
  host_id: number | null;
  location: string;
  notes: string;
  common_name: string;
  issuer: string;
}

export function emptyManualForm(): ManualForm {
  return { name: '', not_after: '', host_id: null, location: '', notes: '', common_name: '', issuer: '' };
}

export function manualFormFrom(cert: Certificate): ManualForm {
  return {
    name: cert.name,
    not_after: cert.not_after ? cert.not_after.slice(0, 10) : '',
    host_id: cert.host_id,
    location: cert.location,
    notes: cert.notes,
    common_name: cert.common_name,
    issuer: cert.issuer,
  };
}

export type ManualFormErrors = Partial<Record<keyof ManualForm, string>>;

export function validateManualForm(form: ManualForm): ManualFormErrors {
  const e: ManualFormErrors = {};
  if (!form.name.trim()) e.name = 'Name is required';
  else if (form.name.trim().length > 120) e.name = 'At most 120 characters';
  if (!/^\d{4}-\d{2}-\d{2}$/.test(form.not_after) || Number.isNaN(Date.parse(form.not_after)))
    e.not_after = 'Enter the expiry date';
  if (form.location.length > 500) e.location = 'At most 500 characters';
  if (form.notes.length > 2000) e.notes = 'At most 2000 characters';
  return e;
}

export function manualBody(form: ManualForm): ManualCertificateInput {
  return {
    name: form.name.trim(),
    not_after: form.not_after,
    host_id: form.host_id,
    location: form.location.trim(),
    notes: form.notes.trim(),
    common_name: form.common_name.trim(),
    issuer: form.issuer.trim(),
  };
}

// ── Settings ───────────────────────────────────────────────────────────────

/** "443, 8443" -> [443, 8443]; an error for anything but ports 1 to 65535 (at most 16). */
export function parsePorts(text: string): { ports: number[]; error?: string } {
  const parts = text
    .split(/[\s,]+/)
    .map((p) => p.trim())
    .filter(Boolean);
  const ports = new Set<number>();
  for (const part of parts) {
    if (!/^\d+$/.test(part)) return { ports: [], error: `'${part}' is not a port number` };
    const n = Number(part);
    if (n < 1 || n > 65535) return { ports: [], error: `${n} is not a port from 1 to 65535` };
    ports.add(n);
  }
  if (ports.size > 16) return { ports: [], error: 'At most 16 ports' };
  return { ports: [...ports].sort((a, b) => a - b) };
}

export function portsText(ports: readonly number[]): string {
  return ports.join(', ');
}

/** The settings form's checks, before sending. */
export function validateCertificateSettings(s: CertificateSettings): string | null {
  if (s.critical_days >= s.warning_days) return 'Critical must be fewer days than Warning.';
  return null;
}

/** The query parameter of the open certificate detail (its `key`), on the Certificates tab and the device page. */
export const CERT_PARAM = 'cert';
/** The Certificates tab's filter and search in the URL. */
export const CERT_FILTER_PARAM = 'filter';
export const CERT_SEARCH_PARAM = 'q';

/** A certificate key from the URL (`scan:12`, `manual:3`, `opnsense:<source>:<entity>`), else null. */
export function parseCertKey(value: string | null): string | null {
  if (!value || value.length > 300 || !/^(scan|manual|opnsense):\S+$/.test(value)) return null;
  return value;
}

/** A list filter from the URL, else null (all). */
export function parseCertFilter(value: string | null): CertificateFilter | null {
  return CERTIFICATE_FILTERS.some((f) => f.key !== 'all' && f.key === value) ? (value as CertificateFilter) : null;
}

/** The id of a checked or manual certificate from its key; null for an OPNsense one (no id). */
export function certIdOfKey(key: string): number | null {
  const m = /^(?:scan|manual):(\d+)$/.exec(key);
  return m ? Number(m[1]) : null;
}

/**
 * Why a certificate is flagged, one plain line per finding: the expiry
 * against today, a certificate no longer served, trust, name and weak key
 * findings, and who alerts on it when another source does. Empty when
 * nothing is wrong.
 */
export function certificateReasons(cert: Certificate): string[] {
  const lines: string[] = [];
  const on = cert.not_after ? formatBackendDate(cert.not_after) : '';
  if (cert.tier === 'expired') {
    lines.push(`Expired on ${on}` + (cert.days_left != null && cert.days_left < 0 ? ` (${daysLeftText(cert.days_left)})` : ''));
  } else if (cert.tier === 'critical' || cert.tier === 'expiring') {
    const left = cert.days_left === 0 ? 'today' : `in ${daysLeftText(cert.days_left)}`;
    lines.push(`Expires on ${on}, ${left} (${cert.tier === 'critical' ? 'critical' : 'warning'} window)`);
  }
  if (cert.source === 'scan' && cert.status === 'missing') {
    lines.push(`No longer served on port ${cert.port ?? '-'}` + (cert.detail ? ` (${cert.detail})` : ''));
  }
  if (cert.source === 'scan' && cert.trusted === false) {
    lines.push(cert.self_signed ? 'Not trusted: self-signed' : 'Not trusted: the chain does not lead to a trusted authority');
  }
  if (cert.name_matches === false) lines.push('Name does not match the host it is served on');
  if (cert.weak.length) lines.push(`Weak: ${cert.weak.join(', ')}`);
  if (lines.length && cert.covered_by) lines.push(`Expiry alerts raised by ${cert.covered_by}`);
  return lines;
}

/**
 * The alerts of a certificate: its device's alerts searched for the name
 * the certificate alerts carry (`cert_inventory.label`); without a device,
 * every alert searched for it.
 */
export function certificateAlertsLink(cert: Certificate): string {
  const params = new URLSearchParams();
  if (cert.host_id != null) params.set(ALERTS_HOST_PARAM, String(cert.host_id));
  params.set(ALERTS_SEARCH_PARAM, certificateWhere(cert));
  return `${ALERTS_BASE}?${params.toString()}`;
}
