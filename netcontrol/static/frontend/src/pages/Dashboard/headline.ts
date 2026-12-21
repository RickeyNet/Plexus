// The sentence at the top of the Dashboard in the new interface, built from
// the devices and open alerts the page already loads. Pure, so it is tested
// without rendering (headline.test.ts).
import type { DeviceHealth } from '@/api/dashboard';
import { devicesListLink } from '@/pages/Monitoring/devicesList';

import { dashboardAnchorLink } from './dashboardLinks';
import { classifyDeviceHealth, countNoun, ISSUE_ANCHORS } from './helpers';

export interface Headline {
  /** The one plain sentence. */
  text: string;
  /** True when something needs attention; false for the all-clear wording. */
  attention: boolean;
  /** The primary action: it opens the list the sentence counts. Absent when nothing is wrong. */
  action?: { label: string; to: string };
}

/** Devices that are down, critical or in warning: what "need attention" counts. */
export function devicesNeedingAttention(devices: readonly DeviceHealth[]): number {
  return devices.filter((d) => {
    const status = classifyDeviceHealth(d);
    return status === 'down' || status === 'critical' || status === 'warning';
  }).length;
}

/**
 * The headline, or null when nothing is watched yet (the Get started card
 * speaks for an install with no devices).
 */
export function dashboardHeadline(
  devices: readonly DeviceHealth[],
  criticalAlertCount = 0,
  canOpenDevices = true,
): Headline | null {
  const bad = devicesNeedingAttention(devices);
  if (bad > 0) {
    return {
      text: `${bad} of ${devices.length} ${devices.length === 1 ? 'device needs' : 'devices need'} attention`,
      attention: true,
      // The list is Monitoring's: leave the button off for a user who cannot open it.
      // The server's flagged list also counts hosts flagged by alerts, SLA or
      // certificates, so it can hold more than the sentence's number.
      action: canOpenDevices ? { label: 'Show devices', to: devicesListLink({ problems: true }) } : undefined,
    };
  }
  if (criticalAlertCount > 0) {
    return {
      text: `${countNoun(criticalAlertCount, 'critical alert is', 'critical alerts are')} open`,
      attention: true,
      action: { label: 'Show alerts', to: dashboardAnchorLink(ISSUE_ANCHORS.alerts) },
    };
  }
  if (devices.length === 0) return null;
  return {
    text: `All clear: nothing needs attention across ${countNoun(devices.length, 'device', 'devices')}`,
    attention: false,
  };
}
