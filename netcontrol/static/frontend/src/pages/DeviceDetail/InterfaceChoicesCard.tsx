import { useState } from 'react';

import { BusyButton } from '@/components/BusyButton';
import { Disclosure } from '@/components/Disclosure';
import { QueryError } from '@/components/QueryError';
import {
  useInterfaceChoices,
  useSetInterfaceChoice,
  type InterfaceChoice,
} from '@/api/monitoring';

import {
  choiceOf,
  choiceValue,
  monitoredText,
  parseBandwidth,
  typeLabel,
  type MonitoredChoice,
} from './interfaceChoices';

/**
 * Which interfaces of the device are monitored, and a bandwidth in and out
 * that replaces an interface's speed for utilization. Applies from the
 * device's next poll.
 */
export function InterfaceChoicesCard({ hostId, canWrite }: { hostId: number; canWrite: boolean }) {
  const query = useInterfaceChoices(hostId);
  const rows = query.data?.interfaces ?? [];
  const leftOut = rows.filter((r) => r.monitored === false).length;
  return (
    <Disclosure
      title="Polling choices"
      summary={
        query.data
          ? `${rows.length} interfaces${leftOut ? `, ${leftOut} left out` : ''}: monitored or not, bandwidth in and out`
          : 'Monitored or not, bandwidth in and out'
      }
    >
      {query.isError && !query.data && <QueryError what="the interface choices" query={query} />}
      {query.data && rows.length === 0 && (
        <p className="text-muted" style={{ margin: 0 }}>
          No interfaces yet: they are listed after the device's first poll.
        </p>
      )}
      {rows.length > 0 && (
        <div style={{ overflowX: 'auto' }}>
          <p className="text-muted" style={{ margin: '0 0 var(--space-2)', fontSize: '0.85rem' }}>
            An interface left out is not polled for traffic, errors, history or alerts. &quot;By rules&quot; follows the
            types and name pattern in Settings &gt; Monitoring. A bandwidth (Mbit/s) replaces the speed for utilization.
            Changes apply from the next poll.
          </p>
          <table className="data-table table-sm">
            <thead>
              <tr>
                <th>Name</th>
                <th>Type</th>
                <th>Now</th>
                <th>Monitored</th>
                <th>In (Mbit/s)</th>
                <th>Out (Mbit/s)</th>
                <th>
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <ChoiceRow
                  key={`${row.name}:${row.setting_monitored}:${row.in_bandwidth_mbps}:${row.out_bandwidth_mbps}`}
                  hostId={hostId}
                  row={row}
                  typeNames={query.data?.type_names}
                  canWrite={canWrite}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Disclosure>
  );
}

function ChoiceRow({
  hostId,
  row,
  typeNames,
  canWrite,
}: {
  hostId: number;
  row: InterfaceChoice;
  typeNames?: Record<string, string>;
  canWrite: boolean;
}) {
  const save = useSetInterfaceChoice();
  const [choice, setChoice] = useState<MonitoredChoice>(choiceOf(row.setting_monitored));
  const [inText, setInText] = useState(row.in_bandwidth_mbps != null ? String(row.in_bandwidth_mbps) : '');
  const [outText, setOutText] = useState(row.out_bandwidth_mbps != null ? String(row.out_bandwidth_mbps) : '');
  const inBw = parseBandwidth(inText);
  const outBw = parseBandwidth(outText);
  const invalid = inBw === undefined || outBw === undefined;
  const changed =
    choice !== choiceOf(row.setting_monitored) ||
    (inBw ?? null) !== (row.in_bandwidth_mbps ?? null) ||
    (outBw ?? null) !== (row.out_bandwidth_mbps ?? null);
  const label = row.name;
  return (
    <tr>
      <td>
        <strong>{row.name}</strong>
        {row.alias && <div className="text-muted" style={{ fontSize: '0.8rem' }}>{row.alias}</div>}
      </td>
      <td>{typeLabel(row.if_type, typeNames) || '—'}</td>
      <td>{monitoredText(row)}</td>
      <td>
        <select
          aria-label={`Monitored: ${label}`}
          value={choice}
          disabled={!canWrite}
          onChange={(e) => setChoice(e.target.value as MonitoredChoice)}
        >
          <option value="rules">By rules</option>
          <option value="always">Always</option>
          <option value="never">Never</option>
        </select>
      </td>
      <td>
        <input
          aria-label={`Bandwidth in, Mbit/s: ${label}`}
          inputMode="decimal"
          size={8}
          value={inText}
          disabled={!canWrite}
          aria-invalid={inBw === undefined || undefined}
          placeholder={row.speed_mbps ? String(row.speed_mbps) : ''}
          onChange={(e) => setInText(e.target.value)}
        />
      </td>
      <td>
        <input
          aria-label={`Bandwidth out, Mbit/s: ${label}`}
          inputMode="decimal"
          size={8}
          value={outText}
          disabled={!canWrite}
          aria-invalid={outBw === undefined || undefined}
          placeholder={row.speed_mbps ? String(row.speed_mbps) : ''}
          onChange={(e) => setOutText(e.target.value)}
        />
      </td>
      <td>
        {canWrite && (
          <BusyButton
            className="btn btn-sm"
            busy={save.isPending}
            busyLabel="Saving…"
            disabled={!changed || invalid}
            title={invalid ? 'A bandwidth must be a number of Mbit/s above 0' : undefined}
            onClick={() =>
              save.mutate({
                hostId,
                choice: {
                  if_name: row.name,
                  monitored: choiceValue(choice),
                  in_bandwidth_mbps: inBw ?? null,
                  out_bandwidth_mbps: outBw ?? null,
                },
              })
            }
          >
            Save {label}
          </BusyButton>
        )}
        {save.isError && (
          <div role="alert" className="text-danger" style={{ fontSize: '0.8rem' }}>
            Not saved: {save.error.message}
          </div>
        )}
      </td>
    </tr>
  );
}
