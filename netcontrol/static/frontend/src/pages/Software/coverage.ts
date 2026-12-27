// What the overview's advisory coverage says in words: what checks a
// platform's devices for advisories, or why nothing does.
import type { SoftwareAdvisoryCoverage, SoftwareCoverageSource } from '@/api/software';
import { formatBackendDateTime } from '@/lib/datetime';

/** The coverage entry of one platform; undefined when the server sent no coverage or none for it. */
export function coverageFor(
  coverage: readonly SoftwareAdvisoryCoverage[] | null | undefined,
  platform: string,
): SoftwareAdvisoryCoverage | undefined {
  if (!Array.isArray(coverage)) return undefined;
  return coverage.find((entry) => entry.platform === (platform || 'other'));
}

/**
 * The platforms of the listed devices that nothing checks for advisories,
 * each with how many of the listed devices it has. Empty without coverage.
 */
export function uncheckedPlatforms(
  coverage: readonly SoftwareAdvisoryCoverage[] | null | undefined,
  devices: readonly { platform: string }[],
): { entry: SoftwareAdvisoryCoverage; devices: number }[] {
  if (!Array.isArray(coverage)) return [];
  const counts = new Map<string, number>();
  for (const device of devices) {
    const platform = device.platform || 'other';
    counts.set(platform, (counts.get(platform) ?? 0) + 1);
  }
  return coverage
    .filter((entry) => !!entry.reason && counts.has(entry.platform))
    .map((entry) => ({ entry, devices: counts.get(entry.platform) ?? 0 }));
}

/** An advisory source as the coverage line names it. */
export function coverageSourceLabel(source: string): string {
  switch (source) {
    case 'manual':
      return 'entered advisories';
    case 'import':
      return 'imported advisories';
    case 'cisco-psirt':
      return 'Cisco PSIRT';
    case 'cisco-psirt-meraki':
      return 'Cisco PSIRT (Meraki family search)';
    case 'github-ghsa':
      return 'GitHub security advisories';
    default:
      return source;
  }
}

function sourceText(source: SoftwareCoverageSource): string {
  const label = coverageSourceLabel(source.source);
  if (source.source === 'manual' || source.source === 'import') return label;
  if (source.status !== 'ok') return `${label} (not syncing now)`;
  return source.last_sync_at
    ? `${label} (last synced ${formatBackendDateTime(source.last_sync_at)})`
    : `${label} (last sync time not recorded)`;
}

/**
 * The line for a checked platform: its sources that have run or hold an
 * advisory for it, how many advisories concern it, and each sync's time.
 */
export function coverageSummary(entry: SoftwareAdvisoryCoverage): string {
  const sources = (entry.sources ?? []).filter((s) => s.status === 'ok' || s.advisories > 0);
  const against = sources.length > 0 ? sources.map(sourceText).join(', ') : 'the advisories stored for it';
  const count =
    entry.advisories === 1 ? '1 advisory concerns' : `${entry.advisories} advisories concern`;
  const unconfirmed = entry.unconfirmed > 0 ? ` (${entry.unconfirmed} unconfirmed)` : '';
  return `${entry.label} is checked against ${against}. ${count} this platform${unconfirmed}.`;
}

export interface CoverageReason {
  /** Why nothing checks the platform, naming the setting. */
  text: string;
  /** A setting in Settings turns the check on (false: no setting does). */
  hasSetting: boolean;
}

const PSIRT_SECTION = 'Settings → Cisco PSIRT openVuln';
const MERAKI_SECTION = 'Settings → Meraki advisories';
const GITHUB_SECTION = 'Settings → GitHub security advisories';

/** Why nothing checks a platform, in plain words, from its reason code. */
export function coverageReason(entry: SoftwareAdvisoryCoverage): CoverageReason {
  // The first source that is ready but has not run names the sync that is awaited.
  const waiting = (entry.sources ?? []).find((s) => s.status === 'no_sync_yet')?.source ?? '';
  switch (entry.reason) {
    case 'meraki_advisories_off':
      return {
        text: `“Check Meraki devices against Cisco advisories” is off in ${MERAKI_SECTION}.`,
        hasSetting: true,
      };
    case 'psirt_sync_off':
      return { text: `“Sync Cisco PSIRT on a schedule” is off in ${PSIRT_SECTION}.`, hasSetting: true };
    case 'psirt_credentials_missing':
      return {
        text: `The Cisco PSIRT Client ID and Client secret are not set in ${PSIRT_SECTION}.`,
        hasSetting: true,
      };
    case 'github_sync_off':
      return { text: `“Sync the GitHub advisories on a schedule” is off in ${GITHUB_SECTION}.`, hasSetting: true };
    case 'no_sync_yet': {
      const section =
        waiting === 'cisco-psirt-meraki' ? MERAKI_SECTION : waiting === 'github-ghsa' ? GITHUB_SECTION : PSIRT_SECTION;
      const name = waiting ? coverageSourceLabel(waiting) : 'advisory';
      return {
        text: `The ${name} sync is on (${section}) but has not checked anything yet. It runs on its schedule, or an administrator can start it from Sync.`,
        hasSetting: true,
      };
    }
    case 'no_advisory_source':
      return {
        text: 'No advisory sync covers this platform and no enabled advisory names it. Add or import advisories for it on the Advisories card.',
        hasSetting: false,
      };
    default:
      // A code from a newer server.
      return { text: `No advisory source is checking it (${entry.reason}).`, hasSetting: true };
  }
}
