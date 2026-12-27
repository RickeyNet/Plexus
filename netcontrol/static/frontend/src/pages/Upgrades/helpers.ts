import { formatBackendDateTime, formatRelativeTime, parseBackendDate } from '@/lib/datetime';
import type { Tone } from '@/lib/severity';

/** State of the campaign viewer's live event stream (its WebSocket). */
export type LiveStreamState = 'connecting' | 'open' | 'closed' | 'error';

// What the operator is told about the live stream, instead of the raw
// socket state: a badge label and tone, whether it pulses, and a hint.
export function liveStreamStatus(state: LiveStreamState): {
  label: string;
  tone: Tone;
  live: boolean;
  title: string;
} {
  switch (state) {
    case 'open':
      return { label: 'Live', tone: 'success', live: true, title: 'Events appear here as they happen' };
    case 'connecting':
      return { label: 'Connecting…', tone: 'info', live: false, title: 'Opening the live event stream' };
    case 'error':
      return {
        label: 'Not connected',
        tone: 'danger',
        live: false,
        title: 'The live event stream could not be opened. Close and reopen the campaign to retry.',
      };
    default:
      return {
        label: 'Disconnected',
        tone: 'neutral',
        live: false,
        title: 'The live event stream closed. Close and reopen the campaign to reconnect.',
      };
  }
}

/** Whether a campaign's devices wait for Commit after the reload: the
 * stored option, or for a campaign saved before it existed, the retired
 * "Verify upgrade after reboot" turned off (the server reads it the same
 * way). */
export function holdBeforeCommit(options: {
  hold_before_commit?: boolean;
  verify_upgrade?: boolean;
}): boolean {
  if (typeof options.hold_before_commit === 'boolean') return options.hold_before_commit;
  return options.verify_upgrade === false;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

// Boot mode badge for the campaign table: INSTALL (upgradable), BUNDLE
// (install-mode upgrades and ISSU are blocked until converted), or unread.
export function bootModeDisplay(mode: string | null | undefined): {
  label: string;
  badgeClass: string;
  title: string;
} {
  if (mode === 'install') {
    return {
      label: 'INSTALL',
      badgeClass: 'badge-success',
      title: 'Install mode: install-mode upgrades and ISSU can run',
    };
  }
  if (mode === 'bundle') {
    return {
      label: 'BUNDLE',
      badgeClass: 'badge-danger',
      title:
        'Bundle mode: install-mode upgrades and ISSU are blocked. Convert the switch to install mode (boot flash:packages.conf) first.',
    };
  }
  return {
    label: '-',
    badgeClass: '',
    title: 'Not read yet: Prestage, Transfer or Check status reads it from the switch',
  };
}

// APC Smart-UPS firmware file: <prefix><UPS ID>UPS_<major>-<minor>.enc,
// e.g. SRT1025UPS_15-0.enc. Mirrors netcontrol/integrations/apc/firmware.py.
const UPS_FIRMWARE_RE = /^[A-Za-z]{2,8}\d{4}UPS_\d{1,3}-\d{1,3}\.enc$/i;

export function isUpsFirmwareFile(name: string | null | undefined): boolean {
  return UPS_FIRMWARE_RE.test((name || '').split('/').pop() || '');
}

// A campaign holds either UPS devices or other devices (the backend refuses
// a mix). It is a UPS campaign when a device has a UPS ID read from its NMC,
// or every mapped image is UPS firmware.
export function isUpsCampaign(
  imageMap: Record<string, string>,
  devices: { ups_id?: string | null }[],
): boolean {
  if (devices.some((d) => Boolean(d.ups_id))) return true;
  const images = Object.values(imageMap);
  return images.length > 0 && images.every(isUpsFirmwareFile);
}

/** What the Activate dialog says about stacks among the devices to reload (no
 * ids means all of them): each known stack, and how many devices have no
 * member count yet. A device with a boot mode was read and runs IOS XE, which
 * has no count. */
export function stackReloads(
  devices: {
    id: number;
    ip_address: string;
    hostname?: string | null;
    boot_mode?: string | null;
    stack_members?: number | null;
  }[],
  deviceIds: number[],
): { stacks: { id: number; name: string; members: number }[]; unread: number } {
  const targets = deviceIds.length > 0 ? devices.filter((d) => deviceIds.includes(d.id)) : devices;
  return {
    stacks: targets.flatMap((d) => {
      const members = d.stack_members ?? 0;
      const name = d.hostname && d.hostname !== d.ip_address ? `${d.hostname} (${d.ip_address})` : d.ip_address;
      return members > 1 ? [{ id: d.id, name, members }] : [];
    }),
    unread: targets.filter((d) => !d.stack_members && !d.boot_mode).length,
  };
}

// The Firmware (CPLD) column and step show only when the campaign has a
// device the step applies to. A UPS campaign never shows it. An answer
// without the cpld_applies field (an older server) keeps showing it.
export function campaignShowsCpld(
  devices: { cpld_applies?: boolean | null }[],
  ups: boolean,
): boolean {
  if (ups) return false;
  if (!devices.some((d) => d.cpld_applies !== undefined && d.cpld_applies !== null)) return true;
  // null = not known yet (model not read), so the step may still apply.
  return devices.some((d) => d.cpld_applies !== false);
}

/** Whether a device of the campaign has the Upgrade EPLD step (NX-OS). */
export function campaignShowsEpld(devices: { upgrade_steps?: string[] }[]): boolean {
  return devices.some((d) => d.upgrade_steps?.includes('epld'));
}

export interface UpgradeStepCopy {
  prestage: string;
  transfer: string;
  activate: string;
  activateNow: string;
  verify: string;
  cpld: string;
  epld: string;
}

// What each campaign step does, for a switch campaign or a UPS campaign.
export function upgradeStepCopy(ups: boolean): UpgradeStepCopy {
  if (ups) {
    return {
      prestage:
        'Pre-checks only: UPS ID and firmware, NMC firmware, active alarms, and the image for this UPS ID. Nothing changes on the UPS.',
      transfer: 'Copy the .enc firmware to /tmp on each NMC (SCP) and confirm it is there. No change to the UPS yet.',
      activate:
        'Install the firmware through the NMC and wait for it to finish (up to 30 min, 45 for SRYL). The UPS output stays on.',
      activateNow: 'Install now',
      verify: 'Reconnect and confirm each UPS reports the target firmware.',
      cpld: 'Not used for a UPS.',
      epld: 'Not used for a UPS.',
    };
  }
  return {
    prestage: 'Health-check each device, back up its config, and free flash space. Safe — no reboot.',
    transfer: 'Copy the image to each device, verify it, and expand it ready to boot. Still no reboot.',
    activate: 'Reboot devices into the new image. Causes downtime — run now or schedule it.',
    activateNow: 'Activate now (reload)',
    verify: 'Reconnect and confirm each device is running the target version.',
    cpld:
      'Optional, after Verify: bring Catalyst 9400 supervisor CPLD up to the version the release lists. The standby reloads (a lone supervisor takes the chassis down); other devices are skipped.',
    epld:
      'Optional, after Verify, NX-OS only: upgrade the EPLDs the release left behind. The switch reloads where one needs it; vPC peers go one at a time.',
  };
}

// scp-style clock for transfer ETA/elapsed: "00:54", "12:07", "1:02:33".
// Unknown (null/negative/non-finite) renders as scp's "--:--".
export function formatEta(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '--:--';
  const s = Math.floor(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const pad = (n: number) => String(n).padStart(2, '0');
  return h ? `${h}:${pad(m)}:${pad(sec)}` : `${pad(m)}:${pad(sec)}`;
}

export type UpgradePhase =
  | 'prestage'
  | 'transfer'
  | 'activate'
  | 'verify'
  | 'verify_prestage'
  | 'cpld'
  | 'epld'
  | 'commit';

export function phaseLabel(phase: UpgradePhase | string): string {
  const labels: Record<string, string> = {
    prestage: 'Prestage',
    transfer: 'Transfer',
    activate: 'Activate',
    verify: 'Verify Upgrade',
    // Phase key kept for stored history; it is the read-only status check.
    verify_prestage: 'Check Status',
    cpld: 'Firmware (CPLD)',
    epld: 'Upgrade EPLD',
    commit: 'Commit',
  };
  return (
    labels[phase] ||
    phase.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())
  );
}

export function campaignStatusBadgeClass(
  status: string | null | undefined,
  isRunning: boolean,
): string {
  if (status?.includes('failed')) return 'badge-danger';
  // Pending or missed schedules take precedence over the running flag: a
  // scheduled campaign keeps an armed (sleeping) task, so isRunning is true,
  // but we want it to read as "waiting", not "in progress".
  if (status === 'activate_missed') return 'badge-warning';
  if (status?.startsWith('scheduled_')) return 'badge-warning';
  if (isRunning) return 'badge-info';
  if (status?.includes('complete')) return 'badge-success';
  return 'badge-secondary';
}

// Human-friendly version of the raw campaign status strings the backend
// stores (e.g. "scheduled_activate", "running_transfer", "activate_missed").
// Showing the raw token to operators is confusing, so translate the common
// ones and fall back to a generic prettifier for anything new.
const STATUS_LABELS: Record<string, string> = {
  created: 'Created',
  scheduled_activate: 'Reload scheduled',
  running_prestage: 'Prestaging…',
  running_transfer: 'Transferring…',
  running_activate: 'Activating (reload)…',
  running_verify: 'Verifying…',
  running_verify_prestage: 'Checking status…',
  running_cpld: 'Upgrading supervisor CPLD…',
  cpld_complete: 'CPLD done',
  cpld_partial: 'CPLD partly done',
  running_epld: 'Upgrading EPLDs…',
  epld_complete: 'EPLDs done',
  epld_partial: 'EPLDs partly done',
  prestage_complete: 'Prestage complete',
  transfer_complete: 'Transfer complete',
  activate_complete: 'Activated',
  verify_complete: 'Verified',
  verify_prestage_complete: 'Status checked — all ready',
  verify_prestage_partial: 'Status checked',
  verify_prestage_failed: 'Status checked — none ready',
  activate_missed: 'Reload missed — reschedule',
  cancelled: 'Cancelled',
};

export function campaignStatusLabel(
  status: string | null | undefined,
): string {
  if (!status) return 'Created';
  const mapped = STATUS_LABELS[status];
  if (mapped) return mapped;
  if (status.endsWith('_failed')) {
    return `${phaseLabel(status.slice(0, -'_failed'.length))} failed`;
  }
  if (status.endsWith('_complete')) {
    return `${phaseLabel(status.slice(0, -'_complete'.length))} complete`;
  }
  if (status.startsWith('running_')) {
    return `${phaseLabel(status.slice('running_'.length))}…`;
  }
  if (status.startsWith('scheduled_')) {
    return `${phaseLabel(status.slice('scheduled_'.length))} scheduled`;
  }
  return status.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

// Parse a stored scheduled_at (ISO 8601, UTC offset) and render it in the
// viewer's local timezone plus a relative span. Returns null for missing or
// unparseable input so callers can simply skip rendering.
export function formatScheduledTime(
  iso: string | null | undefined,
  now: number = Date.now(),
): { absolute: string; relative: string } | null {
  const when = parseBackendDate(iso);
  if (!when) return null;
  return { absolute: formatBackendDateTime(when), relative: formatRelativeTime(when, now) };
}

// Short column headers for the per-device phase table.
const PHASE_COLUMN_LABELS: Record<string, string> = {
  prestage: 'Prestage',
  transfer: 'Transfer',
  activate: 'Activate',
  verify: 'Verify',
  cpld: 'CPLD',
  epld: 'EPLD',
};

export function phaseColumnLabel(phase: string): string {
  return PHASE_COLUMN_LABELS[phase] || phaseLabel(phase);
}

// A per-device phase status in words. "skipped" is a device the phase does
// not apply to (Firmware (CPLD) on a non-9400); "manual" waits for a person.
export function phaseStatusLabel(status: string): string {
  if (status === 'skipped') return 'Not applicable';
  return status.charAt(0).toUpperCase() + status.slice(1);
}

// Whether a per-device phase status counts towards the step's done total.
export function phaseStatusDone(status: string | null | undefined): boolean {
  return status === 'completed' || status === 'skipped';
}

// ── Hold before commit ─────────────────────────────────────────────────────

/** A device Activate held: reloaded and checked, waiting for an operator's Commit. */
export function isAwaitingCommit(device: { phase?: string | null }): boolean {
  return device.phase === 'awaiting_commit';
}

/** A vPC pair's second switch, not upgraded yet: Commit of it upgrades and reloads it. */
export function waitsForPeer(device: { phase?: string | null; pair_state?: string | null }): boolean {
  return isAwaitingCommit(device) && device.pair_state === 'waiting';
}

/** What the row says about where the device is, in words where the stored phase is only a key. */
export function devicePhaseText(device: { phase?: string | null; phase_detail?: string | null }): string {
  if (device.phase === 'epld_done') return 'EPLDs up to date';
  const worded = device.phase === 'pair_check_pending' || device.phase === 'not_compared';
  return (worded && device.phase_detail) || device.phase || 'pending';
}

/** A device a campaign edit cannot remove: a phase is running on it, or it
 *  is waiting for Commit or being committed. The server keeps these rows. */
export function isLockedInEdit(device: {
  phase?: string | null;
  prestage_status?: string | null;
  transfer_status?: string | null;
  activate_status?: string | null;
  verify_status?: string | null;
  epld_status?: string | null;
}): boolean {
  return (
    isAwaitingCommit(device) ||
    device.phase === 'committing' ||
    [
      device.phase,
      device.prestage_status,
      device.transfer_status,
      device.activate_status,
      device.verify_status,
      device.epld_status,
    ].includes('running')
  );
}

/** Why a device's state comparison did not pass (stored as JSON text or a list). */
export function stateReasons(value: string[] | string | null | undefined): string[] {
  if (Array.isArray(value)) return value.filter((r) => typeof r === 'string' && r);
  if (!value) return [];
  try {
    const parsed: unknown = JSON.parse(value);
    return Array.isArray(parsed) ? parsed.filter((r): r is string => typeof r === 'string' && r !== '') : [];
  } catch {
    return [];
  }
}

/** Whether Commit needs an override reason: anything but a passed comparison, including one never made. */
export function commitNeedsOverride(device: { state_verdict?: string | null }): boolean {
  return device.state_verdict !== 'passed';
}

export const OVERRIDE_REASON_MIN = 10;
export const OVERRIDE_REASON_MAX = 500;

/** What is wrong with a typed override reason, or undefined when it is fine (the server counts it trimmed). */
export function overrideReasonError(text: string): string | undefined {
  const n = text.trim().length;
  if (n < OVERRIDE_REASON_MIN) return `Give a reason of at least ${OVERRIDE_REASON_MIN} characters.`;
  if (n > OVERRIDE_REASON_MAX) return `Keep the reason to ${OVERRIDE_REASON_MAX} characters or fewer.`;
  return undefined;
}

export interface CommitPlan {
  /** Devices to send. */
  ids: number[];
  /** The ones whose comparison did not pass, with their reasons. */
  failed: { id: number; reasons: string[] }[];
  /** The dialog asks for a reason and its button reads "Commit anyway". */
  needsOverride: boolean;
  /** The device is a vPC pair's second switch: the dialog confirms its upgrade, not a commit. */
  secondPeer: boolean;
}

/**
 * What a Commit click covers: the given devices, or every device waiting,
 * keeping only those still waiting. A vPC pair's second switch is only
 * covered when it is given: confirming it reloads it.
 */
export function planCommit(
  devices: {
    id: number;
    phase?: string | null;
    pair_state?: string | null;
    state_verdict?: string | null;
    state_reasons?: string[] | string | null;
  }[],
  onlyIds?: number[],
): CommitPlan {
  const wanted = onlyIds ? new Set(onlyIds) : null;
  const waiting = devices.filter((d) => isAwaitingCommit(d) && (wanted ? wanted.has(d.id) : !waitsForPeer(d)));
  const failed = waiting
    .filter(commitNeedsOverride)
    .map((d) => ({ id: d.id, reasons: stateReasons(d.state_reasons) }));
  return {
    ids: waiting.map((d) => d.id),
    failed,
    needsOverride: failed.length > 0,
    secondPeer: waiting.some(waitsForPeer),
  };
}

export interface CommitWait {
  text: string;
  tone: 'neutral' | 'warning' | 'danger';
}

const WARN_WITHIN_MS = 30 * 60 * 1000;

function clock(date: Date): string {
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

/** "1 h 52 min", "35 min", "under 1 min". */
export function formatTimeLeft(ms: number): string {
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 1) return 'under 1 min';
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return h ? `${h} h ${m} min` : `${m} min`;
}

/**
 * What a held row says about the switch's auto-abort timer. `deadline` is
 * when the switch rolls back (a backend timestamp), `readAt` when it was
 * read; with no deadline the stored timer text is shown.
 */
export function commitWaitText(
  deadline: string | null | undefined,
  readAt: string | null | undefined,
  storedText: string | null | undefined,
  now: number,
): CommitWait {
  const end = parseBackendDate(deadline);
  if (!end) {
    return { text: storedText?.trim() || 'The auto-abort time is not known. Use Read timer.', tone: 'neutral' };
  }
  const left = end.getTime() - now;
  if (left <= 0) {
    return {
      text: 'The auto-abort time has passed: the switch has probably rolled back. Run Verify to read it.',
      tone: 'danger',
    };
  }
  const read = parseBackendDate(readAt);
  return {
    text: `Rolls back at ${clock(end)} (in ${formatTimeLeft(left)})${read ? `, read at ${clock(read)}` : ''}`,
    tone: left < WARN_WITHIN_MS ? 'warning' : 'neutral',
  };
}

// ── What a device type can do (the server reads it from the drivers) ───────

interface DeviceSupport {
  steps: string[];
  image_platform: string;
  refusal: string;
}

export interface DeviceTypeSupport {
  default_device_type: string;
  device_types: Record<string, DeviceSupport>;
}

/** A host's support; a type with no driver has none. Null while not loaded. */
export function deviceSupport(
  deviceType: string | null | undefined,
  support: DeviceTypeSupport | undefined,
): DeviceSupport | null {
  if (!support) return null;
  return (
    support.device_types[deviceType || support.default_device_type] || {
      steps: [],
      image_platform: '',
      refusal: 'Activate not supported on this platform',
    }
  );
}

/** The images that fit at least one of the chosen devices; all of them when none is known. */
export function imagesForDevices<T extends { platform?: string | null }>(
  images: T[],
  deviceTypes: (string | null | undefined)[],
  support: DeviceTypeSupport | undefined,
): T[] {
  const wanted = new Set(
    deviceTypes.map((t) => deviceSupport(t, support)).flatMap((s) => (s?.steps.length ? [s.image_platform] : [])),
  );
  return wanted.size ? images.filter((img) => wanted.has(img.platform || 'iosxe')) : images;
}

/** A file that holds NX-OS EPLDs only: no switch runs it, so it is never offered as its image. */
export function isEpldImage(image: { platform?: string | null }): boolean {
  return image.platform === 'nxos_epld';
}

/** Whether a campaign step applies to any of the devices. A server that does
 * not report the steps keeps every button. */
export function campaignSupportsStep(devices: { upgrade_steps?: string[] }[], step: string): boolean {
  if (!devices.some((d) => d.upgrade_steps)) return true;
  return devices.some((d) => !d.upgrade_steps || d.upgrade_steps.includes(step));
}

// The driver's own rule for the address the switch is told to copy from.
const IMAGE_SERVER_URL =
  /^tftp:\/\/(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:.]+\])(?:\/[A-Za-z0-9_][A-Za-z0-9._-]*)*\/?$/;

export function imageServerProblem(url: string): string {
  if (!url || IMAGE_SERVER_URL.test(url)) return '';
  return 'Enter a tftp:// address of a server and folder, for example tftp://192.0.2.20/';
}
