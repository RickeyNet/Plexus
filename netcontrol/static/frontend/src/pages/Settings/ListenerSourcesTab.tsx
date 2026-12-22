import { type FormEvent, useId, useState } from 'react';

import { type ListenerSourcePolicy, type ListenerSourcesState, useListenerSources, useUpdateListenerSources } from '@/api/settings';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatCount } from '@/lib/formatCount';

import { LinesField, NumberField, SettingList } from './FormFields';
import {
  LISTENER_LABEL,
  LISTENERS,
  listenerSourceSettings,
  MAX_EXTRA_CIDRS,
  MAX_RATE_LIMIT,
  policyWarning,
  RATE_LIMIT_DEFAULT,
  type RateLimitKey,
  validateListenerSources,
} from './listenerSources';
import { SaveBar } from './SaveBar';
import { SectionCard } from './SectionCard';
import { FormStatus } from './StatusLine';
import { useSavedDraft } from './useSavedDraft';

const POLICY_LABEL: Record<ListenerSourcePolicy, string> = {
  inventory: 'Inventory hosts and extra networks',
  any: 'Any source',
};

export function ListenerSourcesTab() {
  const query = useListenerSources();
  const update = useUpdateListenerSources();
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft<ListenerSourcesState>(query.data);
  const [status, setStatus] = useState<FormStatus | null>(null);
  const policyId = useId();

  if (!draft) {
    if (query.isError) return <QueryError what="listener source settings" query={query} />;
    return <LoadingState />;
  }

  const live = query.data ?? draft;
  const errors = validateListenerSources(draft);
  const warning = policyWarning(draft);

  const save = () => {
    if (Object.keys(errors).length > 0) {
      setStatus({ kind: 'error', message: 'Fix the highlighted fields, then save again.' });
      return;
    }
    setStatus(null);
    update.mutate(listenerSourceSettings(draft), {
      onSuccess: (saved) => {
        markSaved(saved);
        setStatus({ kind: 'success', message: 'Listener source settings saved. They apply to the next datagram.' });
      },
      onError: (err) =>
        setStatus({
          kind: 'error',
          message: `Could not save the listener source settings: ${(err as Error).message}`,
        }),
    });
  };

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (dirty && !update.isPending) save();
  };

  const rateField = (key: RateLimitKey, label: string) => (
    <NumberField
      key={key}
      label={label}
      value={draft[key]}
      min={0}
      max={MAX_RATE_LIMIT}
      step={1}
      help={
        errors[key] ? (
          <FieldError>{errors[key]}</FieldError>
        ) : (
          `Datagrams per second from one source address. Default ${formatCount(RATE_LIMIT_DEFAULT[key])}; 0 turns the limit off.`
        )
      }
      onChange={(v) => setDraft({ ...draft, [key]: v })}
    />
  );

  return (
    <form className="stack" onSubmit={onSubmit}>
      <SectionCard
        title="Allowed sources"
        description={`The syslog and SNMP trap receivers and the flow collector process a datagram only from an allowed source. Inventory host addresses known now: ${formatCount(live.inventory_addresses)}.`}
      >
        <div className="stack stack-sm">
          {warning && <Callout tone="warning">{warning}</Callout>}
          <SettingList>
            <div className="form-group">
              <label className="form-label" htmlFor={policyId}>Accept datagrams from</label>
              <select
                id={policyId}
                className="form-select"
                value={draft.policy}
                onChange={(e) => setDraft({ ...draft, policy: e.target.value as ListenerSourcePolicy })}
              >
                {(Object.keys(POLICY_LABEL) as ListenerSourcePolicy[]).map((p) => (
                  <option key={p} value={p}>
                    {POLICY_LABEL[p]}
                  </option>
                ))}
              </select>
              <div className="form-help">
                Inventory hosts: a host&apos;s primary IP or a recorded interface IP, plus the extra networks below.
                Any source accepts every address, as before the allowlist.
              </div>
            </div>
            <LinesField
              label="Extra networks"
              lines={draft.extra_cidrs}
              rows={5}
              placeholder={'198.51.100.0/24\n203.0.113.7\n2001:db8:10::/48'}
              error={errors.extra_cidrs}
              help={`One IP address or network per line, up to ${MAX_EXTRA_CIDRS}: an exporter, firewall or log relay that is not an inventory host. Used with the inventory policy.`}
              onChange={(lines) => setDraft({ ...draft, extra_cidrs: lines })}
            />
          </SettingList>
        </div>
      </SectionCard>

      <SectionCard
        title="Rate limits"
        description="Each source address may send a burst of two seconds' worth of its limit; datagrams over it are dropped."
      >
        <SettingList>
          {rateField('syslog_rate_limit', 'Syslog')}
          {rateField('trap_rate_limit', 'SNMP traps')}
          {rateField('flow_rate_limit', 'NetFlow / IPFIX / sFlow')}
          {rateField('telemetry_rate_limit', 'Streaming telemetry (messages)')}
        </SettingList>
      </SectionCard>

      <SectionCard
        title="Dropped since Plexus started"
        description="A dropped datagram is not parsed and not counted as received. Drops are also logged at most once a minute per listener."
      >
        <DataTable compact aria-label="Dropped datagrams per listener">
          <thead>
            <tr>
              <th>Listener</th>
              <th>Not an allowed source</th>
              <th>Over the rate limit</th>
              <th>Wrong SNMP community</th>
              <th>SNMPv3 refused</th>
              <th>Sources tracked</th>
            </tr>
          </thead>
          <tbody>
            {LISTENERS.map((name) => {
              const stats = live.listeners?.[name];
              const trap = name === 'trap';
              return (
                <tr key={name}>
                  <td>{LISTENER_LABEL[name]}</td>
                  <td><DropCount value={stats?.dropped_source} /></td>
                  <td><DropCount value={stats?.dropped_rate} /></td>
                  <td>{trap ? <DropCount value={stats?.dropped_community} /> : '-'}</td>
                  <td>{trap ? <DropCount value={stats?.dropped_v3} /> : '-'}</td>
                  <td>{formatCount(stats?.tracked_sources ?? 0)}</td>
                </tr>
              );
            })}
          </tbody>
        </DataTable>
      </SectionCard>

      <SaveBar
        name="Listener sources"
        dirty={dirty}
        busy={update.isPending}
        label="Save Listener Sources"
        status={status}
        onDiscard={discard}
      />
    </form>
  );
}

/** A drop counter; a count above zero is a warning badge. */
function DropCount({ value = 0 }: { value?: number }) {
  return value > 0 ? <Badge tone="warning" size="sm">{formatCount(value)}</Badge> : <>{formatCount(value)}</>;
}
