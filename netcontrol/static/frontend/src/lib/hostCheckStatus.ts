import type { Check } from '@/api/hostMonitor';

const LABEL = { error: 'Collection failed', unavailable: 'Not available', disabled: 'Disabled' } as const;

export function checkStatus(check?: Check) {
  return check && check.status !== 'ok' ? LABEL[check.status] : 'Unknown';
}
