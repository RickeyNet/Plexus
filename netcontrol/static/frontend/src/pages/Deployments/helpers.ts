import type { Deployment, DeploymentCheckpoint, DeploymentStatus } from '@/api/deployments';
import type { ConfirmOptions } from '@/components/DialogProvider-context';
import { parseJsonObject } from '@/lib/json';

export function commandCount(commands: string | null | undefined): number {
  if (!commands) return 0;
  return commands.split('\n').filter((l) => l.trim()).length;
}

export function filterDeployments(
  items: Deployment[],
  { query, status }: { query: string; status: string },
): Deployment[] {
  const q = query.trim().toLowerCase();
  return items.filter((d) => {
    if (status && d.status !== status) return false;
    if (!q) return true;
    return (
      (d.name || '').toLowerCase().includes(q) ||
      (d.group_name || '').toLowerCase().includes(q) ||
      (d.description || '').toLowerCase().includes(q)
    );
  });
}

export function canExecute(status: DeploymentStatus | string): boolean {
  return status === 'planning' || status === 'failed';
}

export function isApprovalBlocking(
  d: Pick<Deployment, 'requires_approval' | 'approval_status'>,
): boolean {
  return !!d.requires_approval && d.approval_status !== 'approved';
}

export function canRollback(status: DeploymentStatus | string): boolean {
  return (
    status === 'completed' ||
    status === 'failed' ||
    status === 'verified' ||
    status === 'verification_failed'
  );
}

export function canDelete(status: DeploymentStatus | string): boolean {
  return ['planning', 'completed', 'failed', 'rolled-back'].includes(status);
}

/** Confirmation shown before executing a deployment, from the list or the detail view. */
export function executeConfirmOptions(name: string): ConfirmOptions {
  return {
    title: 'Execute deployment',
    message: `Execute deployment "${name}"? Pre-deployment snapshots will be captured before pushing config changes.`,
    confirmLabel: 'Execute',
    confirmVariant: 'primary',
  };
}

/** Confirmation shown before rolling back a deployment, from the list or the detail view. */
export function rollbackConfirmOptions(name: string): ConfirmOptions {
  return {
    title: 'Roll back deployment',
    message: `Roll back deployment "${name}"? Pre-deployment config snapshots will be restored to all hosts.`,
    confirmLabel: 'Roll back',
  };
}

/** The deployment a link opens (`?deployment=<id>`), or null. */
export function deploymentIdFromSearch(search: string): number | null {
  const raw = new URLSearchParams(search).get('deployment');
  if (!raw || !/^\d+$/.test(raw)) return null;
  const id = Number(raw);
  return id > 0 ? id : null;
}

/** The row actions of the deployment list; a row runs one at a time. */
export type DeploymentRowAction = 'execute' | 'rollback' | 'delete';

const ROW_ACTIONS: readonly DeploymentRowAction[] = ['execute', 'rollback', 'delete'];

/** The pending-key of one action on one row. */
export function rowActionKey(action: DeploymentRowAction, id: number): string {
  return `${action}:${id}`;
}

/** The action in flight on row `id`, or null when the row is idle. */
export function pendingRowAction(
  id: number,
  isPending: (key: string) => boolean,
): DeploymentRowAction | null {
  return ROW_ACTIONS.find((a) => isPending(rowActionKey(a, id))) ?? null;
}

/**
 * A verification metric to one decimal, or `fallback`. Checkpoint results are
 * free-form JSON, so a value can arrive as a numeric string or as junk.
 */
export function formatMetricValue(value: unknown, fallback: string, signed = false): string {
  const n =
    typeof value === 'number'
      ? value
      : typeof value === 'string' && value.trim()
        ? Number(value)
        : NaN;
  if (!Number.isFinite(n)) return fallback;
  const text = n.toFixed(1);
  return signed && n >= 0 ? `+${text}` : text;
}

export interface VerificationMetricRow {
  host: string;
  metric: string;
  pre: string;
  post: string;
  delta: string;
  concern: boolean;
}

/** One row per metric of each `metric_health` checkpoint; unreadable results are skipped. */
export function verificationMetricRows(checks: DeploymentCheckpoint[]): VerificationMetricRow[] {
  const rows: VerificationMetricRow[] = [];
  for (const cp of checks) {
    if (cp.check_type !== 'metric_health') continue;
    const { details } = parseJsonObject<{ details?: unknown }>(cp.result);
    if (!Array.isArray(details)) continue;
    for (const m of details as Array<Record<string, unknown> | null>) {
      if (!m || typeof m !== 'object') continue;
      rows.push({
        host: cp.hostname || cp.ip_address || '-',
        metric: String(m.metric ?? ''),
        pre: formatMetricValue(m.pre, 'N/A'),
        post: formatMetricValue(m.post, 'N/A'),
        delta: formatMetricValue(m.delta, '-', true),
        concern: !!m.concern,
      });
    }
  }
  return rows;
}
