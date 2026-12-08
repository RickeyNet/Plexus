import type { CredentialUsage, CredentialUsageEffect } from '@/api/jobs';

import { countLabel } from './formatCount';

/** The page that owns each kind of record that can use a credential. */
export const CREDENTIAL_USAGE_ROUTES: Record<string, string> = {
  active_jobs: '/jobs',
  finished_jobs: '/jobs',
  backup_policies: '/configuration/backups/policies',
  compliance_assignments: '/compliance/assignments',
  deployments: '/change-management/deployments',
  git_sources: '/settings/git-sources',
  sync_connections: '/sync/connections',
  inventory_groups: '/inventory',
  fdm_hosts: '/inventory',
  lab_devices: '/lab',
  upgrade_campaigns: '/software/upgrades',
  default_credential: '/settings/auth',
  service_credential: '/settings/auth',
};

/** The heading of each consequence of a delete, in the order shown. */
export const CREDENTIAL_EFFECT_HEADINGS: { effect: Exclude<CredentialUsageEffect, 'blocks'>; heading: string }[] = [
  { effect: 'deleted', heading: 'Deleted with it' },
  { effect: 'cleared', heading: 'Kept, without this credential' },
  { effect: 'breaks', heading: 'Stops working until you choose another credential' },
];

export type CredentialDeleteState = 'unused' | 'blocked' | 'consequences';

/** Whether a credential with `usage` is unused, cannot be deleted yet, or deletes with consequences. */
export function credentialDeleteState(usage: CredentialUsage[]): CredentialDeleteState {
  if (usage.some((u) => u.effect === 'blocks')) return 'blocked';
  return usage.length ? 'consequences' : 'unused';
}

/**
 * The records of one kind as a line: the names, then "and N more" for the
 * rest ("you cannot see" when the rest are all outside the caller's access).
 * Finished jobs are counted only.
 */
export function credentialUsageText(entry: CredentialUsage): string {
  if (entry.kind === 'finished_jobs') {
    return `${countLabel(entry.count, 'finished job keeps its', 'finished jobs keep their')} history.`;
  }
  const names = entry.items.map((i) => i.name);
  const rest = Math.max(0, entry.count - names.length);
  if (!rest) return names.join(', ');
  const restHidden = entry.hidden > 0 && entry.hidden === rest;
  if (!names.length) return restHidden ? `${rest} you cannot see` : '';
  return `${names.join(', ')} and ${rest} more${restHidden ? ' you cannot see' : ''}`;
}
