import { downloadBlob } from '@/lib/csv';
import { parseFiniteNumber } from '@/lib/numberInput';

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null) return '-';
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}s`;
  if (s < 3600) {
    const m = Math.floor(s / 60);
    const rem = s % 60;
    return rem ? `${m}m ${rem}s` : `${m}m`;
  }
  if (s < 86400) {
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    return m ? `${h}h ${m}m` : `${h}h`;
  }
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  return h ? `${d}d ${h}h` : `${d}d`;
}

export function formatBps(bps: number | null | undefined): string {
  if (bps == null || bps === 0) return '0 bps';
  if (bps >= 1e9) return (bps / 1e9).toFixed(2) + ' Gbps';
  if (bps >= 1e6) return (bps / 1e6).toFixed(2) + ' Mbps';
  if (bps >= 1e3) return (bps / 1e3).toFixed(2) + ' Kbps';
  return bps.toFixed(0) + ' bps';
}

/** The note for a billing period whose samples begin after it does
 * (`partial_from`, UTC `YYYY-MM-DDTHH:MM:SS`); '' when the period is covered
 * from its start. */
export function partialPeriodNote(partialFrom: string | null | undefined): string {
  if (!partialFrom) return '';
  const at = partialFrom.replace('T', ' ').slice(0, 16);
  return `Samples for this interface begin at ${at} UTC, after the period starts. The figures cover the period from there.`;
}

/** The billing figures of the circuit form, as the inputs hold them. */
export interface CircuitAmountText {
  commit: string;
  burst: string;
  cost: string;
}

export type CircuitAmountErrors = Partial<Record<keyof CircuitAmountText, string>>;

/**
 * The commit rate, burst limit and cost of the circuit form as numbers, or a
 * message for each field that is not a number of 0 or more. A typo must not
 * be saved as 0: the figures are what the circuit is billed on.
 */
export function parseCircuitAmounts(text: CircuitAmountText):
  | { ok: true; values: { commit_rate_bps: number; burst_limit_bps: number; cost_per_mbps: number } }
  | { ok: false; errors: CircuitAmountErrors } {
  const commit = parseFiniteNumber(text.commit, 0);
  const burst = parseFiniteNumber(text.burst, 0);
  const cost = parseFiniteNumber(text.cost, 0);
  if (commit === null || burst === null || cost === null) {
    const errors: CircuitAmountErrors = {};
    if (commit === null) errors.commit = 'Enter a commit rate of 0 or more';
    if (burst === null) errors.burst = 'Enter a burst limit of 0 or more';
    if (cost === null) errors.cost = 'Enter a cost of 0 or more';
    return { ok: false, errors };
  }
  return { ok: true, values: { commit_rate_bps: commit, burst_limit_bps: burst, cost_per_mbps: cost } };
}

export type ReportType = 'availability' | 'compliance' | 'interface' | 'sla' | 'alert' | 'capacity' | 'network_documentation';

export const REPORT_TYPES: { value: ReportType; label: string }[] = [
  { value: 'availability', label: 'Availability' },
  { value: 'compliance', label: 'Compliance' },
  { value: 'interface', label: 'Interface Utilization' },
  { value: 'sla', label: 'SLA' },
  { value: 'alert', label: 'Alerts' },
  { value: 'capacity', label: 'Capacity' },
  { value: 'network_documentation', label: 'Network Documentation' },
];

/** Words in a report column key that keep a fixed spelling. */
const COLUMN_WORDS: Record<string, string> = {
  id: 'ID',
  ip: 'IP',
  ips: 'IPs',
  mac: 'MAC',
  cpu: 'CPU',
  os: 'OS',
  vlan: 'VLAN',
  vrf: 'VRF',
  bgp: 'BGP',
  ospf: 'OSPF',
  snmp: 'SNMP',
  sla: 'SLA',
  url: 'URL',
  bps: 'bps',
  ms: 'ms',
  pct: '%',
};

/** Column header for a report row key: `avg_cpu_pct` -> "Avg CPU %". */
export function columnLabel(key: string): string {
  const words = key.split(/[_\s]+/).filter(Boolean);
  if (!words.length) return key;
  const text = words.map((w) => COLUMN_WORDS[w.toLowerCase()] ?? w.toLowerCase()).join(' ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Display name of a report type; an unknown type is shown as words, missing as "-". */
export function reportTypeLabel(reportType: string | null | undefined): string {
  if (!reportType) return '-';
  return REPORT_TYPES.find((t) => t.value === reportType)?.label ?? columnLabel(reportType);
}

const ARTIFACT_TYPE_LABELS: Record<string, string> = {
  svg: 'SVG',
  pdf: 'PDF',
  csv: 'CSV',
  json: 'JSON',
  drawio: 'draw.io',
};

/** Display name of a stored artifact type (`drawio` -> "draw.io"). */
export function artifactTypeLabel(artifactType: string | null | undefined): string {
  if (!artifactType) return 'File';
  return ARTIFACT_TYPE_LABELS[artifactType.toLowerCase()] ?? artifactType.toUpperCase();
}

function extractFilename(disposition: string, fallback: string): string {
  const utf8 = disposition.match(/filename\*=UTF-8''([^;]+)/i);
  if (utf8 && utf8[1]) {
    try {
      return decodeURIComponent(utf8[1]).trim() || fallback;
    } catch {
      // fall through
    }
  }
  const basic = disposition.match(/filename="?([^";]+)"?/i);
  if (basic && basic[1]) return basic[1].trim() || fallback;
  return fallback;
}

export async function downloadReportExport(url: string, fallbackName = 'report.bin'): Promise<void> {
  // eslint-disable-next-line no-restricted-globals -- binary download: apiRequest parses JSON, this needs the raw blob
  const res = await fetch(url, {
    method: 'GET',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { Accept: '*/*' },
  });
  if (!res.ok) {
    let reason = `HTTP ${res.status}`;
    const ct = (res.headers.get('content-type') || '').toLowerCase();
    try {
      if (ct.includes('application/json')) {
        const data = await res.json();
        if (data?.detail) reason = String(data.detail);
      } else {
        const text = (await res.text()).trim();
        if (text) reason = text.slice(0, 180);
      }
    } catch {
      // ignore parse errors
    }
    throw new Error(reason);
  }
  const blob = await res.blob();
  if (!blob || blob.size <= 0) throw new Error('Received an empty file.');
  downloadBlob(extractFilename(res.headers.get('content-disposition') || '', fallbackName), blob);
}

/** Schedule words the scheduler reads as "never runs by itself". */
const SCHEDULE_OFF = new Set(['', 'off', 'none', 'disabled', 'manual']);

export function isScheduleOn(schedule: string | null | undefined): boolean {
  return !SCHEDULE_OFF.has((schedule ?? '').trim().toLowerCase());
}

export const SCHEDULE_PRESETS: { value: string; label: string }[] = [
  { value: '@hourly', label: 'Every hour' },
  { value: '@daily', label: 'Every day' },
  { value: '@weekly', label: 'Every week' },
  { value: '@monthly', label: 'Every month' },
];

/** Plain words for a schedule text (`@daily` -> "Every day", `6h` -> "Every 6h"). */
export function scheduleLabel(schedule: string | null | undefined): string {
  if (!isScheduleOn(schedule)) return 'Off';
  const raw = (schedule ?? '').trim();
  const preset = SCHEDULE_PRESETS.find((p) => p.value === raw.toLowerCase());
  if (preset) return preset.label;
  return `Every ${raw.replace(/^every\s+/i, '')}`;
}

/** The parameters of a saved report definition; {} when the text is not a JSON object. */
export function parseDefinitionParams(text: string | null | undefined): Record<string, unknown> {
  try {
    const parsed: unknown = JSON.parse(text || '{}');
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}
