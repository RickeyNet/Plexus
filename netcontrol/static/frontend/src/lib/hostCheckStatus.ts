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
