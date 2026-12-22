import { SeverityBadge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DeviceLink } from '@/components/DeviceLink';
import type { AlertRuleTestResult } from '@/api/monitoring';
import { formatBackendDateTime } from '@/lib/datetime';

// The outcome of a rule Test: when the rule would have fired over the stored samples, per device.
export function RuleTestResults({ result }: { result: AlertRuleTestResult }) {
  const firing = result.hosts.filter((h) => h.firings.length > 0);
  const noHistory = result.hosts.filter((h) => h.samples === 0).length;
  return (
    <div className="card card-sm" style={{ marginBottom: '0.6rem' }} aria-live="polite">
      <strong>
        {result.firings === 0
          ? `Would not have fired in the last ${result.hours} h`
          : `Would have fired ${result.firings} time${result.firings === 1 ? '' : 's'} on ${result.firing_hosts} device${result.firing_hosts === 1 ? '' : 's'} in the last ${result.hours} h`}
      </strong>
      <div className="text-muted" style={{ fontSize: '0.82em', marginTop: '0.2rem' }}>
        {result.hosts.length} device{result.hosts.length === 1 ? '' : 's'} checked
        {noHistory > 0 && `, ${noHistory} with no stored ${result.metric} values`}. Cooldown, suppressions and
        acknowledgements are not replayed.
      </div>
      {(result.hosts_truncated || result.samples_truncated) && (
        <Callout tone="warning">Only part of the history was checked: narrow the rule to a group or device.</Callout>
      )}
      {firing.length > 0 && (
        <table className="data-table" style={{ marginTop: '0.4rem', fontSize: '0.85em' }}>
          <thead>
            <tr>
              <th scope="col">Device</th>
              <th scope="col">From</th>
              <th scope="col">To</th>
              <th scope="col">Severity</th>
              <th scope="col">Peak</th>
            </tr>
          </thead>
          <tbody>
            {firing.flatMap((h) =>
              h.firings.map((f) => (
                <tr key={`${h.host_id}-${f.started_at}`}>
                  <td><DeviceLink hostId={h.host_id} name={h.hostname} /></td>
                  <td>{formatBackendDateTime(f.started_at)}</td>
                  <td>{f.ended_at ? formatBackendDateTime(f.ended_at) : 'still open'}</td>
                  <td><SeverityBadge severity={f.severity} /></td>
                  <td>{f.peak ?? '-'}</td>
                </tr>
              )),
            )}
          </tbody>
        </table>
      )}
    </div>
  );
}
