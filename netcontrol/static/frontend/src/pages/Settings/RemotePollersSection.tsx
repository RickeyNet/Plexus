import { useId, useState } from 'react';

import {
  type RemotePoller,
  type RemotePollerWithToken,
  useCreateRemotePoller,
  useDeleteRemotePoller,
  useRemotePollers,
  useRotateRemotePollerToken,
  useUpdateRemotePoller,
} from '@/api/remotePollers';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { CopyButton } from '@/components/CopyButton';
import { DataTable } from '@/components/DataTable';
import { Disclosure } from '@/components/Disclosure';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { FieldError } from '@/components/FieldError';
import { GuideLink } from '@/components/GuideLink';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { PollerJobsModal } from './PollerJobsModal';
import {
  POLLER_NAME_MAX,
  STATE_LABEL,
  STATE_TONE,
  TOKEN_FILE_COMMAND,
  agentCommands,
  failoverOptions,
  failoverTarget,
  failoverValue,
  parseFailover,
  validatePollerName,
} from '@/lib/remotePollers';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { SectionCard } from './SectionCard';

/** A shell command with its copy button. */
function CommandSnippet({ label, hint, text }: { label: string; hint: string; text: string }) {
  return (
    <div className="card-inset">
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem', flexWrap: 'wrap' }}>
        <div>
          <strong>{label}</strong>
          <div className="form-help">{hint}</div>
        </div>
        <CopyButton text={text} label={`Copy ${label} command`} />
      </div>
      <pre style={{ margin: '0.5rem 0 0 0', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{text}</pre>
    </div>
  );
}

/** The token of a poller, shown once after create or rotate, with the commands that write it and start the agent. */
export function PollerTokenModal({ created, onClose }: { created: RemotePollerWithToken; onClose: () => void }) {
  const id = useId();
  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Copy the poller token"
      dismissible={false}
      footer={
        <button type="button" className="btn btn-primary" onClick={onClose}>
          Close
        </button>
      }
    >
      <Callout tone="warning" title="This token is shown once. Store it now.">
        Plexus keeps only a hash of it. If it is lost, rotate the token and update the agent.
      </Callout>
      <div className="form-group">
        <label className="form-label" htmlFor={`${id}-token`}>
          Token for {created.poller.name}
        </label>
        <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
          <input
            id={`${id}-token`}
            className="form-input"
            style={{ flex: '1 1 16rem', fontFamily: 'var(--font-mono, monospace)' }}
            readOnly
            value={created.token}
            onFocus={(e) => e.currentTarget.select()}
            aria-describedby={`${id}-token-help`}
          />
          <CopyButton text={created.token} label="Copy token" className="btn btn-primary" />
        </div>
        <div className="form-help" id={`${id}-token-help`}>
          Paste it at the prompt of the token file command below, not on a command line.
        </div>
      </div>
      <h4 style={{ margin: 'var(--space-3) 0 var(--space-2) 0' }}>Write the token file</h4>
      <CommandSnippet
        label="Token file"
        hint="Run it, paste the token, press Enter, then Ctrl-D. The file is readable by its owner only."
        text={TOKEN_FILE_COMMAND}
      />
      <h4 style={{ margin: 'var(--space-3) 0 var(--space-2) 0' }}>Start the agent</h4>
      <div className="stack stack-sm">
        {agentCommands(window.location.origin).map((snippet) => (
          <CommandSnippet key={snippet.label} {...snippet} />
        ))}
      </div>
      <p className="form-help">
        The agent polls the hosts of the groups and hosts you assign to this poller (Inventory, &quot;Polled by&quot;)
        over SNMP and ping, and sends the results here over HTTPS. It never receives SSH credentials.
      </p>
    </Modal>
  );
}

/** The failover select of a poller: central (default), a backup poller, or none. */
function FailoverSelect({
  id,
  value,
  pollers,
  selfId,
  disabled,
  onChange,
  ...aria
}: {
  id?: string;
  value: string;
  pollers: RemotePoller[];
  selfId: number | null;
  disabled?: boolean;
  onChange: (value: string) => void;
  'aria-label'?: string;
  'aria-describedby'?: string;
}) {
  return (
    <select
      id={id}
      className="form-select"
      value={value}
      disabled={disabled}
      onChange={(e) => onChange(e.target.value)}
      {...aria}
    >
      {failoverOptions(pollers, selfId).map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </select>
  );
}

function CreatePollerModal({
  pollers,
  onClose,
  onCreated,
}: {
  pollers: RemotePoller[];
  onClose: () => void;
  onCreated: (c: RemotePollerWithToken) => void;
}) {
  const create = useCreateRemotePoller();
  const id = useId();
  const formId = `${id}-form`;
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [failover, setFailover] = useState('central');
  const [touched, setTouched] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const nameError = touched ? validatePollerName(name) : undefined;

  const submit = () => {
    setTouched(true);
    if (validatePollerName(name)) return;
    setFailure(null);
    create.mutate(
      { name: name.trim(), description: description.trim(), ...parseFailover(failover) },
      { onSuccess: onCreated, onError: (e) => setFailure((e as Error).message) },
    );
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Add remote poller"
      footer={
        <ModalActions
          onClose={onClose}
          formId={formId}
          primaryLabel="Add poller"
          primaryBusy={create.isPending}
          primaryBusyLabel="Adding…"
        />
      }
    >
      <ModalForm id={formId} onSubmit={submit} disabled={create.isPending}>
        {failure && (
          <Callout tone="danger" title="The poller was not added">
            {failure} Check the name and try again.
          </Callout>
        )}
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-name`}>
            Name
          </label>
          <input
            id={`${id}-name`}
            className="form-input"
            value={name}
            maxLength={POLLER_NAME_MAX + 1}
            autoFocus
            aria-invalid={!!nameError}
            aria-describedby={`${id}-name-help ${id}-name-error`}
            onChange={(e) => setName(e.target.value)}
            onBlur={() => setTouched(true)}
          />
          <div className="form-help" id={`${id}-name-help`}>
            The site or building it polls, for example &quot;North campus&quot;.
          </div>
          <FieldError id={`${id}-name-error`}>{nameError}</FieldError>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-description`}>
            Description
          </label>
          <input
            id={`${id}-description`}
            className="form-input"
            value={description}
            maxLength={500}
            onChange={(e) => setDescription(e.target.value)}
          />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-failover`}>
            When it is offline
          </label>
          <FailoverSelect
            id={`${id}-failover`}
            value={failover}
            pollers={pollers}
            selfId={null}
            onChange={setFailover}
            aria-describedby={`${id}-failover-help`}
          />
          <div className="form-help" id={`${id}-failover-help`}>
            Who polls its hosts until it has checked in again for a full poll interval.
          </div>
        </div>
      </ModalForm>
    </Modal>
  );
}

function lastSeen(poller: RemotePoller): string {
  return poller.last_seen_at ? formatBackendDateTime(poller.last_seen_at) : 'Never';
}

/** Settings > Monitoring > Remote pollers: register, rotate, enable / disable and delete pollers. */
export function RemotePollersSection() {
  const { confirm, alert } = useDialogs();
  const query = useRemotePollers();
  const update = useUpdateRemotePoller();
  const rotate = useRotateRemotePollerToken();
  const remove = useDeleteRemotePoller();
  const pending = usePendingKeys<string>();
  const [creating, setCreating] = useState(false);
  const [pairing, setPairing] = useState<RemotePoller | null>(null);
  const [shown, setShown] = useState<RemotePollerWithToken | null>(null);

  const addButton = (
    <button type="button" className="btn btn-sm btn-secondary" onClick={() => setCreating(true)}>
      Add poller
    </button>
  );
  const rows = query.data?.pollers ?? [];

  const fail = (what: string, poller: RemotePoller, e: unknown) =>
    void alert({ message: `${what} '${poller.name}' failed: ${(e as Error).message} Try again.`, variant: 'error' });

  return (
    <SectionCard
      title="Remote pollers"
      actions={addButton}
      description={
        <>
          A remote poller runs at a remote site, polls the hosts assigned to it over SNMP and ping, and sends the
          results here. Assign a group or a host in its Inventory form (&quot;Polled by&quot;).{' '}
          <GuideLink guide="Remote-Pollers#set-up-a-poller">Poller setup guide</GuideLink>
        </>
      }
    >
      <div className="stack stack-sm">
        {query.isLoading && <LoadingState text="Loading pollers…" />}
        {query.isError && !query.data && <QueryError what="remote pollers" query={query} />}
        {query.data && rows.length === 0 && (
          <EmptyState
            compact
            message="No remote pollers yet."
            description="Add one for each site whose devices should be polled locally."
          />
        )}
        {rows.length > 0 && (
          <DataTable compact aria-label="Remote pollers">
            <thead>
              <tr>
                <th>Name</th>
                <th>State</th>
                <th>Failover</th>
                <th>Last seen</th>
                <th>Version</th>
                <th style={{ textAlign: 'right' }}>Hosts</th>
                <th style={{ textAlign: 'right' }}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((poller) => (
                <tr key={poller.id}>
                  <td>
                    {poller.name}
                    <div>
                      <button type="button" className="btn btn-sm btn-secondary" onClick={() => setPairing(poller)}>
                        Jobs: {poller.job_peer ? (poller.jobs_ready ? 'Ready' : 'Unavailable') : 'Off'}
                      </button>
                    </div>
                    <div className="form-help" style={{ margin: 0 }}>
                      {poller.description ? `${poller.description} · ` : ''}
                      <code>{poller.token_prefix}…</code>
                    </div>
                    {poller.last_error && (
                      <div className="form-help" style={{ margin: 0 }}>
                        Last error: {poller.last_error}
                      </div>
                    )}
                  </td>
                  <td>
                    <Badge tone={STATE_TONE[poller.state]} size="sm">
                      {STATE_LABEL[poller.state]}
                    </Badge>
                    {poller.failover && (
                      <div className="form-help" style={{ margin: 0, color: 'var(--warning)' }}>
                        Failed over: hosts {failoverTarget(poller.failover)}
                      </div>
                    )}
                  </td>
                  <td>
                    <FailoverSelect
                      aria-label={`Failover of ${poller.name}`}
                      value={failoverValue(poller)}
                      pollers={rows}
                      selfId={poller.id}
                      disabled={pending.isPending(`failover-${poller.id}`)}
                      onChange={(value) =>
                        void pending.run(`failover-${poller.id}`, async () => {
                          try {
                            await update.mutateAsync({ id: poller.id, ...parseFailover(value) });
                          } catch (e) {
                            fail('Setting the failover of', poller, e);
                          }
                        })
                      }
                    />
                  </td>
                  <td>
                    {lastSeen(poller)}
                    {poller.last_address && (
                      <div className="form-help" style={{ margin: 0 }}>
                        from {poller.last_address}
                      </div>
                    )}
                  </td>
                  <td>{poller.agent_version || '-'}</td>
                  <td style={{ textAlign: 'right' }}>{poller.host_count}</td>
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                    <BusyButton
                      className="btn btn-sm btn-secondary"
                      style={{ marginRight: '0.5rem' }}
                      busy={pending.isPending(`toggle-${poller.id}`)}
                      busyLabel={poller.enabled ? 'Disabling…' : 'Enabling…'}
                      onClick={() =>
                        pending.run(`toggle-${poller.id}`, async () => {
                          try {
                            await update.mutateAsync({ id: poller.id, enabled: !poller.enabled });
                          } catch (e) {
                            fail(poller.enabled ? 'Disabling' : 'Enabling', poller, e);
                          }
                        })
                      }
                    >
                      {poller.enabled ? 'Disable' : 'Enable'}
                    </BusyButton>
                    <BusyButton
                      className="btn btn-sm btn-secondary"
                      style={{ marginRight: '0.5rem' }}
                      busy={pending.isPending(`rotate-${poller.id}`)}
                      busyLabel="Rotating…"
                      onClick={async () => {
                        const agreed = await confirm({
                          title: 'Rotate token',
                          message: `Rotate the token of '${poller.name}'? Its agent stops working until it is given the new token.`,
                          confirmLabel: 'Rotate token',
                          confirmVariant: 'danger',
                        });
                        if (!agreed) return;
                        await pending.run(`rotate-${poller.id}`, async () => {
                          try {
                            setShown(await rotate.mutateAsync(poller.id));
                          } catch (e) {
                            fail('Rotating the token of', poller, e);
                          }
                        });
                      }}
                    >
                      Rotate token
                    </BusyButton>
                    <BusyButton
                      className="btn btn-sm btn-danger"
                      busy={pending.isPending(`delete-${poller.id}`)}
                      busyLabel="Deleting…"
                      onClick={async () => {
                        const agreed = await confirm({
                          title: 'Delete remote poller',
                          message: `Delete '${poller.name}'? Its token stops working at once and its ${poller.host_count} host(s) are polled centrally again. This cannot be undone.`,
                          confirmLabel: 'Delete poller',
                          confirmVariant: 'danger',
                        });
                        if (!agreed) return;
                        await pending.run(`delete-${poller.id}`, async () => {
                          try {
                            await remove.mutateAsync(poller.id);
                          } catch (e) {
                            fail('Deleting', poller, e);
                          }
                        });
                      }}
                    >
                      Delete
                    </BusyButton>
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        )}
        <Disclosure title="When a poller goes offline">
          <p className="form-help" style={{ margin: 0 }}>
            A poller that has not checked in for{' '}
            {query.data ? `${Math.round(query.data.offline_after_seconds / 60)} minutes` : 'a while'} raises a
            poller_offline alert, and its hosts fail over as its Failover setting says (central by default) until it
            has checked in again for a full poll interval. Hosts that wait for it are not reported down.
          </p>
        </Disclosure>
        {query.data?.allow_http && (
          <Callout tone="warning" title="Plain HTTP is allowed">
            PLEXUS_POLLER_ALLOW_HTTP is set: pollers may fetch SNMP credentials without TLS. Use it in a lab only.
          </Callout>
        )}
      </div>
      {pairing && <PollerJobsModal poller={pairing} onClose={() => setPairing(null)} />}
      {creating && (
        <CreatePollerModal
          pollers={rows}
          onClose={() => setCreating(false)}
          onCreated={(created) => {
            setCreating(false);
            setShown(created);
          }}
        />
      )}
      {shown && <PollerTokenModal created={shown} onClose={() => setShown(null)} />}
    </SectionCard>
  );
}
