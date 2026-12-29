import { useState } from 'react';

import { BusyButton } from '@/components/BusyButton';
import { useSetInterfaceChoice, type InterfaceChoice } from '@/api/monitoring';

import { choiceOf, choiceValue, parseBandwidth, pendingText, type MonitoredChoice } from './interfaceChoices';

const CHOICE_LABELS: Record<MonitoredChoice, string> = { rules: 'By rules', always: 'Always', never: 'Never' };

/** "in 100 / out - Mbit/s"; '' when neither is set. */
function bandwidthText(row: InterfaceChoice): string {
  if (row.in_bandwidth_mbps == null && row.out_bandwidth_mbps == null) return '';
  return `in ${row.in_bandwidth_mbps ?? '-'} / out ${row.out_bandwidth_mbps ?? '-'} Mbit/s`;
}

const small = { fontSize: '0.8rem' };

/**
 * An interface's polling choice in its table row: monitored by the rules,
 * always or never, and behind "Bandwidth" the figures that replace its speed
 * for utilization. Mount with a key of the stored values, so a save or another
 * user's change replaces the draft.
 */
export function InterfacePollingCell({
  hostId,
  row,
  canWrite,
}: {
  hostId: number;
  row: InterfaceChoice;
  canWrite: boolean;
}) {
  const save = useSetInterfaceChoice();
  const [choice, setChoice] = useState<MonitoredChoice>(choiceOf(row.setting_monitored));
  const [inText, setInText] = useState(row.in_bandwidth_mbps != null ? String(row.in_bandwidth_mbps) : '');
  const [outText, setOutText] = useState(row.out_bandwidth_mbps != null ? String(row.out_bandwidth_mbps) : '');
  const [open, setOpen] = useState(false);
  const inBw = parseBandwidth(inText);
  const outBw = parseBandwidth(outText);
  const invalid = inBw === undefined || outBw === undefined;
  const changed =
    choice !== choiceOf(row.setting_monitored) ||
    (inBw ?? null) !== (row.in_bandwidth_mbps ?? null) ||
    (outBw ?? null) !== (row.out_bandwidth_mbps ?? null);
  const stored = bandwidthText(row);
  const pending = pendingText(row);
  const note = pending && (
    <div className="text-muted" style={small}>
      {pending}
    </div>
  );

  if (!canWrite) {
    return (
      <>
        {CHOICE_LABELS[choiceOf(row.setting_monitored)]}
        {stored && (
          <div className="text-muted" style={small}>
            Bandwidth {stored}
          </div>
        )}
        {note}
      </>
    );
  }

  const bandwidthInput = (side: 'in' | 'out', text: string, value: number | null | undefined, set: (v: string) => void) => (
    <label style={{ display: 'flex', alignItems: 'center', gap: '0.3rem', margin: 0, ...small }}>
      <span style={{ minWidth: '1.8rem' }}>{side === 'in' ? 'In' : 'Out'}</span>
      <input
        aria-label={`Bandwidth ${side}, Mbit/s: ${row.name}`}
        inputMode="decimal"
        size={7}
        value={text}
        aria-invalid={value === undefined || undefined}
        placeholder={row.speed_mbps ? String(row.speed_mbps) : ''}
        onChange={(e) => set(e.target.value)}
      />
      Mbit/s
    </label>
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: '0.25rem' }}>
      <div className="polling-controls" style={{ display: 'flex', gap: '0.3rem', whiteSpace: 'nowrap' }}>
        <select aria-label={`Monitored: ${row.name}`} value={choice} onChange={(e) => setChoice(e.target.value as MonitoredChoice)}>
          {Object.entries(CHOICE_LABELS).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="btn btn-sm btn-secondary"
          aria-label={`Bandwidth of ${row.name}`}
          aria-expanded={open || invalid}
          title={stored ? `Bandwidth ${stored}` : 'Set a bandwidth in and out'}
          onClick={() => setOpen(!open)}
        >
          {stored ? 'Bandwidth (set)' : 'Bandwidth'}
        </button>
      </div>
      {(open || invalid) && (
        <>
          {bandwidthInput('in', inText, inBw, setInText)}
          {bandwidthInput('out', outText, outBw, setOutText)}
        </>
      )}
      {changed && (
        <BusyButton
          className="btn btn-sm"
          busy={save.isPending}
          busyLabel="Saving…"
          disabled={invalid}
          title={invalid ? 'A bandwidth must be a number of Mbit/s above 0' : undefined}
          aria-label={`Save ${row.name}`}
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
          Save
        </BusyButton>
      )}
      {note}
      {save.isError && (
        <div role="alert" className="text-danger" style={small}>
          Not saved: {save.error.message}
        </div>
      )}
    </div>
  );
}
