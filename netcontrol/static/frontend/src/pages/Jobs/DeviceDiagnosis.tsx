// "Diagnosis" of a device page and an alert page: run a runbook that fits the
// device, its finding on top, its steps filling in while it goes on, and the
// earlier runs on the device. Shown with the jobs feature; running and
// cancelling need Modify on it.
import { useId, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { isNotAvailable } from '@/api/client';
import {
  type DiagnosisRun,
  type DiagnosisRunDetail,
  type DiagnosisRunStep,
  type Runbook,
  useAlertDiagnosisRuns,
  useCancelDiagnosis,
  useDiagnosisRun,
  useDiagnosisRuns,
  useRunbooks,
  useStartDiagnosis,
} from '@/api/diagnosis';
import { useHostHealth } from '@/api/deviceDetail';
import { usePathTestRun, usePathTests } from '@/api/serviceMonitoring';
import { Badge, StatusBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import type { Tone } from '@/lib/severity';
import { canUseFeature, canWriteFeature } from '@/lib/tabGating';

import { PathHopsTable } from '../Monitoring/PathHopsTable';
import { formatMs } from '../Monitoring/serviceMonitoring';

import { HostOutputModal } from './CommandRunView';
import { ProposedFix } from './ProposedFix';
import { RunCredentialField } from './RunCredentialField';

interface Props {
  hostId: number;
  /** As the page knows it; the inventory's is used when it can be read (the device's health). */
  deviceType: string | null | undefined;
  /** On an alert page: kept with the runs started there. */
  alertId?: number;
}

export function DeviceDiagnosis(props: Props) {
  const { data: auth } = useAuthStatus();
  if (!canUseFeature('jobs', auth)) return null;
  return <Diagnosis {...props} />;
}

function Diagnosis({ hostId, deviceType, alertId }: Props) {
  const { data: auth } = useAuthStatus();
  const canRun = canWriteFeature('jobs', auth);
  const runbooksQuery = useRunbooks();
  const runsQuery = useDiagnosisRuns(hostId);
  // A device never polled has no type on its page.
  const health = useHostHealth(hostId);
  const type = health.data?.device_type || deviceType || '';
  const runbooks = (runbooksQuery.data ?? []).filter((r) => r.device_types.includes(type));
  // Asked by alert too: many later runs on the device must not hide its finding.
  const alertRuns = useAlertDiagnosisRuns(alertId).data;
  const runs = runsQuery.data && alertRuns
    ? [...runsQuery.data, ...alertRuns.filter((a) => !runsQuery.data.some((r) => r.id === a.id))]
    : runsQuery.data;
  const [picked, setPicked] = useState<number | null>(null);
  const [joinedRun, setJoinedRun] = useState<{ id: number; by: string } | null>(null);
  // An alert page shows no old finding as the alert's own: only a run of this
  // alert, or one going on now.
  const current =
    alertId == null
      ? runs?.[0]
      : (runs?.find((r) => r.alert_id === alertId && r.status !== 'skipped') ??
        runs?.find((r) => r.alert_id === alertId) ??
        runs?.find((r) => r.status === 'running'));
  const shownId = picked ?? current?.id ?? null;
  // A run being watched stays on screen when it ends, whoever started it.
  if (picked == null && current?.status === 'running') setPicked(current.id);

  return (
    <section className="card" aria-label="Diagnosis">
      <h3 style={{ marginBottom: '0.5rem' }}>Diagnosis</h3>
      <div className="stack stack-sm">
        {shownId != null && (
          <RunView
            key={shownId}
            runId={shownId}
            pageAlertId={alertId}
            canRun={canRun}
            username={auth?.username ?? ''}
            isAdmin={auth?.role === 'admin'}
            joinedBy={joinedRun?.id === shownId ? joinedRun.by : null}
          />
        )}

        {runbooksQuery.isError && !runbooksQuery.data ? (
          <QueryError what="the diagnosis runbooks" query={runbooksQuery} />
        ) : !runbooksQuery.data || (!type && health.isLoading) ? (
          <LoadingState />
        ) : runbooks.length === 0 ? (
          <p className="text-muted" style={{ margin: 0 }}>No diagnosis runbook is for this device type.</p>
        ) : canRun ? (
          <StartForm
            runbooks={runbooks}
            hostId={hostId}
            alertId={alertId}
            canPickPath={canUseFeature('monitoring', auth)}
            onStarted={(run) => {
              setPicked(run.id);
              setJoinedRun(run.joined ? { id: run.id, by: run.started_by } : null);
            }}
          />
        ) : (
          <p className="text-muted" style={{ margin: 0 }}>
            You can read diagnosis runs, but running a runbook needs Modify on jobs.
          </p>
        )}

        {runsQuery.isError && !runs ? (
          <QueryError what="the diagnosis runs of this device" query={runsQuery} />
        ) : !runs ? (
          <LoadingState />
        ) : runs.length === 0 ? (
          <EmptyState compact message="No diagnosis has been run on this device yet." />
        ) : (
          <EarlierRuns runs={runs} shownId={shownId} alertId={alertId} onView={setPicked} />
        )}
      </div>
    </section>
  );
}

/** Mounted only for a user who may run commands: it reads their credentials. */
function StartForm({ runbooks, hostId, alertId, canPickPath, onStarted }: {
  runbooks: Runbook[];
  hostId: number;
  alertId?: number;
  canPickPath: boolean;
  onStarted: (run: DiagnosisRunDetail & { joined: boolean }) => void;
}) {
  const fid = useId();
  const start = useStartDiagnosis();
  const [chosenId, setChosenId] = useState<number | null>(null);
  const [credentialId, setCredentialId] = useState('');
  const [pathTestId, setPathTestId] = useState('');
  const runbook = runbooks.find((r) => r.id === chosenId) ?? runbooks[0]!;
  const signsIn = runbook.steps.some((s) => s.kind === 'show' || s.kind === 'check');
  const readsPath = runbook.steps.some((s) => s.kind === 'path');

  function run() {
    start.mutate(
      {
        runbook_id: runbook.id,
        host_id: hostId,
        ...(alertId != null && { alert_id: alertId }),
        ...(readsPath && { path_test_id: Number(pathTestId) }),
        ...(signsIn && credentialId && { credential_id: Number(credentialId) }),
      },
      { onSuccess: onStarted },
    );
  }

  return (
    <>
      {start.error && <Callout tone="danger">{start.error.message}</Callout>}
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'flex-end', gap: 'var(--space-3)' }}>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-runbook`}>Runbook</label>
          <select
            id={`${fid}-runbook`}
            className="form-select"
            value={runbook.id}
            onChange={(e) => {
              setChosenId(Number(e.target.value));
              start.reset();
            }}
          >
            {runbooks.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
          </select>
        </div>
        {readsPath && canPickPath && (
          <PathTestField id={`${fid}-path`} hostId={hostId} value={pathTestId} onChange={setPathTestId} />
        )}
        {signsIn && <RunCredentialField id={`${fid}-credential`} value={credentialId} onChange={setCredentialId} />}
        <BusyButton
          className="btn btn-primary form-group"
          busy={start.isPending}
          busyLabel="Starting…"
          disabled={readsPath && !pathTestId}
          onClick={run}
        >
          Run Diagnosis
        </BusyButton>
      </div>
      {runbook.description && <p className="text-muted" style={{ margin: 0 }}>{runbook.description}</p>}
      {readsPath && !canPickPath && (
        <p className="text-muted" style={{ margin: 0 }}>This runbook checks a path test, which needs the monitoring feature.</p>
      )}
    </>
  );
}

function PathTestField({ id, hostId, value, onChange }: {
  id: string;
  hostId: number;
  value: string;
  onChange: (value: string) => void;
}) {
  const query = usePathTests();
  // This device's own path tests first.
  const tests = [...(query.data?.path_tests ?? [])].sort((a, b) => Number(b.host_id === hostId) - Number(a.host_id === hostId));
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>Path test</label>
      <select id={id} className="form-select" value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Choose a path test</option>
        {tests.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
      </select>
      {query.isError && <small className="text-muted">Path tests could not be loaded.</small>}
    </div>
  );
}

const RUN_STATE: Record<DiagnosisRun['status'], { label: string; tone: Tone }> = {
  running: { label: 'Running', tone: 'info' },
  finished: { label: 'Finished', tone: 'neutral' },
  cancelled: { label: 'Cancelled', tone: 'warning' },
  interrupted: { label: 'Interrupted', tone: 'warning' },
  skipped: { label: 'Not run', tone: 'warning' },
};

function RunStatus({ status }: { status: DiagnosisRun['status'] }) {
  const state = RUN_STATE[status];
  return <Badge tone={state.tone} size="sm" live={status === 'running'}>{state.label}</Badge>;
}

/** A finding that rests on a failed or unread step is not a clean one. */
function findingTone(run: DiagnosisRunDetail): 'success' | 'warning' | 'danger' {
  if (run.status !== 'finished') return 'warning';
  if (run.steps.some((s) => s.result === 'fail')) return 'danger';
  return run.steps.some((s) => s.result === 'not_read') ? 'warning' : 'success';
}

function stepState(step: DiagnosisRunStep, running: boolean): { label: string; tone: Tone; live?: boolean } {
  switch (step.result) {
    case 'pass': return { label: 'Passed', tone: 'success' };
    case 'fail': return { label: 'Failed', tone: 'danger' };
    case 'not_read': return { label: 'Not read', tone: 'warning' };
    case 'skipped': return { label: 'Skipped', tone: 'neutral' };
    default:
      return running && step.started_at
        ? { label: 'Running', tone: 'info', live: true }
        : { label: 'Waiting', tone: 'neutral' };
  }
}

function RunView({ runId, pageAlertId, canRun, username, isAdmin, joinedBy }: {
  runId: number;
  pageAlertId?: number;
  canRun: boolean;
  username: string;
  isAdmin: boolean;
  joinedBy: string | null;
}) {
  const query = useDiagnosisRun(runId);
  const cancel = useCancelDiagnosis();
  const [output, setOutput] = useState<DiagnosisRunStep | null>(null);
  const [pathStep, setPathStep] = useState<DiagnosisRunStep | null>(null);
  // The stored path run is read through the path tests API.
  const canReadPath = canUseFeature('monitoring', useAuthStatus().data);
  const run = query.data;

  if (!run) {
    return query.isError ? <QueryError what="the diagnosis run" query={query} /> : <LoadingState />;
  }
  const running = run.status === 'running';

  return (
    <div className="stack stack-sm" role="group" aria-label="Diagnosis run">
      {joinedBy != null && running && (
        <p style={{ margin: 0 }}>{joinedBy || 'Plexus'} had already started this runbook on this device. This is their run.</p>
      )}
      <div aria-live="polite">
        {running ? (
          <Callout tone="info" title={run.runbook_name}>Running. The finding appears here when it ends.</Callout>
        ) : (
          <Callout tone={findingTone(run)} title={run.runbook_name}>{run.finding_text}</Callout>
        )}
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 'var(--space-2)' }}>
        <RunStatus status={run.status} />
        <span className="text-muted">
          {run.status === 'skipped' ? 'Due' : 'Started'} {formatBackendDateTime(run.created_at)}{' '}
          {run.started_by ? `by ${run.started_by}` : 'when the alert was raised'}
        </span>
        {running && canRun && (isAdmin || username === run.started_by) && (
          <BusyButton className="btn btn-sm btn-secondary" busy={cancel.isPending} onClick={() => cancel.mutate(run.id)}>
            Cancel Run
          </BusyButton>
        )}
      </div>
      {run.fix_proposal && run.fix_proposal.alert_id !== pageAlertId && !query.isError && <ProposedFix fix={run.fix_proposal} />}
      {cancel.error && <Callout tone="danger">{cancel.error.message}</Callout>}
      {query.isError && <Callout tone="warning">The run could not be read again; this may be out of date.</Callout>}
      <DataTable aria-label="Diagnosis steps">
        <thead>
          <tr><th>Step</th><th>Result</th><th>What was found</th><th><span className="sr-only">Output</span></th></tr>
        </thead>
        <tbody>
          {run.steps.map((step) => {
            const state = stepState(step, running);
            return (
              <tr key={step.position}>
                <td>{step.position}. {step.label}</td>
                <td><Badge tone={state.tone} size="sm" live={state.live}>{state.label}</Badge></td>
                <td style={{ overflowWrap: 'anywhere' }}>{step.summary}</td>
                <td style={{ textAlign: 'right' }}>
                  {step.result !== '' && step.command_run_id != null && step.command_run_host_id != null && (
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      aria-label={`View output of ${step.label}`}
                      onClick={() => setOutput(step)}
                    >
                      View Output
                    </button>
                  )}
                  {canReadPath && step.result !== '' && run.path_test_id != null && step.path_run_id != null && (
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      aria-label={`View path of ${step.label}`}
                      onClick={() => setPathStep(step)}
                    >
                      View Path
                    </button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </DataTable>
      {output && (
        <HostOutputModal
          runId={output.command_run_id!}
          host={{ id: output.command_run_host_id!, hostname: output.label, ip_address: '' }}
          onClose={() => setOutput(null)}
        />
      )}
      {pathStep && (
        <PathRunModal
          testId={run.path_test_id!}
          runId={pathStep.path_run_id!}
          title={pathStep.label}
          onClose={() => setPathStep(null)}
        />
      )}
    </div>
  );
}

/** The stored path test run a path step read, with its hops. */
function PathRunModal({ testId, runId, title, onClose }: {
  testId: number;
  runId: number;
  title: string;
  onClose: () => void;
}) {
  const query = usePathTestRun(testId, runId);
  const stored = query.data;
  return (
    <Modal isOpen onClose={onClose} title={title} size="medium">
      {stored ? (
        <div className="stack stack-sm">
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 'var(--space-2)' }}>
            <StatusBadge status={stored.status} size="sm" />
            <span className="text-muted">
              Path test run of {formatBackendDateTime(stored.started_at)} · round trip {formatMs(stored.rtt_ms)}
            </span>
          </div>
          <PathHopsTable hops={stored.hops} />
        </div>
      ) : isNotAvailable(query.error) ? (
        <p className="text-muted" style={{ margin: 0 }}>This path test run is no longer stored, or is not yours to see.</p>
      ) : query.isError ? (
        <QueryError what="the path test run" query={query} />
      ) : (
        <LoadingState />
      )}
    </Modal>
  );
}

function EarlierRuns({ runs, shownId, alertId, onView }: {
  runs: DiagnosisRun[];
  shownId: number | null;
  alertId?: number;
  onView: (id: number) => void;
}) {
  return (
    <DataTable aria-label="Diagnosis runs of this device">
      <thead>
        <tr><th>Run</th><th>Runbook</th><th>Status</th><th>Finding</th><th><span className="sr-only">Actions</span></th></tr>
      </thead>
      <tbody>
        {runs.map((run) => (
          <tr key={run.id}>
            <td>
              {formatBackendDateTime(run.created_at)}
              <div className="text-muted" style={{ fontSize: '0.8em' }}>
                {run.started_by || 'When the alert was raised'}
                {alertId != null && run.alert_id === alertId && ' · for this alert'}
              </div>
            </td>
            <td>{run.runbook_name}</td>
            <td><RunStatus status={run.status} /></td>
            <td style={{ overflowWrap: 'anywhere' }}>{run.finding_text}</td>
            <td style={{ textAlign: 'right' }}>
              {run.id === shownId ? (
                <span className="text-muted">Shown above</span>
              ) : (
                <button
                  type="button"
                  className="btn btn-sm btn-secondary"
                  aria-label={`View ${run.runbook_name} run of ${formatBackendDateTime(run.created_at)}`}
                  onClick={() => onView(run.id)}
                >
                  View
                </button>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </DataTable>
  );
}
