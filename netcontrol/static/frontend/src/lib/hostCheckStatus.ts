import type { Check } from '@/api/hostMonitor';

const LABEL = {
  error: 'Collection failed',
  unavailable: 'Not available',
  disabled: 'Disabled',
  unsupported: 'Not assessed on this distribution',
} as const;

export function checkStatus(check?: Check) {
  return check && check.status !== 'ok' ? LABEL[check.status] : 'Unknown';
}

const CVE_LABEL = {
  error: 'Assessment failed: the feed is too old, or the package list was cut or unreadable',
  unavailable: 'Not assessed yet: no package list, or Plexus is still downloading the feed',
  disabled: 'CVE feed downloads are turned off',
  unsupported: 'No CVE feed covers this distribution release',
} as const;

/** The state of a package CVE check that Plexus makes from a reported package list. */
export function cveCheckStatus(check?: Check) {
  return check && check.status !== 'ok' ? CVE_LABEL[check.status] : 'Unknown';
}
