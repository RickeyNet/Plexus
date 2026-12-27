// Path Mode from an alert (/monitoring/alerts/:alertId): the Topology map
// opened already filled in, with the alert's device as the source and a typed
// destination, or with both ends of the path test or probe the alert is about;
// and the saved paths whose last result crosses the device. The incident page
// has the same trace, from its root cause device and of the path tests and
// probes its alerts are about. Nothing for a user who may not open the map.
import { useId, useState } from 'react';
import { Link, useNavigate } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import type { AlertHostContext, MonitoringAlert, MonitoringAlertDetail, MonitoringIncidentDetail } from '@/api/monitoring';
import { useSavedPaths } from '@/api/savedPaths';
import { usePathTests, useProbes } from '@/api/serviceMonitoring';
import { Badge } from '@/components/Badge';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { alertSubjectName } from '@/lib/healthReason';
import { canUseFeature } from '@/lib/tabGating';
import { pathTestTrace, probeTrace, savedPathPath, tracePath, type TraceUrl } from '@/lib/tracePath';
import { SAVED_PATH_STATUS, flowText, runVerdict } from '@/pages/Topology/savedPaths';

type Alert = MonitoringAlertDetail['alert'];

const NOTE = { margin: 0 } as const;

const isCheck = (alert: Pick<MonitoringAlert, 'subject_kind'>) =>
  alert.subject_kind === 'path_test' || alert.subject_kind === 'probe';

export function AlertPathMode({ alert, host }: { alert: Alert; host: AlertHostContext | null | undefined }) {
  const auth = useAuthStatus().data;
  if (!canUseFeature('topology', auth) || (!isCheck(alert) && alert.host_id == null)) return null;
  const id = Number(alert.subject_ref);
  return (
    <section className="card stack stack-sm" aria-label="Path Mode">
      <h3 style={NOTE}>Path Mode</h3>
      {alert.subject_kind === 'path_test' && <PathTestEnds id={id} />}
      {alert.subject_kind === 'probe' && <ProbeEnds id={id} />}
      {alert.host_id != null && (
        <>
          {host?.ip_address && <FromDevice name={host.hostname || host.ip_address} address={host.ip_address} />}
          <CrossingPaths hostId={alert.host_id} />
        </>
      )}
    </section>
  );
}

export function IncidentPathMode({ detail: { incident, alerts } }: { detail: MonitoringIncidentDetail }) {
  const auth = useAuthStatus().data;
  // One entry per check, however many of the incident's alerts are about it.
  const checks = [...new Map(alerts.filter(isCheck).map((a) => [`${a.subject_kind}:${a.subject_ref}`, a]))];
  const address = incident.root_ip_address;
  if (!canUseFeature('topology', auth) || (!address && checks.length === 0)) return null;
  return (
    <section className="card stack stack-sm" aria-label="Path Mode">
      <h3 style={NOTE}>Path Mode</h3>
      {address && <FromDevice name={incident.root_hostname || address} address={address} />}
      {checks.map(([key, alert]) => (
        <div key={key} className="stack stack-sm">
          <h4 style={NOTE}>{alertSubjectName(alert)}</h4>
          {alert.subject_kind === 'path_test' ? (
            <PathTestEnds id={Number(alert.subject_ref)} />
          ) : (
            <ProbeEnds id={Number(alert.subject_ref)} />
          )}
        </div>
      ))}
    </section>
  );
}

/** A trace from the device to a destination typed here (else asked for on the map). */
function FromDevice({ name, address }: { name: string; address: string }) {
  const id = useId();
  const navigate = useNavigate();
  const [destination, setDestination] = useState('');
  const to = tracePath({ src: address, dst: destination.trim() });
  return (
    <form
      className="toolbar"
      style={{ flexWrap: 'wrap', alignItems: 'flex-end' }}
      onSubmit={(e) => {
        e.preventDefault();
        void navigate(to);
      }}
    >
      <div>
        <label className="form-label" htmlFor={id}>
          Destination from {name}
        </label>
        <input
          id={id}
          className="form-input"
          value={destination}
          maxLength={253}
          placeholder="Address or name"
          onChange={(e) => setDestination(e.target.value)}
        />
      </div>
      <Link className="btn btn-sm btn-secondary" to={to}>
        Trace from this device
      </Link>
    </form>
  );
}

function TraceEnds({ trace, what, from }: { trace: TraceUrl; what: string; from?: string }) {
  return (
    <p style={NOTE}>
      <Link className="btn btn-sm btn-secondary" to={tracePath(trace)}>
        Trace the path of this {what}
      </Link>{' '}
      <span className="text-muted">
        {trace.src
          ? `${from ? `${from} (${trace.src}), the first hop in the inventory,` : trace.src} to ${trace.dst}`
          : `To ${trace.dst}. Where it starts is not known: pick the source on the map.`}
      </span>
    </p>
  );
}

function PathTestEnds({ id }: { id: number }) {
  const query = usePathTests();
  if (query.isError && !query.data) return <QueryError what="the path test" query={query} />;
  if (!query.data) return <LoadingState />;
  const test = query.data.path_tests.find((t) => t.id === id);
  if (!test) return <p style={NOTE}>The path test of this alert no longer exists.</p>;
  const { trace, from } = pathTestTrace(test);
  return <TraceEnds trace={trace} from={from} what="path test" />;
}

function ProbeEnds({ id }: { id: number }) {
  const query = useProbes();
  if (query.isError && !query.data) return <QueryError what="the probe" query={query} />;
  if (!query.data) return <LoadingState />;
  const probe = query.data.probes.find((p) => p.id === id);
  if (!probe) return <p style={NOTE}>The probe of this alert no longer exists.</p>;
  const trace = probeTrace(probe);
  if (!trace) return <p style={NOTE}>This probe asks the system resolver, so it names no address to trace to.</p>;
  return <TraceEnds trace={trace} what="probe" />;
}

/** The saved paths whose last result crosses the device; nothing when none does. */
function CrossingPaths({ hostId }: { hostId: number }) {
  const query = useSavedPaths(hostId);
  if (query.isError && !query.data) return <QueryError what="the saved paths" query={query} />;
  const paths = query.data?.saved_paths ?? [];
  if (paths.length === 0) return null;
  return (
    <div>
      <h4 style={NOTE}>Saved paths through this device</h4>
      <ul className="stack stack-sm" style={{ margin: 'var(--space-1) 0 0', paddingLeft: 'var(--space-4)' }}>
        {paths.map((path) => {
          const status = SAVED_PATH_STATUS[path.status];
          const verdict = runVerdict(path.verdict);
          return (
            <li key={path.id}>
              <Link to={savedPathPath(path.id)}>{path.name}</Link>{' '}
              <Badge tone={status.tone} size="sm">
                {status.label}
              </Badge>{' '}
              <span style={{ color: verdict.color }}>{verdict.label}</span>
              <span className="text-muted">
                {' '}
                · {flowText(path)} · last run {formatBackendDateTime(path.last_run_at)}
              </span>
              {path.summary && <div>{path.summary}</div>}
              {path.last_error && <div className="text-muted">The newest run failed: {path.last_error}</div>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
