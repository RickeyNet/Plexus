/**
 * Display rules of the QoS part of an interface's detail (device page, Interfaces): the classes grouped per
 * interface and direction in policy tree order, their badge, and the text
 * of their rates.
 */
import type { HostQos, QosClass, QosClassHistory, QosSeriesMetric } from '@/api/qos';
import { formatBpsValue } from '@/lib/chartFormat';
import { formatBackendDateTime } from '@/lib/datetime';
import type { TimeSeries } from '@/lib/echart';

export interface QosGroup {
  key: string;
  interface: string;
  direction: string;
  /** The top policy map of the attachment. */
  policy: string;
  /** Classes in tree order: a nested policy's classes follow their parent class. */
  rows: { cls: QosClass; depth: number }[];
}

/** The classes per interface and direction, nested ones under their parent class. */
export function groupClasses(classes: QosClass[]): QosGroup[] {
  const groups = new Map<string, QosGroup>();
  for (const cls of classes) {
    const key = `${cls.interface}\u0000${cls.direction}`;
    let group = groups.get(key);
    if (!group) {
      group = { key, interface: cls.interface, direction: cls.direction, policy: '', rows: [] };
      groups.set(key, group);
    }
    if (!cls.parent && !group.policy) group.policy = cls.policy;
  }
  for (const group of groups.values()) {
    const members = classes.filter((c) => `${c.interface}\u0000${c.direction}` === group.key);
    const childrenOf = new Map<string, QosClass[]>();
    for (const c of members) {
      if (!c.parent) continue;
      const list = childrenOf.get(c.parent) ?? [];
      list.push(c);
      childrenOf.set(c.parent, list);
    }
    const placed = new Set<QosClass>();
    const add = (cls: QosClass, depth: number) => {
      if (placed.has(cls)) return;
      placed.add(cls);
      group.rows.push({ cls, depth });
      for (const child of childrenOf.get(`${cls.policy}/${cls.class}`) ?? []) add(child, depth + 1);
    };
    for (const c of members) if (!c.parent) add(c, 0);
    // A nested class whose parent is not listed (left out by the class cap).
    for (const c of members) add(c, 1);
    if (!group.policy) group.policy = members[0]?.parent_policy || members[0]?.policy || '';
  }
  return [...groups.values()];
}

export interface QosBadge {
  label: string;
  tone: 'badge-success' | 'badge-danger' | 'badge-warning' | 'badge-info' | '';
}

export function classBadge(cls: QosClass): QosBadge {
  if (cls.alerting) return { label: cls.priority ? 'Priority drops' : 'Dropping', tone: 'badge-danger' };
  if (cls.drop_bps == null) return { label: 'No rate yet', tone: '' };
  if (cls.drop_bps > 0) return cls.watched ? { label: 'Drops', tone: 'badge-warning' } : { label: 'Drops (not alerted)', tone: 'badge-info' };
  return { label: 'OK', tone: 'badge-success' };
}

export function rateText(bps: number | null | undefined): string {
  return bps == null ? '-' : formatBpsValue(bps);
}

export function pctText(pct: number | null | undefined): string {
  if (pct == null) return '-';
  if (pct === 0) return '0%';
  return pct < 0.1 ? '<0.1%' : `${pct < 10 ? pct.toFixed(1) : Math.round(pct)}%`;
}

export function bytesText(bytes: number | null | undefined): string {
  if (bytes == null) return '-';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Why the tab shows no class, or "" when it has some. */
export function emptyReason(data: HostQos): string {
  if (!data.applies) return 'QoS class statistics are read on Cisco IOS and IOS XE devices only.';
  if (!data.enabled) return 'QoS monitoring is switched off under Settings > Monitoring.';
  if (!data.read_at) return 'No service policy read on this device yet. The read runs at most every '
    + `${Math.round(data.interval_seconds / 60)} minutes; a device with no service policy has nothing to show.`;
  if (!data.classes.length) return 'The last read found no class.';
  return '';
}

const SERIES_NAMES: Record<QosSeriesMetric, string> = {
  qos_class_offered_bps: 'Offered',
  qos_class_post_bps: 'Transmitted',
  qos_class_drop_bps: 'Dropped',
  qos_class_drop_pct: 'Drop %',
  qos_class_queue_depth_bytes: 'Queue depth',
};

/** The chart series of one class's history: the given metrics, empty ones left out. */
export function historySeries(history: QosClassHistory | undefined, metrics: QosSeriesMetric[]): TimeSeries[] {
  if (!history) return [];
  return metrics
    .map((metric) => ({
      name: SERIES_NAMES[metric],
      data: (history.series[metric] ?? []).map(([time, value]) => ({ time, value })),
    }))
    .filter((s) => s.data.length > 0);
}

/**
 * Why a class is among the top drops (monitoring-ux rule 2): what it dropped
 * against what it was offered, at which read, and whether that raised an
 * alert: "Dropped 1.2 Mbps, 3.4% of 35 Mbps offered, at the read of
 * <time>; dropping 3 reads in a row, alert open."
 */
export function qosDropReason(
  cls: Pick<QosClass, 'drop_bps' | 'drop_pct' | 'offered_bps' | 'streak' | 'alerting' | 'watched' | 'priority'>,
  readAt: string | null,
): string {
  const offered = cls.offered_bps != null ? ` of ${rateText(cls.offered_bps)} offered` : '';
  const pct = cls.drop_pct != null ? `, ${pctText(cls.drop_pct)}${offered}` : '';
  const when = readAt ? `, at the read of ${formatBackendDateTime(readAt)}` : '';
  const streak = cls.streak > 1 ? `dropping ${cls.streak} reads in a row, ` : '';
  const raised = cls.alerting
    ? `${streak}${cls.priority ? 'priority drop alert' : 'drop alert'} open`
    : cls.watched
      ? `${streak}no alert yet`
      : 'class-default, not alerted';
  return `Dropped ${rateText(cls.drop_bps)}${pct}${when}; ${raised}.`;
}
