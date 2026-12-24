import { useId, useState } from 'react';

import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import {
  type ConnectivityReport,
  type ConnectivitySource,
  type ConnectivityStage,
  useCheckSourceConnectivity,
  useSoftwareSettings,
} from '@/api/software';
import { formatBackendDateTime } from '@/lib/datetime';
import { toneColor } from '@/lib/severity';
import { sourceUserError } from '@/lib/sourceUser';

import {
  checkedFromText,
  connectivityStatusLabel,
  connectivityTone,
  sourceAddressError,
  stageNeedsAttention,
  stagesToShow,
  traceHopsText,
  traceVerdictLabel,
  traceVerdictTone,
} from './connectivity';

interface Props {
  onClose: () => void;
}

/** The path trace stage: one line per traced address, with where it stops and why. */
export function TraceResults({ stage }: { stage: ConnectivityStage }) {
  const trace = stage.trace;
  if (!trace) return null;
  return (
    <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
      {trace.results.map((result) => (
        <li key={result.destination} style={{ marginBottom: 2 }}>
          <span style={{ fontFamily: 'monospace' }}>
            {trace.source} → {result.destination} {trace.protocol.toUpperCase()}/{trace.port}
          </span>{' '}
          <Badge size="sm" tone={traceVerdictTone(result.verdict)}>
            {traceVerdictLabel(result)}
          </Badge>
          {result.hops.length > 0 && <div className="text-muted">{traceHopsText(result)}</div>}
          {result.stopped_at && (
            <div>
              Stops at <strong>{result.stopped_at}</strong>
              {result.decided_by ? `: ${result.decided_by}` : ''}
            </div>
          )}
          {result.egress && <div className="text-muted">Leaves through {result.egress}</div>}
          {(result.nat ?? []).map((text) => (
            <div key={text} className="text-muted">
              NAT: {text}
            </div>
          ))}
        </li>
      ))}
    </ul>
  );
}

/** One stage spelled out: its message, detail and what to do. */
export function StageDetail({ stage }: { stage: ConnectivityStage }) {
  const attention = stageNeedsAttention(stage);
  return (
    <div
      style={{
        borderLeft: `3px solid ${toneColor(connectivityTone(stage.status))}`,
        padding: '4px 8px',
        marginTop: 6,
      }}
    >
      <div>
        <strong>{stage.label}:</strong> {stage.message}
      </div>
      {stage.detail && <div className="text-muted">{stage.detail}</div>}
      {attention && stage.hint && (
        <div>
          <strong>What to do:</strong> {stage.hint}
        </div>
      )}
      <TraceResults stage={stage} />
    </div>
  );
}

/** One feed: a badge per stage, then every stage that needs attention, spelled out. */
export function SourceRow({ source }: { source: ConnectivitySource }) {
  return (
    <div style={{ padding: '10px 0', borderTop: '1px solid var(--border)' }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
        <strong>{source.label}</strong>
        <Badge size="sm" tone={connectivityTone(source.status)}>
          {connectivityStatusLabel(source.status)}
        </Badge>
        <Badge size="sm" tone={source.enabled ? 'info' : 'neutral'}>
          {source.enabled ? 'On' : 'Off'} in Settings
        </Badge>
        <span className="text-muted" style={{ fontSize: '0.85em' }}>
          {source.used_by} · {source.mirror ? 'mirror ' : ''}
          {source.url}
        </span>
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 6 }}>
        {source.stages.map((stage) => (
          <Badge
            key={stage.key}
            size="sm"
            tone={connectivityTone(stage.status)}
            title={`${stage.label}: ${connectivityStatusLabel(stage.status)} - ${stage.message}`}
          >
            {stage.label}: {connectivityStatusLabel(stage.status)}
          </Badge>
        ))}
      </div>
      {stagesToShow(source.stages).map((stage) => (
        <StageDetail key={stage.key} stage={stage} />
      ))}
    </div>
  );
}

export function ConnectivityResults({ report }: { report: ConnectivityReport }) {
  const { ok, warn, fail } = report.counts;
  return (
    <div>
      <p className="text-muted" style={{ marginBottom: 4 }}>
        Checked {formatBackendDateTime(report.checked_at)}
        {checkedFromText(report)}: {ok} OK, {warn} with warnings, {fail} failed.
      </p>
      {report.sources.map((source) => (
        <SourceRow key={source.key} source={source} />
      ))}
    </div>
  );
}

export function ConnectivityModal({ onClose }: Props) {
  const formId = useId();
  const settings = useSoftwareSettings(true);
  const check = useCheckSourceConnectivity();
  // null until edited: the stored address and user show until then (they may load after the dialog opens).
  const [draft, setDraft] = useState<string | null>(null);
  const [userDraft, setUserDraft] = useState<string | null>(null);
  const [touched, setTouched] = useState(false);
  const address = draft ?? settings.data?.settings.connectivity_source_address ?? '';
  const user = userDraft ?? settings.data?.settings.connectivity_source_user ?? '';
  const addressError = sourceAddressError(address);
  const userError = sourceUserError(user);

  const run = () => {
    setTouched(true);
    if (addressError || userError) return;
    check.mutate({ sourceAddress: address.trim(), sourceUser: user.trim() });
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Check Feed Connectivity"
      size="large"
      footer={
        <ModalActions
          onClose={onClose}
          formId={formId}
          primaryLabel={check.data ? 'Run Again' : 'Run Check'}
          primaryBusy={check.isPending}
          primaryBusyLabel="Checking…"
        />
      }
    >
      <ModalForm id={formId} onSubmit={run} disabled={check.isPending}>
        <p className="text-muted" style={{ marginTop: 0 }}>
          Checks from the Plexus server whether each advisory feed can be reached, turned on or not: DNS, the outbound
          address guard, a path trace over the map, and one small request with no credentials.
        </p>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-source`}>
            Plexus server address on its network
          </label>
          <input
            id={`${formId}-source`}
            className="form-input"
            value={address}
            placeholder="192.0.2.10"
            onChange={(e) => setDraft(e.target.value)}
            aria-invalid={touched && !!addressError}
            aria-describedby={`${formId}-source-help`}
          />
          <div id={`${formId}-source-help`} className="form-help">
            Where the path traces start (the address the map knows the server by). Saved with the run; empty skips
            the traces.
          </div>
          <FieldError>{touched ? addressError : null}</FieldError>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-user`}>
            User name (optional)
          </label>
          <input
            id={`${formId}-user`}
            className="form-input"
            value={user}
            placeholder="svc-plexus@example.com"
            autoComplete="off"
            spellCheck={false}
            onChange={(e) => setUserDraft(e.target.value)}
            aria-invalid={touched && !!userError}
            aria-describedby={`${formId}-user-help`}
          />
          <div id={`${formId}-user-help`} className="form-help">
            The identity the network knows the server&apos;s traffic by (a user&apos;s name or email as the firewalls know it, such as a Cato user or a User-ID name). Rules that
            name users or user groups are decided for it. Empty: the address of a connected Cato user is traced as that
            user, any other by address only.
          </div>
          <FieldError>{touched ? userError : null}</FieldError>
        </div>
      </ModalForm>
      {check.isError && (
        <Callout tone="danger" title="The check could not run">
          {(check.error as Error).message}
        </Callout>
      )}
      {check.data && <ConnectivityResults report={check.data} />}
    </Modal>
  );
}
