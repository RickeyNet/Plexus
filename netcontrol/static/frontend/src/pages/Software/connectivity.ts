// Helpers of the feed connectivity check dialog (ConnectivityModal.tsx).

import type {
  ConnectivityReport,
  ConnectivityStage,
  ConnectivityStatus,
  ConnectivityTraceResult,
} from '@/api/software';
import { parseIpNetwork } from '@/lib/ipNetwork';
import type { Tone } from '@/lib/severity';
import { asUserText } from '@/lib/sourceUser';

/** The badge tone of a stage or source status. */
export function connectivityTone(status: ConnectivityStatus | string): Tone {
  switch (status) {
    case 'ok':
      return 'success';
    case 'warn':
      return 'warning';
    case 'fail':
      return 'danger';
    default:
      return 'neutral';
  }
}

export function connectivityStatusLabel(status: ConnectivityStatus | string): string {
  switch (status) {
    case 'ok':
      return 'OK';
    case 'warn':
      return 'Warning';
    case 'fail':
      return 'Failed';
    case 'skipped':
      return 'Skipped';
    default:
      return status;
  }
}

/** A failed or warned stage shows its message and hint without a click. */
export function stageNeedsAttention(stage: Pick<ConnectivityStage, 'status'>): boolean {
  return stage.status === 'fail' || stage.status === 'warn';
}

/** The stages to spell out under a source: those that need attention, and the path trace when it ran. */
export function stagesToShow(stages: ConnectivityStage[]): ConnectivityStage[] {
  return stages.filter((s) => stageNeedsAttention(s) || (s.key === 'path' && !!s.trace?.results.length));
}

const VERDICT_LABELS: Record<string, string> = {
  allowed: 'Allowed',
  blocked: 'Blocked',
  unreachable: 'No path',
  partial: 'Allowed in part',
  unknown: 'Unknown',
};

export function traceVerdictLabel(result: Pick<ConnectivityTraceResult, 'verdict' | 'internet'>): string {
  if (result.verdict === 'allowed' && result.internet) return 'Reaches the internet';
  return VERDICT_LABELS[result.verdict] ?? result.verdict;
}

export function traceVerdictTone(verdict: string): Tone {
  if (verdict === 'allowed') return 'success';
  if (verdict === 'blocked' || verdict === 'unreachable') return 'danger';
  return 'warning';
}

/** The request hops on one line: "HQ MX (VLAN 10 → wan1) → Internet". */
export function traceHopsText(result: Pick<ConnectivityTraceResult, 'hops'>): string {
  return result.hops
    .map((hop) => {
      const ports = [hop.in, hop.out].filter(Boolean).join(' → ');
      return ports ? `${hop.label} (${ports})` : hop.label;
    })
    .join(' → ');
}

/** Why the source address cannot be sent, or null: empty (no trace) or one IP address. */
export function sourceAddressError(text: string): string | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const parsed = parseIpNetwork(trimmed);
  if (!parsed || trimmed.includes('/')) return 'Enter one IPv4 or IPv6 address, or leave it empty.';
  return null;
}

/** Where a report's traces were from: " from 192.0.2.10 as user svc-plexus@example.com", or why there were none. */
export function checkedFromText(report: Pick<ConnectivityReport, 'source_address' | 'source_user'>): string {
  if (!report.source_address) return ' (no source address: path traces skipped)';
  return ` from ${report.source_address}${asUserText(report.source_user)}`;
}
