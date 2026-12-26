import type { CriticalInterfaceSource, CriticalInterfaces, PortDownVerdict } from '@/api/monitoring';

// Critical interfaces of a device (GET/PUT
// /api/monitoring/hosts/{id}/critical-interfaces). "manual" names are the
// operator's flags, the only ones a PUT replaces; "link" names are critical
// because of a discovered link to another inventory device and are set by
// the server.

/** Why a linked interface cannot be unflagged on the device page. */
export const LINK_CRITICAL_REASON =
  'Critical because it links (CDP/LLDP) to another inventory device. Turn off "Linked interfaces are critical" in Settings > Monitoring to change it.';

/** Why a user who may not change the device sees the state read only. */
export const CRITICAL_READ_ONLY_REASON = 'You can view critical interfaces of this device but not change them.';

/** Why a port with the reason `unknown` does not count when it is down. */
export const NOT_CLASSIFIED_REASON =
  'No CDP / LLDP neighbor was ever seen on this port, or it did not say what it is. Mark the port critical to count it.';

/** Whether a port counts when it is down, and why, in words. */
export function portDownText({ reason, neighbor }: PortDownVerdict): string {
  switch (reason) {
    case 'critical':
      return 'Yes: critical';
    case 'port_channel':
      return 'Yes: port-channel';
    case 'port_channel_member':
      return 'Yes: port-channel member';
    case 'network':
      return `Yes: links to ${neighbor || 'a network device'}`;
    case 'end_device':
      return `No: end device${neighbor ? ` ${neighbor}` : ''}`;
    default:
      return `No: not classified${neighbor ? ` (${neighbor})` : ''}`;
  }
}

/** Interface name -> whether it counts when it is down; null when the setting counts by another choice. */
export function portVerdicts(data: CriticalInterfaces | undefined): Map<string, PortDownVerdict> | null {
  return data?.ports ? new Map(data.ports.map((p) => [p.if_name, p])) : null;
}

/** Interface name -> why it is critical. */
export function criticalSources(data: CriticalInterfaces | undefined): Map<string, CriticalInterfaceSource> {
  return new Map((data?.interfaces ?? []).map((i) => [i.if_name, i.source]));
}

/** The PUT body's names after flagging (`critical` true) or unflagging `name`:
 *  the current manual names with `name` added or removed. */
export function nextManualNames(data: CriticalInterfaces | undefined, name: string, critical: boolean): string[] {
  const manual = (data?.interfaces ?? []).filter((i) => i.source === 'manual').map((i) => i.if_name);
  if (critical) return manual.includes(name) ? manual : [...manual, name];
  return manual.filter((n) => n !== name);
}

/** Critical interfaces whose name is not in the interface table (renamed or
 *  removed), so they stay visible and can be unflagged. */
export function missingCritical(
  data: CriticalInterfaces | undefined,
  tableNames: Iterable<string>,
): { if_name: string; source: CriticalInterfaceSource }[] {
  const shown = new Set(tableNames);
  return (data?.interfaces ?? []).filter((i) => !shown.has(i.if_name));
}
