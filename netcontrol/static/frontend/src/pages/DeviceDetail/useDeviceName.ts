import { useMonitoringPollHistory } from '@/api/deviceDetail';

/** The device's hostname for a saved chart's file name; "device-<id>" until it is known, "all devices" for none. */
export function useDeviceName(hostId: number | null): string {
  const polls = useMonitoringPollHistory(hostId, 1);
  if (hostId == null) return 'all devices';
  return polls.data?.polls?.[0]?.hostname || `device-${hostId}`;
}
