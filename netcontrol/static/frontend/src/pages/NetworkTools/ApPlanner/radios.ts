// Radio settings of the AP planner: the bands, the channels and widths each
// band allows, the editor's draft of a radio row and how it becomes the
// `radios` array the API takes, the "Meraki: ..." label, the editor's name
// field, the icon tooltip and the CSV export rows. Pure functions; the
// components import them.
import type { ApBand, ApPlacement, ApRadio } from '@/api/apPlanner';
import type { CsvCell } from '@/lib/csv';
import { statusLabel } from '@/lib/severity';

export const BANDS: readonly ApBand[] = ['2.4', '5', '6'];

export const BAND_LABELS: Record<ApBand, string> = { '2.4': '2.4 GHz', '5': '5 GHz', '6': '6 GHz' };

function range(from: number, to: number, step: number): number[] {
  const out: number[] = [];
  for (let ch = from; ch <= to; ch += step) out.push(ch);
  return out;
}

/** Channels a radio may use: 2.4 GHz 1-13 (14 allowed), the 5 GHz UNII channels, 6 GHz 1-233 step 4. */
export const VALID_CHANNELS: Record<ApBand, readonly number[]> = {
  '2.4': range(1, 14, 1),
  '5': [...range(36, 64, 4), ...range(100, 144, 4), ...range(149, 177, 4)],
  '6': range(1, 233, 4),
};

/** Channel widths (MHz) a band allows. */
export const VALID_WIDTHS: Record<ApBand, readonly number[]> = {
  '2.4': [20, 40],
  '5': [20, 40, 80, 160],
  '6': [20, 40, 80, 160],
};

export const POWER_MIN_DBM = 0;
export const POWER_MAX_DBM = 36;
export const NAME_MAX = 200;

export function isValidChannel(band: ApBand, channel: number): boolean {
  return VALID_CHANNELS[band].includes(channel);
}

/** The radio of `band` in `radios`, if any. */
export function radioFor(radios: readonly ApRadio[] | null | undefined, band: ApBand): ApRadio | undefined {
  return radios?.find((r) => r.band === band);
}

/** "ch 36 · 40 MHz · 14 dBm" (parts left out when unknown); "off" for a disabled radio. */
export function radioSummary(radio: ApRadio | undefined): string {
  if (!radio) return 'not set';
  if (!radio.enabled) return 'off';
  const parts = [
    radio.channel != null ? `ch ${radio.channel}` : 'ch auto',
    radio.width_mhz != null ? `${radio.width_mhz} MHz` : null,
    radio.power_dbm != null ? `${radio.power_dbm} dBm` : null,
  ];
  return parts.filter(Boolean).join(' · ');
}

/**
 * What an AP's icon says of its planned radio on `band`: the channel, or that
 * it is off. Neither for an automatic channel, or a radio not set.
 */
export function radioMark(radios: readonly ApRadio[] | null | undefined, band: ApBand): { channel: number | null; off: boolean } {
  const radio = radioFor(radios, band);
  return { channel: radio?.enabled ? radio.channel : null, off: radio?.enabled === false };
}

/** The editor's "Meraki: ..." note for a band: what the last read found, or that it never read it. */
export function observedLabel(ap: Pick<ApPlacement, 'observed' | 'observed_at'>, band: ApBand): string {
  const radio = radioFor(ap.observed, band);
  if (!ap.observed_at || !radio) return 'Meraki: not read';
  return `Meraki: ${radioSummary(radio)}`;
}

/** Whether the planned radio differs from the one Meraki reported (false when Meraki has not reported it). */
export function plannedDiffers(planned: ApRadio | undefined, observed: ApRadio | undefined): boolean {
  if (!observed) return false;
  const p = planned ?? { enabled: false, channel: null, width_mhz: null, power_dbm: null };
  if (p.enabled !== observed.enabled) return true;
  if (!p.enabled) return false;
  return p.channel !== observed.channel || p.width_mhz !== observed.width_mhz || p.power_dbm !== observed.power_dbm;
}

// ── Editor draft ────────────────────────────────────────────────────────────

/** One band row of the AP editor; the numbers stay text so a field can be cleared and retyped. */
export interface RadioDraft {
  band: ApBand;
  enabled: boolean;
  /** '' = automatic (no fixed channel). */
  channel: string;
  /** '' = not set. */
  width: string;
  /** '' = not set. */
  power: string;
}

function numText(value: number | null | undefined): string {
  return value == null ? '' : String(value);
}

/** The draft of `radio` (or an empty, disabled row for its band). */
export function radioDraft(band: ApBand, radio: ApRadio | undefined): RadioDraft {
  return {
    band,
    enabled: radio?.enabled ?? false,
    channel: numText(radio?.channel),
    width: numText(radio?.width_mhz),
    power: numText(radio?.power_dbm),
  };
}

/** One draft row per band, in band order, from an AP's planned radios. */
export function radioDrafts(radios: readonly ApRadio[] | null | undefined): RadioDraft[] {
  return BANDS.map((band) => radioDraft(band, radioFor(radios, band)));
}

/** Field errors of a draft row, keyed `channel`, `width`, `power`; empty when it is valid. */
export function radioDraftErrors(draft: RadioDraft): Partial<Record<'channel' | 'width' | 'power', string>> {
  const errors: Partial<Record<'channel' | 'width' | 'power', string>> = {};
  if (draft.channel.trim()) {
    const ch = Number(draft.channel);
    if (!Number.isInteger(ch) || !isValidChannel(draft.band, ch)) {
      errors.channel = `Not a ${BAND_LABELS[draft.band]} channel.`;
    }
  }
  if (draft.width.trim()) {
    const w = Number(draft.width);
    if (!VALID_WIDTHS[draft.band].includes(w)) {
      errors.width = `${BAND_LABELS[draft.band]} allows ${VALID_WIDTHS[draft.band].join(', ')} MHz.`;
    }
  }
  if (draft.power.trim()) {
    const p = Number(draft.power);
    if (!Number.isFinite(p) || p < POWER_MIN_DBM || p > POWER_MAX_DBM) {
      errors.power = `Power is ${POWER_MIN_DBM} to ${POWER_MAX_DBM} dBm.`;
    }
  }
  return errors;
}

function textNumber(text: string): number | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  return Number.isFinite(n) ? n : null;
}

/** The radio a (valid) draft row stands for. */
export function draftToRadio(draft: RadioDraft): ApRadio {
  return {
    band: draft.band,
    enabled: draft.enabled,
    channel: textNumber(draft.channel),
    width_mhz: textNumber(draft.width),
    power_dbm: textNumber(draft.power),
  };
}

/** The full `radios` array a save sends: every band, in band order. */
export function draftsToRadios(drafts: readonly RadioDraft[]): ApRadio[] {
  return BANDS.map((band) => {
    const draft = drafts.find((d) => d.band === band);
    return draftToRadio(draft ?? radioDraft(band, undefined));
  });
}

/**
 * What a save sends of the editor's Name field: the name when the user changed
 * it (`typed`; null while they have not), or why it cannot be saved. An
 * unchanged name is left out: the form may be older than the last sync, and
 * sending it would put that older name back.
 */
export function nameChange(typed: string | null, current: string): { name?: string; error?: string } {
  const name = typed?.trim();
  if (name === undefined || name === current) return {};
  if (!name) return { error: 'The AP needs a name.' };
  if (name.length > NAME_MAX) return { error: `At most ${NAME_MAX} characters.` };
  return { name };
}

// ── Display ─────────────────────────────────────────────────────────────────

/** "Online", "Offline", ...; "Unknown" for a planned AP without a status. */
export function apStatusText(status: string | null | undefined): string {
  if (!status) return 'Unknown';
  const label = statusLabel(status);
  return label.charAt(0).toUpperCase() + label.slice(1);
}

/** The hover title of an AP icon: name (and Meraki's when it differs), serial, model, status, clients and the band's planned radio. */
export function apTooltip(ap: ApPlacement, band: ApBand): string {
  const lines = [
    ap.name,
    ...(ap.name_state === 'same' ? [] : [`Meraki name: ${ap.vendor_name}`]),
    `Serial: ${ap.serial || '-'}`,
    `Model: ${ap.model || '-'}`,
    `Status: ${apStatusText(ap.status)}`,
    `Clients: ${ap.clients ?? '-'}`,
    `${BAND_LABELS[band]}: ${radioSummary(radioFor(ap.radios, band))}`,
  ];
  if (ap.needs_review) lines.push('New from Meraki: check its location');
  if (ap.locked) lines.push('Position locked (moved by hand)');
  return lines.join('\n');
}

const POSITION_SOURCE_LABELS: Record<string, string> = {
  vendor: 'Meraki floor plan',
  gps: 'Meraki location (GPS)',
  manual: 'Placed by hand',
};

export function positionSourceLabel(ap: Pick<ApPlacement, 'position_source' | 'x_pct'>): string {
  if (ap.x_pct == null) return 'Not placed';
  return (ap.position_source && POSITION_SOURCE_LABELS[ap.position_source]) || '-';
}

// ── CSV export ──────────────────────────────────────────────────────────────

function pct(value: number | null): number | null {
  return value == null ? null : Math.round(value * 1000) / 10;
}

/** Header and one row per AP for the floor's CSV export. */
export function apCsvRows(aps: readonly ApPlacement[]): CsvCell[][] {
  const header: CsvCell[] = ['name', 'serial', 'model', 'status', 'x %', 'y %', 'position source'];
  for (const band of BANDS) {
    header.push(
      `${band} GHz planned enabled`,
      `${band} GHz planned channel`,
      `${band} GHz planned width MHz`,
      `${band} GHz planned power dBm`,
      `${band} GHz Meraki channel`,
      `${band} GHz Meraki width MHz`,
      `${band} GHz Meraki power dBm`,
    );
  }
  const rows = aps.map((ap) => {
    const row: CsvCell[] = [
      ap.name,
      ap.serial ?? '',
      ap.model,
      ap.status,
      pct(ap.x_pct),
      pct(ap.y_pct),
      ap.x_pct == null ? '' : (ap.position_source ?? ''),
    ];
    for (const band of BANDS) {
      const planned = radioFor(ap.radios, band);
      const observed = radioFor(ap.observed, band);
      row.push(
        planned ? planned.enabled : null,
        planned?.channel ?? null,
        planned?.width_mhz ?? null,
        planned?.power_dbm ?? null,
        observed?.channel ?? null,
        observed?.width_mhz ?? null,
        observed?.power_dbm ?? null,
      );
    }
    return row;
  });
  return [header, ...rows];
}
