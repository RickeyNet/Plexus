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

const WINDOWS_CVE_LABEL = {
  error: 'Not assessed: Microsoft\'s security update data does not cover this build, the build was reported without its update revision, or the data is more than three days old',
  unavailable: 'Not assessed yet: Plexus is still downloading Microsoft\'s security update data',
  disabled: 'Not assessed: CVE feed downloads are turned off',
  unsupported: 'Not assessed: Microsoft\'s security update data does not cover this server',
} as const;

/** The state of the check Plexus makes of a Windows build. Anything but a result is "not assessed", never "none found". */
export function windowsCveStatus(check?: Check) {
  return check && check.status !== 'ok' ? WINDOWS_CVE_LABEL[check.status] : 'Not assessed';
}

/** The state of a package CVE check that Plexus makes from a reported package list. */
export function cveCheckStatus(check?: Check) {
  return check && check.status !== 'ok' ? CVE_LABEL[check.status] : 'Unknown';
}
