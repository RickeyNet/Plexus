import type { AdvisoryKind, DeviceLifecycleStatus, SoftwareAdvisoryPayload, SoftwareDevice } from '@/api/software';
import type { SoftwareEolEntryPayload, SoftwareEolStatus } from '@/api/softwareEol';
import { isValidDate } from '@/lib/circuits';
import { formatDays } from '@/lib/lifecycle';
import { severityRank, type Tone } from '@/lib/severity';

export function severityLabel(severity: string | null | undefined): string {
  const s = (severity ?? '').toLowerCase();
  if (!s) return '';
  return s === 'info' ? 'Info' : s.charAt(0).toUpperCase() + s.slice(1);
}

export function sourceLabel(source: string | null | undefined): string {
  switch ((source ?? '').toLowerCase()) {
    case 'inventory':
      return 'Inventory';
    case 'meraki':
      return 'Meraki';
    case 'cato':
      return 'Cato';
    case 'fmc':
      return 'Cisco FMC';
    case 'panorama':
      return 'Palo Alto Panorama';
    case 'appgate':
      return 'Appgate SDP';
    case 'opnsense':
      return 'OPNsense';
    case 'vsphere':
      return 'VMware vSphere';
    case 'bigip':
      return 'F5 BIG-IP';
    case 'cisco_sdwan':
      return 'Cisco Catalyst SD-WAN';
    case 'cisco_aci':
      return 'Cisco ACI';
    case 'hyperv':
      return 'Microsoft Hyper-V';
    case 'manual':
      return 'Manual';
    case 'import':
      return 'Imported';
    case 'cisco-psirt':
      return 'Cisco PSIRT';
    case 'cisco-psirt-apic':
      return 'Cisco PSIRT (APIC)';
    case 'cisco-psirt-meraki':
      return 'Cisco PSIRT (Meraki)';
    case 'firmware':
      return 'Meraki firmware status';
    case 'hardware':
      return 'Meraki hardware end of life';
    case 'github-ghsa':
      return 'GitHub advisories';
    case 'probe':
      return 'Application probe';
    case 'lifecycle':
      return 'End of life';
    default:
      return source ?? '';
  }
}

// ── CVE enrichment (NVD / CISA KEV) ─────────────────────────────────────────

interface KevFields {
  known_exploited?: boolean;
  kev_date_added?: string;
  kev_due_date?: string;
  kev_ransomware?: string;
}

/** Tooltip of the "Known exploited" marker; '' when the item is not known exploited. */
export function knownExploitedTitle(item: KevFields | null | undefined): string {
  if (!item?.known_exploited) return '';
  const parts = ['In the CISA Known Exploited Vulnerabilities catalogue'];
  if (item.kev_date_added) parts.push(`added ${item.kev_date_added}`);
  if (item.kev_due_date) parts.push(`remediation due ${item.kev_due_date}`);
  let text = parts.join(', ');
  if ((item.kev_ransomware ?? '').toLowerCase() === 'known') text += '; known to be used in ransomware campaigns';
  return `${text}.`;
}

/** Where an advisory's severity comes from, for its tooltip. */
export function severitySourceLabel(source: string | null | undefined, cvssSource?: string | null): string {
  switch ((source ?? '').toLowerCase()) {
    case 'admin':
      return 'Severity set by an administrator';
    case 'vendor':
      return "The vendor's severity rating";
    case 'enriched':
      return cvssSource === 'nvd'
        ? 'Severity from the NVD CVSS score and the CISA KEV catalogue'
        : 'Severity from the CVSS score and the CISA KEV catalogue';
    default:
      return 'Default severity (not set by a vendor, a CVSS score or an administrator)';
  }
}

/** The last enrichment run in one line: `completed: 12 CVE(s): …`; '' before the first run. */
export function cveRunSummary(status: string | null | undefined, message: string | null | undefined): string {
  if (!status) return '';
  return message ? `${status}: ${message}` : status;
}

// ── Field notices and Cisco bug IDs ─────────────────────────────────────────

/** Whether a catalogue entry or an alert is about a Cisco field notice. */
export function isFieldNotice(item: { kind?: string | null } | null | undefined): boolean {
  return item?.kind === 'field-notice';
}

/** The kind of a catalogue entry in words: `Field notice` or `Security advisory`. */
export function advisoryKindLabel(kind: string | null | undefined): string {
  return kind === 'field-notice' ? 'Field notice' : 'Security advisory';
}

export type AdvisoryKindFilter = 'all' | AdvisoryKind;

/** The choices of the advisories card's kind filter. */
export const ADVISORY_KIND_FILTERS: readonly { key: AdvisoryKindFilter; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'advisory', label: 'Security advisories' },
  { key: 'field-notice', label: 'Field notices' },
];

/** Whether an entry passes the kind filter ('all' = every entry). */
export function matchesAdvisoryKind(item: { kind?: string | null }, filter: AdvisoryKindFilter): boolean {
  if (filter === 'all') return true;
  return (isFieldNotice(item) ? 'field-notice' : 'advisory') === filter;
}

/**
 * The kind an import entry names: `field-notice` (also `field_notice`,
 * `Field Notice`, `fn`), `advisory` when it names none; null when it names
 * something else.
 */
export function parseAdvisoryKind(value: unknown): AdvisoryKind | null {
  const s = String(value ?? '').trim().toLowerCase().replace(/[\s_]+/g, '-');
  if (!s || s === 'advisory' || s === 'security-advisory') return 'advisory';
  if (s === 'field-notice' || s === 'fieldnotice' || s === 'fn') return 'field-notice';
  return null;
}

// The rule the server applies: CSC, two letters, five digits (case ignored).
const BUG_ID_RE = /^CSC([a-z]{2})(\d{5})$/i;

/** A Cisco bug ID in Cisco's form (`CSCwf67316`), or '' when the value is not one. */
export function normalizeBugId(value: string): string {
  const m = BUG_ID_RE.exec(value.trim());
  return m ? `CSC${m[1].toLowerCase()}${m[2]}` : '';
}

/** The bug's page in the Cisco Bug Search Tool. */
export function bugSearchUrl(id: string): string {
  return `https://bst.cloudapps.cisco.com/bugsearch/bug/${encodeURIComponent(id.trim())}`;
}

export interface ParsedBugIds {
  /** The bug IDs in Cisco's form, de-duplicated, in the order typed. */
  ids: string[];
  /** The values that are not bug IDs, as typed. */
  invalid: string[];
}

/** Bug IDs typed as a list: comma, semicolon, space or newline separated. */
export function parseBugIds(text: string): ParsedBugIds {
  const ids: string[] = [];
  const invalid: string[] = [];
  for (const value of text.split(/[\s,;]+/)) {
    if (!value) continue;
    const id = normalizeBugId(value);
    if (!id) {
      if (!invalid.includes(value)) invalid.push(value);
    } else if (!ids.includes(id)) {
      ids.push(id);
    }
  }
  return { ids, invalid };
}

/** The form error for values that are not bug IDs; '' when there are none. */
export function bugIdsError(invalid: readonly string[]): string {
  if (invalid.length === 0) return '';
  const what = invalid.length === 1 ? 'Not a Cisco bug ID' : 'Not Cisco bug IDs';
  return `${what}: ${invalid.join(', ')}. A bug ID is CSC, two letters and five digits, such as CSCwf67316.`;
}

/**
 * The first `max` IDs (bug IDs, CVEs) of a row, and the rest (shown as
 * `+N`). The ones the page's search names come first, so a match is never
 * among the rest while another ID is shown.
 */
export function idsToShow(
  ids: readonly string[] | null | undefined,
  max: number,
  search = '',
): { shown: string[]; rest: string[] } {
  const needle = search.trim().toLowerCase();
  const all = ids ?? [];
  const found = needle ? all.filter((id) => id.toLowerCase().includes(needle)) : [];
  const list = [...found, ...all.filter((id) => !found.includes(id))];
  return { shown: list.slice(0, max), rest: list.slice(max) };
}

/** The CVEs a row lists: all but the one that is the entry's own ID. */
export function listedCves(item: { advisory_id: string; cves?: readonly string[] | null }): string[] {
  const own = item.advisory_id.toLowerCase();
  return (item.cves ?? []).filter((cve) => cve.toLowerCase() !== own);
}

/** An entry's affected versions in a row: the first `max`, then `+N`; `*` alone reads "every version". */
export function affectedVersionsText(versions: readonly string[], max: number): string {
  if (versions.includes('*')) return 'every version';
  const more = versions.length - max;
  return `${versions.slice(0, max).join(', ')}${more > 0 ? ` +${more}` : ''}`;
}

/** The line under the advisories card heading while a search is active. */
export function searchMatchText(matched: number, total: number | null | undefined): string {
  if (total == null) return `${matched} ${matched === 1 ? 'entry matches' : 'entries match'} the search`;
  return `${matched} of ${total} ${total === 1 ? 'entry' : 'entries'} ${matched === 1 ? 'matches' : 'match'} the search`;
}

/** The advisories card's text when it lists nothing. */
export function advisoriesEmptyText(opts: { searching: boolean; filter: AdvisoryKindFilter; anyListed: boolean }): string {
  if (opts.anyListed) {
    return opts.filter === 'field-notice'
      ? 'No field notice in this list.'
      : 'No security advisory in this list.';
  }
  if (opts.searching) return 'No advisory or field notice matches the search.';
  return 'No advisories or field notices yet. Add one, import a list, or sync Cisco PSIRT; field notices are added by hand or imported.';
}

/** One version specification per line or comma; blank entries dropped. */
export function parseVersionList(text: string): string[] {
  return text
    .split(/[\n;]+/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export interface ParsedImport {
  advisories: SoftwareAdvisoryPayload[];
  error: string;
}

function asStringList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map((v) => String(v).trim()).filter(Boolean);
  if (typeof value === 'string') return parseVersionList(value.replace(/,/g, '\n'));
  return [];
}

/**
 * Parse the JSON pasted into the import dialog: either a list of advisories
 * or `{ "advisories": [...] }`. Each entry needs an `advisory_id` and at least
 * one affected version; everything else is optional. `kind` is `advisory`
 * (the default) or `field-notice`; `bug_ids` are checked as the server does.
 */
export function parseAdvisoryImport(text: string): ParsedImport {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { advisories: [], error: 'Not valid JSON.' };
  }
  const list = Array.isArray(parsed)
    ? parsed
    : parsed && typeof parsed === 'object' && Array.isArray((parsed as { advisories?: unknown }).advisories)
      ? ((parsed as { advisories: unknown[] }).advisories)
      : null;
  if (!list) return { advisories: [], error: 'Expected a JSON list of advisories or {"advisories": [...]}.' };
  const advisories: SoftwareAdvisoryPayload[] = [];
  for (let i = 0; i < list.length; i += 1) {
    const raw = list[i];
    if (!raw || typeof raw !== 'object') return { advisories: [], error: `Entry ${i + 1} is not an object.` };
    const item = raw as Record<string, unknown>;
    const advisory_id = String(item.advisory_id ?? item.id ?? '').trim();
    if (!advisory_id) return { advisories: [], error: `Entry ${i + 1} has no advisory_id.` };
    const affected_versions = asStringList(item.affected_versions ?? item.affected);
    if (affected_versions.length === 0) {
      return { advisories: [], error: `Entry ${i + 1} (${advisory_id}) has no affected_versions.` };
    }
    const kind = parseAdvisoryKind(item.kind);
    if (!kind) {
      return {
        advisories: [],
        error: `Entry ${i + 1} (${advisory_id}) has kind "${String(item.kind)}"; use advisory or field-notice.`,
      };
    }
    const bugs = parseBugIds(asStringList(item.bug_ids ?? item.bugs).join('\n'));
    if (bugs.invalid.length > 0) {
      return { advisories: [], error: `Entry ${i + 1} (${advisory_id}): ${bugIdsError(bugs.invalid)}` };
    }
    const cvss = item.cvss == null || item.cvss === '' ? null : Number(item.cvss);
    const severity = String(item.severity ?? '').trim().toLowerCase();
    advisories.push({
      advisory_id,
      kind,
      title: String(item.title ?? '').trim(),
      // No severity: the server marks it a default one that CVE enrichment may set.
      ...(severity ? { severity } : {}),
      cvss: cvss != null && Number.isFinite(cvss) ? cvss : null,
      platform: String(item.platform ?? '').trim().toLowerCase(),
      product_match: String(item.product_match ?? '').trim(),
      affected_versions,
      fixed_versions: asStringList(item.fixed_versions ?? item.fixed),
      cves: asStringList(item.cves),
      bug_ids: bugs.ids,
      url: String(item.url ?? '').trim(),
      published: String(item.published ?? '').trim(),
      summary: String(item.summary ?? '').trim(),
      enabled: item.enabled == null ? true : Boolean(item.enabled),
    });
  }
  if (advisories.length === 0) return { advisories: [], error: 'The list is empty.' };
  return { advisories, error: '' };
}

/** Width (0-100) of a version's bar relative to the platform's biggest version. */
export function barWidth(count: number, max: number): number {
  if (max <= 0 || count <= 0) return 0;
  return Math.max(4, Math.round((count / max) * 100));
}

/** Keep the Alerts button, its accessible name and its tooltip in the same order. */
export function deviceAlertSummary(device: SoftwareDevice) {
  const counts = Object.entries(device.alerts_by_severity ?? {})
    .filter(([, n]) => n > 0)
    .sort(([a], [b]) => severityRank(a) - severityRank(b));
  const parts = counts.map(([severity, n]) => ({ severity, text: `${n} ${severity}` }));
  const count = device.alert_count ?? counts.reduce((sum, [, n]) => sum + n, 0);
  const prefix = `Show advisories for ${device.name}: `;
  if (!count) return { parts, label: `${prefix}no open alerts` };
  const total = `${count} open alert${count === 1 ? '' : 's'}`;
  const breakdown = parts.length ? ` (${parts.map((part) => part.text).join(', ')})` : '';
  const label = `${prefix}${total}${breakdown}, ${device.unacknowledged_alerts ?? 0} unacknowledged`;
  // Older servers only give the total and the worst severity, not how many are that severe.
  if (!parts.length) parts.push({ severity: '', text: total });
  return { parts, label };
}

export type SoftwareTab = 'versions' | 'upgrades' | 'lifecycle';

// ── Software end of life (release series; not the hardware lifecycle) ──────

/** The chip of a device's series status: `End of life since 2026-01-01 (estimate)`, `Ends in 23 days`; '' when unknown. */
export function softwareEolChip(status: SoftwareEolStatus | null | undefined): string {
  if (!status) return '';
  const estimate = status.estimate ? ' (estimate)' : '';
  switch (status.status) {
    case 'end_of_life':
      if (status.source === 'reported') {
        return status.successor ? `End of life (${status.successor} available)` : 'End of life (newer series available)';
      }
      return `End of life since ${status.date ?? '?'}${estimate}`;
    case 'ending':
      return `Ends ${formatDays(status.days)}${estimate}`;
    case 'supported':
      return `Supported until ${status.date ?? '?'}${estimate}`;
    default:
      return '';
  }
}

export function softwareEolTone(status: SoftwareEolStatus | null | undefined): Tone {
  switch (status?.status) {
    case 'end_of_life':
      return 'danger';
    case 'ending':
      return 'warning';
    case 'supported':
      return 'success';
    default:
      return 'neutral';
  }
}

/** The combined series and hardware statuses, in severity order. */
export const SOFTWARE_EOL_FILTERS: readonly { value: DeviceLifecycleStatus; label: string }[] = [
  { value: 'end_of_life', label: 'Ended' },
  { value: 'ending', label: 'Ending soon' },
  { value: 'end_of_sale', label: 'End of sale' },
  { value: 'supported', label: 'Supported' },
  { value: 'unknown', label: 'Unknown' },
];

/** Older servers supplied only the series status and its counts. */
export function matchesSoftwareEolFilter(
  device: Pick<SoftwareDevice, 'lifecycle_status' | 'lifecycle'>,
  filter: string,
): boolean {
  return !filter || (device.lifecycle_status ?? device.lifecycle?.status ?? 'unknown') === filter;
}

export interface SoftwareEolEntryErrors {
  platform?: string;
  series?: string;
  eol_date?: string;
  release_date?: string;
  url?: string;
}

/** The checks the server makes on an end-of-life entry, for the form (empty when valid). */
export function validateSoftwareEolEntry(input: SoftwareEolEntryPayload): SoftwareEolEntryErrors {
  const errors: SoftwareEolEntryErrors = {};
  if (!input.platform) errors.platform = 'Choose a platform.';
  const series = input.series.trim();
  if (!series) errors.series = 'A series is required, such as 25.1 or 17.9.';
  else if (!/^\d[A-Za-z0-9._()-]*$/.test(series)) errors.series = 'A series is a version such as 25.1 or 17.9.';
  if (!input.eol_date.trim()) errors.eol_date = 'The end-of-life date is required.';
  else if (!isValidDate(input.eol_date)) errors.eol_date = 'Use a real date as YYYY-MM-DD.';
  const release = (input.release_date ?? '').trim();
  if (release && !isValidDate(release)) errors.release_date = 'Use a real date as YYYY-MM-DD.';
  else if (release && !errors.eol_date && release > input.eol_date.trim()) {
    errors.release_date = 'The release date must not be after the end of life.';
  }
  const url = (input.url ?? '').trim();
  if (url && !/^https?:\/\//i.test(url)) errors.url = 'The URL must start with http:// or https://.';
  return errors;
}

// ── Meraki advisories and firmware status ───────────────────────────────────

export const MERAKI_PAGES_MIN = 1;
export const MERAKI_PAGES_MAX = 20;
export const MERAKI_PAGES_DEFAULT = 5;

interface MatchFields {
  source?: string;
  advisory_source?: string;
  affected_versions?: readonly string[];
  match_confidence?: string;
  match_note?: string;
}

/**
 * True when a Cisco product advisory states no affected version, so it matches every
 * device of its family. An alert carries the server's `match_confidence`; an
 * advisory row is judged by its source and a lone `*` version.
 */
export function isUnconfirmedMatch(item: MatchFields | null | undefined): boolean {
  if (!item) return false;
  if (item.match_confidence) return item.match_confidence === 'unconfirmed';
  const source = item.source ?? item.advisory_source;
  return (source === 'cisco-psirt-meraki' || source === 'cisco-psirt-apic') && (item.affected_versions ?? []).includes('*');
}

/** Tooltip of the "Unconfirmed" marker. */
export function unconfirmedTitle(item: MatchFields | null | undefined): string {
  return item?.match_note || 'Affected version not stated by Cisco: matched to every device of the family';
}

/** True for a generated firmware-status finding (behind stable, beta, upgrade scheduled). */
export function isFirmwareFinding(item: MatchFields | null | undefined): boolean {
  return (item?.source ?? item?.advisory_source) === 'firmware';
}

/** The Meraki page cap as a whole number in 1-20, or null when the text is not one. */
export function parseMerakiPages(text: string): number | null {
  const value = Number(text.trim());
  if (!text.trim() || !Number.isInteger(value)) return null;
  return value >= MERAKI_PAGES_MIN && value <= MERAKI_PAGES_MAX ? value : null;
}
