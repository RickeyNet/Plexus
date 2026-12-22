import type { AlertGuidance } from '@/api/monitoring';
import { DEVICE_TABS, type DeviceTab, devicePath } from '@/lib/devicePath';

/**
 * The device page tab a "what to check" entry (`AlertGuidance`) points at,
 * as a link target and label; null with no device or no known tab.
 */
export function guidanceTabLink(
  guidance: Pick<AlertGuidance, 'tab'>,
  hostId: number | null | undefined,
): { to: string; label: string } | null {
  if (hostId == null || !guidance.tab) return null;
  const tab = DEVICE_TABS.find((t) => t.id === guidance.tab);
  if (!tab) return null;
  return { to: devicePath(hostId, tab.id as DeviceTab), label: `Open the ${tab.label} tab` };
}
