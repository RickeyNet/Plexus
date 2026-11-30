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

export type ReportType = 'availability' | 'compliance' | 'interface' | 'network_documentation';

export const REPORT_TYPES: { value: ReportType; label: string }[] = [
  { value: 'availability', label: 'Availability' },
  { value: 'compliance', label: 'Compliance' },
  { value: 'interface', label: 'Interface Utilization' },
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
  const filename = extractFilename(res.headers.get('content-disposition') || '', fallbackName);
  const blobUrl = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = blobUrl;
  a.download = filename;
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(blobUrl), 1500);
}
