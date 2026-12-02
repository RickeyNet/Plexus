import { useMemo, useState } from 'react';

import { type QosClass, useHostQos, useQosClassHistory } from '@/api/qos';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBpsValue } from '@/lib/chartFormat';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDateTime } from '@/lib/datetime';
import { TimeSeriesChart } from '@/lib/echart';
import type { TimeRangePreset } from '@/lib/timeRange-context';

import { bytesText, classBadge, emptyReason, groupClasses, historySeries, pctText, rateText } from './qos';

/**
 * The device page's QoS tab: the classes of every service policy per
 * interface and direction (nested policies under their parent class) with
 * their offered and drop rates, drop % and queue depth at the last read, and
 * the history of the class picked.
 */
export function QosTab({ hostId, range }: { hostId: number; range: TimeRangePreset }) {
  const qos = useHostQos(hostId);
  const [picked, setPicked] = useState<string | null>(null);
  const groups = useMemo(() => groupClasses(qos.data?.classes ?? []), [qos.data?.classes]);

  if (qos.isError && !qos.data) return <QueryError what="the QoS statistics of this device" query={qos} />;
  if (qos.isPending) return <LoadingState text="Loading QoS statistics…" />;
  const data = qos.data;
  const reason = emptyReason(data);
  if (reason) return <EmptyState compact message="No QoS classes" description={reason} />;
  const selected = data.classes.find((c) => c.labels === picked) ?? null;

  return (
    <div className="stack">
      <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
        Last read {formatBackendDateTime(data.read_at)}; read at most every {Math.round(data.interval_seconds / 60)}{' '}
        minutes. Rates are over the time since the read before. Select a class for its history.
      </div>
      {data.truncated > 0 && (
        <Callout tone="warning">
          {data.truncated} of {data.class_count} classes are past the per-device cap (Settings &gt; Monitoring) and
          are not read.
        </Callout>
      )}
      {groups.map((group) => (
        <section key={group.key} className="stack stack-sm" aria-label={`${group.interface} ${group.direction}`}>
          <h3>
            {group.interface} <span className="text-muted">{group.direction}</span>{' '}
            <span className="text-muted" style={{ fontWeight: 'normal' }}>
              policy {group.policy}
            </span>
          </h3>
          <DataTable compact aria-label={`QoS classes of ${group.interface} ${group.direction}`}>
            <thead>
              <tr>
                <th>Class</th>
                <th>State</th>
                <th>Offered</th>
                <th>Transmitted</th>
                <th>Dropped</th>
                <th>Drop %</th>
                <th>Queue depth</th>
                <th>Police exceeded / violated</th>
              </tr>
            </thead>
            <tbody>
              {group.rows.map(({ cls, depth }) => (
                <ClassRow
                  key={cls.labels}
                  cls={cls}
                  depth={depth}
                  selected={cls.labels === picked}
                  onSelect={() => setPicked(cls.labels === picked ? null : cls.labels)}
                />
              ))}
            </tbody>
          </DataTable>
        </section>
      ))}
      {selected && <ClassHistory hostId={hostId} cls={selected} range={range} />}
    </div>
  );
}

function ClassRow({
  cls,
  depth,
  selected,
  onSelect,
}: {
  cls: QosClass;
  depth: number;
  selected: boolean;
  onSelect: () => void;
}) {
  const badge = classBadge(cls);
  return (
    <tr
      {...clickableProps(onSelect, { role: null })}
      aria-expanded={selected}
      style={{ cursor: 'pointer', background: selected ? 'var(--bg-secondary)' : undefined }}
    >
      <td style={{ paddingLeft: `calc(var(--space-2) + ${depth} * var(--space-5))` }}>
        {cls.class}
        {depth > 0 && <span className="text-muted"> ({cls.policy})</span>}
        {cls.priority && (
          <span className="badge badge-info" style={{ marginLeft: 'var(--space-2)' }}>
            {cls.priority_queue ? 'Priority queue' : 'Priority'}
          </span>
        )}
      </td>
      <td>
        <span className={`badge ${badge.tone}`}>{badge.label}</span>
        {cls.streak > 0 && !cls.alerting && <span className="text-muted"> {cls.streak} read(s)</span>}
      </td>
      <td>{rateText(cls.offered_bps)}</td>
      <td>{rateText(cls.post_bps)}</td>
      <td>
        {rateText(cls.drop_bps)}
        {cls.nobuf_drop_pps ? <span className="text-muted"> ({cls.nobuf_drop_pps.toFixed(1)} no-buffer pps)</span> : null}
      </td>
      <td>{pctText(cls.drop_pct)}</td>
      <td>{bytesText(cls.queue_depth_bytes)}</td>
      <td>{cls.policed ? `${rateText(cls.police_exceeded_bps)} / ${rateText(cls.police_violated_bps)}` : '-'}</td>
    </tr>
  );
}

function ClassHistory({ hostId, cls, range }: { hostId: number; cls: QosClass; range: TimeRangePreset }) {
  const history = useQosClassHistory(hostId, cls, range);
  const rates = historySeries(history.data, ['qos_class_offered_bps', 'qos_class_post_bps', 'qos_class_drop_bps']);
  const pct = historySeries(history.data, ['qos_class_drop_pct']);
  const title = `${cls.interface} ${cls.direction}: ${cls.parent ? `${cls.parent} / ` : ''}${cls.policy} / ${cls.class}`;
  return (
    <section className="card stack stack-sm" aria-label={`History of ${title}`}>
      <h3>{title}</h3>
      {history.isError && !history.data ? (
        <QueryError what="the history of this class" query={history} />
      ) : history.isPending ? (
        <LoadingState text="Loading history…" />
      ) : rates.length === 0 ? (
        <EmptyState compact message="No samples in this range" description="A class has samples from its second read on." />
      ) : (
        <>
          <TimeSeriesChart series={rates} yAxisName="bps" valueFormatter={formatBpsValue} height={240} />
          {pct.length > 0 && <TimeSeriesChart series={pct} yAxisName="Drop %" unit="%" yMin={0} height={160} />}
        </>
      )}
    </section>
  );
}
