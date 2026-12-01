import { useId, useState } from 'react';

import {
  MonitoringConfig,
  useMonitoringConfig,
  useRunMonitoringPoll,
  useUpdateMonitoringConfig,
} from '@/api/settings';
import { BusyButton } from '@/components/BusyButton';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';

import { CheckboxField, CheckboxRow, FormRow, NumberField } from './FormFields';
import { SaveBar } from './SaveBar';
import { FormStatus } from './StatusLine';
import { useSavedDraft } from './useSavedDraft';

type NumKey = {
  [K in keyof MonitoringConfig]: MonitoringConfig[K] extends number ? K : never;
}[keyof MonitoringConfig];
type BoolKey = {
  [K in keyof MonitoringConfig]: MonitoringConfig[K] extends boolean ? K : never;
}[keyof MonitoringConfig];

export function MonitoringTab() {
  const query = useMonitoringConfig();
  const update = useUpdateMonitoringConfig();
  const runNow = useRunMonitoringPoll();
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft(query.data);
  const [status, setStatus] = useState<FormStatus | null>(null);
  const fid = useId();

  if (!draft) {
    if (query.isError)
      return (
        <QueryError what="monitoring config" query={query} />
      );
    return <LoadingState />;
  }

  const num = (label: string, key: NumKey, min: number, help?: string) => (
    <NumberField
      label={label}
      value={draft[key]}
      min={min}
      flex="0 1 180px"
      help={help}
      onChange={(v) => setDraft({ ...draft, [key]: v })}
    />
  );

  const check = (label: string, key: BoolKey) => (
    <CheckboxField
      label={label}
      checked={draft[key]}
      onChange={(v) => setDraft({ ...draft, [key]: v })}
    />
  );

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        setStatus(null);
        update.mutate(draft, {
          onSuccess: (saved) => {
            markSaved(saved);
            setStatus({ kind: 'success', message: 'Monitoring configuration saved' });
          },
          onError: (err) =>
            setStatus({
              kind: 'error',
              message: `Failed to save monitoring config: ${(err as Error).message}`,
            }),
        });
      }}
    >
      <CheckboxRow>
        {check('Enabled', 'enabled')}
        {check('Collect routes', 'collect_routes')}
        {check('Collect VPN', 'collect_vpn')}
        {check('Escalation enabled', 'escalation_enabled')}
      </CheckboxRow>
      <FormRow>
        {num('Interval (s)', 'interval_seconds', 30, 'Time between polls of each monitored host.')}
        {num('Retention (days)', 'retention_days', 1, 'Raw poll results older than this are purged.')}
        {num('CPU threshold (%)', 'cpu_threshold', 0, 'Alert when CPU use goes above this.')}
        {num('Memory threshold (%)', 'memory_threshold', 0, 'Alert when memory use goes above this.')}
      </FormRow>
      <FormRow>
        {num(
          'SSH read interval (s)',
          'cli_poll_interval_seconds',
          60,
          'Time between SSH reads of VPN tunnels and routes. Saved no lower than the poll interval.',
        )}
        {num(
          'Full route table interval (s)',
          'route_full_interval_seconds',
          0,
          'Time between reads of the whole route table (0 to 86400). 0 reads it at every SSH read.',
        )}
      </FormRow>
      <FormRow>
        {num(
          'Cooldown (min)',
          'default_cooldown_minutes',
          0,
          'A poll alert back within this long after it cleared reopens without a new notification (0 to 1440; 0: a new alert every time). A rule uses its own.',
        )}
        {num(
          'Host down after (polls)',
          'host_down_after_polls',
          1,
          'Failed polls in a row before a host is reported down (1 to 10).',
        )}
        {num(
          'Escalate after (min)',
          'escalation_after_minutes',
          0,
          'An unacknowledged alert escalates after this long (5 to 1440), unless its rule has its own wait.',
        )}
        {num(
          'Escalation check (s)',
          'escalation_check_interval',
          30,
          'How often alerts are checked for escalation (30 to 3600).',
        )}
      </FormRow>
      <FormRow>
        <div className="form-group" style={{ flex: '0 1 260px' }}>
          <label className="form-label" htmlFor={`${fid}-if-down-scope`}>Interface down alerts</label>
          <select
            id={`${fid}-if-down-scope`}
            className="form-select"
            value={draft.interface_down_alert_scope}
            aria-describedby={`${fid}-if-down-scope-help`}
            onChange={(e) =>
              setDraft({ ...draft, interface_down_alert_scope: e.target.value === 'critical' ? 'critical' : 'all' })
            }
          >
            <option value="all">All interfaces (count per device)</option>
            <option value="critical">Critical interfaces only</option>
          </select>
          <div className="form-help" id={`${fid}-if-down-scope-help`}>
            Critical only: no &quot;N interfaces down&quot; warning; critical interfaces and interface rules still alert.
          </div>
        </div>
        <CheckboxField
          inRow
          label="Linked interfaces are critical"
          checked={draft.critical_links_auto}
          onChange={(v) => setDraft({ ...draft, critical_links_auto: v })}
          help="Interfaces with a CDP/LLDP link to another inventory device count as critical."
        />
        <CheckboxField
          inRow
          label="Ping decides down"
          checked={draft.icmp_down_detection}
          onChange={(v) => setDraft({ ...draft, icmp_down_detection: v })}
          help="A host that gave no SNMP, SSH or API answer is down when it does not answer the ping. Off: only a failed SSH session, or a ping-only host that does not answer, marks a host down."
        />
      </FormRow>

      <SaveBar
        name="Monitoring"
        dirty={dirty}
        busy={update.isPending}
        label="Save Monitoring Settings"
        status={status}
        onDiscard={discard}
      >
        <BusyButton
          className="btn btn-secondary"
          busy={runNow.isPending}
          busyLabel="Polling…"
          title="Run one monitoring poll now with the saved settings"
          onClick={() => {
            setStatus(null);
            runNow.mutate(undefined, {
              onSuccess: (res) => {
                const errors = res.errors ?? 0;
                setStatus({
                  kind: errors > 0 ? 'error' : 'success',
                  message: `Monitoring poll complete: ${res.hosts_polled ?? 0} hosts, ${res.alerts_created ?? 0} alerts, ${errors} errors`,
                });
              },
              onError: (err) =>
                setStatus({
                  kind: 'error',
                  message: `Monitoring poll failed: ${(err as Error).message}`,
                }),
            });
          }}
        >
          Poll Now
        </BusyButton>
      </SaveBar>
    </form>
  );
}
