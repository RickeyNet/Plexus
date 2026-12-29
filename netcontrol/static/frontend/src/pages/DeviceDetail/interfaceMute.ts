/** Muting on a device's Interfaces tab: the names, tooltips and messages. */
import type { InterfaceChoice } from '@/api/monitoring';
import { countLabel } from '@/lib/formatCount';

/** Muted: the stored choice is "Never". */
export const isMuted = (choice: InterfaceChoice) => choice.setting_monitored === false;

export const MUTE_TITLE =
  'Mute: set to Never, so it is not polled (no traffic, history or alerts) and a critical mark is removed. Applies from the next poll.';
export const UNMUTE_TITLE = 'Unmute: back to By rules. A critical mark is removed. Applies from the next poll.';

export type MuteAction = 'never' | 'rules' | 'always';

/** An unmuted interface a type or name rule still leaves out. */
export interface LeftOut {
  name: string;
  rule: 'type' | 'name';
}

export function stillLeftOut(choices: readonly InterfaceChoice[]): LeftOut[] {
  return choices.flatMap((c) => (c.rule_reason ? [{ name: c.name, rule: c.rule_reason }] : []));
}

const DID: Record<MuteAction, string> = {
  never: 'muted',
  rules: 'unmuted (back to By rules)',
  always: 'set to Always',
};

export function muteResult(action: MuteAction, names: readonly string[], changed: number): string {
  if (!changed) return 'Nothing needed changing.';
  const what = names.length === 1 ? names[0] : countLabel(changed, 'interface', 'interfaces');
  return `${what} ${DID[action]}. Applies from the next poll.`;
}

export function leftOutText(leftOut: readonly LeftOut[]): string {
  return `Still left out: ${leftOut.map((i) => `${i.name} (by the ${i.rule} rule)`).join(', ')}.`;
}
