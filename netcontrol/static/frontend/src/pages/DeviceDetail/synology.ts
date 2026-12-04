import type { SynologyDisk, SynologyVolume } from '@/api/deviceDetail';
import type { Tone } from '@/lib/severity';

/**
 * Badge tones of a Synology NAS's states. The server classes every code of
 * the Synology MIBs (netcontrol/integrations/synology/snmp.py) and sends the
 * class with it, so the page does not keep a second copy of the code tables.
 */
const CLASS_TONES: Record<string, Tone> = {
  ok: 'success',
  degraded: 'warning',
  failed: 'danger',
  action: 'info',
  unused: 'neutral',
  unknown: 'neutral',
};

const RANK = ['', 'unused', 'unknown', 'ok', 'action', 'degraded', 'failed'];

/** A server class (`ok`, `degraded`, `failed`, …) → tone. */
export function nasTone(kind: string | null | undefined): Tone {
  return CLASS_TONES[kind ?? ''] ?? 'neutral';
}

/** The worse of several classes ('' when none was read). */
export function worstClass(...kinds: (string | null | undefined)[]): string {
  return kinds.reduce<string>((worst, kind) => (RANK.indexOf(kind ?? '') > RANK.indexOf(worst) ? (kind ?? '') : worst), '');
}

/** A disk's worst state: its deployment status, health or role. */
export function diskClass(disk: SynologyDisk): string {
  return worstClass(disk.status_class, disk.health_class, disk.role_class);
}

/** A volume's state: the DSM Enterprise summary when there is one, else its RAID status. */
export function volumeState(volume: SynologyVolume): { label: string; kind: string } {
  if (volume.summary != null) return { label: volume.summary_label || 'Unknown', kind: volume.summary_class || '' };
  return { label: volume.status_label || 'Unknown', kind: volume.status_class || '' };
}

/** How many items are in each problem class: "1 failed, 2 degraded", "" for none. */
export function problemSummary(kinds: string[]): string {
  const failed = kinds.filter((k) => k === 'failed').length;
  const degraded = kinds.filter((k) => k === 'degraded').length;
  return [failed && `${failed} failed`, degraded && `${degraded} degraded`].filter(Boolean).join(', ');
}
