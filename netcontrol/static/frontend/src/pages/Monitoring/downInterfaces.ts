// The Interfaces down list: its URL, names and messages.

import type { DownInterfaceAction, DownInterfaceKind } from '@/api/downInterfaces';
import { countLabel } from '@/lib/formatCount';

export const DOWN_INTERFACES_PATH = '/monitoring/devices/interfaces';

export const KIND_LABELS: Record<DownInterfaceKind, string> = {
  network: 'Network link',
  end_device: 'End device',
  unclassified: 'Unclassified',
  critical: 'Critical',
};

/** The kind filter's value for what the alert scope setting counts. */
export const COUNTED = 'counted';

export function parseKind(value: string | null): DownInterfaceKind | typeof COUNTED | null {
  return value === COUNTED || (value != null && value in KIND_LABELS) ? (value as DownInterfaceKind) : null;
}

export function parseShow(value: string | null): 'never' | null {
  return value === 'never' ? 'never' : null;
}

export function parseGroup(value: string | null): number | null {
  const id = Number(value);
  return Number.isInteger(id) && id > 0 ? id : null;
}

/** The list; `counted`: only what the Dashboard and Right now count. */
export function downInterfacesLink({ counted = false } = {}): string {
  return counted ? `${DOWN_INTERFACES_PATH}?kind=${COUNTED}` : DOWN_INTERFACES_PATH;
}

const interfacesText = (n: number) => countLabel(n, 'interface', 'interfaces');

export const ACTION_LABELS: Record<DownInterfaceAction, string> = {
  never: 'Never monitor',
  rules: 'Back to rules',
  critical: 'Mark critical',
};

export function choiceConfirm(action: DownInterfaceAction, count: number): string {
  const n = interfacesText(count);
  if (action === 'never') {
    return `Set ${n} to never monitored? From the next poll they raise no alerts and keep no history. A critical flag on them is removed.`;
  }
  if (action === 'rules') {
    return `Return ${n} to the monitoring rules? Their never or always monitored choice and their critical flag are removed.`;
  }
  return `Mark ${n} critical? Each raises a critical alert while it is down.`;
}

export function choiceResult(changed: number, skipped: number): string {
  const done = changed
    ? `${interfacesText(changed)} changed. The counts follow at each device's next poll.`
    : 'Nothing needed changing.';
  return skipped ? `${done} ${interfacesText(skipped)} on devices you may not change left as before.` : done;
}

export function undoResult(restored: number, left: number): string {
  const done = `${interfacesText(restored)} put back.`;
  return left ? `${done} ${interfacesText(left)} changed again since and left as now.` : done;
}
