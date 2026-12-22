// Settings > Notifications: escalation policies (steps of channels and an
// on-call rotation, repeated while an alert stays unacknowledged) and the
// on-call rotations their steps name.
import { useId, useState } from 'react';

import {
  type EscalationPolicy,
  type OncallRotation,
  useDeleteEscalationPolicy,
  useDeleteOncallRotation,
  useEscalationPolicies,
  useSaveEscalationPolicy,
  useSaveOncallRotation,
} from '@/api/escalation';
import type { NotificationChannel } from '@/api/settings';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { DataTable } from '@/components/DataTable';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { GuideLink } from '@/components/GuideLink';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';

import {
  type PolicyDraft,
  policyBody,
  policyDraft,
  type RotationDraft,
  rotationBody,
  rotationDraft,
  stepsSummary,
} from './escalationPolicies';
import { NoticeCallout } from './DeliveryTargets';
import { SectionCard } from './SectionCard';
import type { FormStatus } from './StatusLine';

interface Props {
  channels: NotificationChannel[];
}

export function EscalationPoliciesSection({ channels }: Props) {
  const { confirm } = useDialogs();
  const query = useEscalationPolicies();
  const deletePolicy = useDeleteEscalationPolicy();
  const deleteRotation = useDeleteOncallRotation();
  const [policyEditor, setPolicyEditor] = useState<PolicyDraft | null>(null);
  const [rotationEditor, setRotationEditor] = useState<RotationDraft | null>(null);
  const [notice, setNotice] = useState<FormStatus | null>(null);

  const policies = query.data?.policies ?? [];
  const rotations = query.data?.rotations ?? [];
  const channelName = (id: string) => channels.find((c) => c.id === id)?.name || id;
  const rotationName = (id: number) => rotations.find((r) => r.id === id)?.name || `#${id}`;

  const removePolicy = async (p: EscalationPolicy) => {
    if (
      !(await confirm({
        title: 'Delete escalation policy',
        message: `Delete escalation policy "${p.name}"? Rules that name it follow the default policy.`,
        confirmLabel: 'Delete',
      }))
    )
      return;
    deletePolicy.mutate(p.id, {
      onSuccess: () => setNotice({ kind: 'success', message: `Escalation policy ${p.name} deleted.` }),
      onError: (err) => setNotice({ kind: 'error', message: `Failed to delete the policy: ${err.message}` }),
    });
  };

  const removeRotation = async (r: OncallRotation) => {
    if (
      !(await confirm({
        title: 'Delete on-call rotation',
        message: `Delete on-call rotation "${r.name}"?`,
        confirmLabel: 'Delete',
      }))
    )
      return;
    deleteRotation.mutate(r.id, {
      onSuccess: () => setNotice({ kind: 'success', message: `On-call rotation ${r.name} deleted.` }),
      onError: (err) => setNotice({ kind: 'error', message: `Failed to delete the rotation: ${err.message}` }),
    });
  };

  let body;
  if (query.isError && !query.data) {
    body = <QueryError what="escalation policies" query={query} />;
  } else if (!query.data) {
    body = <LoadingState />;
  } else {
    body = (
      <div className="stack">
        <NoticeCallout notice={notice} onDismiss={() => setNotice(null)} />
        {policies.length === 0 ? (
          <EmptyState
            compact
            message="No escalation policies. An alert is announced once, on its rule's channels or the default ones."
          />
        ) : (
          <DataTable compact aria-label="Escalation policies">
            <thead>
              <tr>
                <th>Name</th>
                <th>Steps</th>
                <th>Repeats</th>
                <th>Rules</th>
                <th>State</th>
                <th aria-label="Actions"></th>
              </tr>
            </thead>
            <tbody>
              {policies.map((p) => (
                <tr key={p.id}>
                  <td>
                    {p.name}{' '}
                    {p.is_default && (
                      <Badge tone="info" size="sm">
                        Default
                      </Badge>
                    )}
                  </td>
                  <td>{stepsSummary(p, channelName, rotationName)}</td>
                  <td>{p.repeat_count > 0 ? `${p.repeat_count}× after ${p.repeat_after_minutes} min` : 'None'}</td>
                  <td>{p.rule_count ?? 0}</td>
                  <td>
                    <Badge tone={p.enabled ? 'success' : 'info'} size="sm">
                      {p.enabled ? 'Enabled' : 'Disabled'}
                    </Badge>
                  </td>
                  <td style={{ whiteSpace: 'nowrap' }}>
                    <button className="btn btn-sm btn-secondary" onClick={() => setPolicyEditor(policyDraft(p))}>
                      Edit
                    </button>{' '}
                    <button
                      className="btn btn-sm btn-danger"
                      aria-label={`Delete escalation policy ${p.name}`}
                      onClick={() => void removePolicy(p)}
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        )}

        <div className="toolbar">
          <h4 className="section-title" style={{ margin: 0 }}>
            On-call rotations
          </h4>
          <span className="toolbar-spacer" />
          <button
            className="btn btn-sm btn-secondary"
            disabled={channels.length === 0}
            onClick={() => setRotationEditor(rotationDraft())}
          >
            Add Rotation
          </button>
        </div>
        {rotations.length === 0 ? (
          <EmptyState compact message="No on-call rotations. A policy step can page whoever is on call." />
        ) : (
          <DataTable compact aria-label="On-call rotations">
            <thead>
              <tr>
                <th>Name</th>
                <th>Members</th>
                <th>Shift</th>
                <th>On call now</th>
                <th>Next handover</th>
                <th aria-label="Actions"></th>
              </tr>
            </thead>
            <tbody>
              {rotations.map((r) => (
                <tr key={r.id}>
                  <td>{r.name}</td>
                  <td>{r.members.map((m) => m.name).join(', ')}</td>
                  <td>{r.shift_hours} h</td>
                  <td>{r.oncall ? `${r.oncall.name} (${channelName(r.oncall.channel_id)})` : '-'}</td>
                  <td>{formatBackendDateTime(r.next_handover_at)}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>
                    <button className="btn btn-sm btn-secondary" onClick={() => setRotationEditor(rotationDraft(r))}>
                      Edit
                    </button>{' '}
                    <button
                      className="btn btn-sm btn-danger"
                      aria-label={`Delete on-call rotation ${r.name}`}
                      onClick={() => void removeRotation(r)}
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        )}
      </div>
    );
  }

  return (
    <SectionCard
      title="Escalation policies"
      description={
        <>
          Who else hears about an alert, and when, while nobody acknowledges it: steps of channels and
          the person on call, repeated if you choose.{' '}
          <GuideLink guide="Alert-Notification-Channels#escalation-policies">Escalation policies</GuideLink>
        </>
      }
      actions={
        <button
          className="btn btn-sm btn-primary"
          disabled={channels.length === 0}
          title={channels.length === 0 ? 'Add a notification channel first' : undefined}
          onClick={() => setPolicyEditor(policyDraft())}
        >
          Add Policy
        </button>
      }
    >
      {body}
      {policyEditor && (
        <PolicyEditor
          initial={policyEditor}
          channels={channels}
          rotations={rotations}
          onClose={() => setPolicyEditor(null)}
          onSaved={(name) => {
            setPolicyEditor(null);
            setNotice({ kind: 'success', message: `Escalation policy ${name} saved.` });
          }}
        />
      )}
      {rotationEditor && (
        <RotationEditor
          initial={rotationEditor}
          channels={channels}
          onClose={() => setRotationEditor(null)}
          onSaved={(name) => {
            setRotationEditor(null);
            setNotice({ kind: 'success', message: `On-call rotation ${name} saved.` });
          }}
        />
      )}
    </SectionCard>
  );
}

interface PolicyEditorProps {
  initial: PolicyDraft;
  channels: NotificationChannel[];
  rotations: OncallRotation[];
  onClose: () => void;
  onSaved: (name: string) => void;
}

function PolicyEditor({ initial, channels, rotations, onClose, onSaved }: PolicyEditorProps) {
  const formId = useId();
  const save = useSaveEscalationPolicy();
  const [draft, setDraft] = useState(initial);
  const setStep = (i: number, patch: Partial<PolicyDraft['steps'][number]>) =>
    setDraft({ ...draft, steps: draft.steps.map((s, j) => (j === i ? { ...s, ...patch } : s)) });

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const body = policyBody(draft);
    save.mutate({ id: draft.id, data: body }, { onSuccess: () => onSaved(body.name) });
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={draft.id ? 'Edit escalation policy' : 'Add escalation policy'}
      size="large"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <BusyButton type="submit" form={formId} className="btn btn-primary" busy={save.isPending}>
            Save Policy
          </BusyButton>
        </>
      }
    >
      <form id={formId} className="stack" onSubmit={submit}>
        {save.isError && <div className="form-error">{save.error.message}</div>}
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-name`}>Name</label>
          <input
            id={`${formId}-name`}
            className="form-input"
            value={draft.name}
            required
            maxLength={200}
            onChange={(e) => setDraft({ ...draft, name: e.target.value })}
          />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-description`}>Description</label>
          <input
            id={`${formId}-description`}
            className="form-input"
            value={draft.description}
            maxLength={2000}
            onChange={(e) => setDraft({ ...draft, description: e.target.value })}
          />
        </div>
        {draft.steps.map((s, i) => (
          <fieldset key={i} className="card-inset stack stack-sm">
            <legend className="form-label">Step {i + 1}</legend>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-after-${i}`}>
                Minutes after the alert is raised
              </label>
              <input
                id={`${formId}-after-${i}`}
                className="form-input"
                type="number"
                min={0}
                max={10080}
                required
                value={s.after}
                onChange={(e) => setStep(i, { after: e.target.value })}
              />
            </div>
            <div role="group" aria-label={`Step ${i + 1} channels`} style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem' }}>
              {channels.map((c) => (
                <label key={c.id} style={{ display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
                  <input
                    type="checkbox"
                    checked={s.channelIds.includes(c.id)}
                    onChange={(e) =>
                      setStep(i, {
                        channelIds: e.target.checked ? [...s.channelIds, c.id] : s.channelIds.filter((x) => x !== c.id),
                      })
                    }
                  />
                  {c.name || c.id}
                </label>
              ))}
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-rotation-${i}`}>And whoever is on call in</label>
              <select
                id={`${formId}-rotation-${i}`}
                className="form-select"
                value={s.rotationId}
                onChange={(e) => setStep(i, { rotationId: e.target.value })}
              >
                <option value="">No rotation</option>
                {rotations.map((r) => (
                  <option key={r.id} value={r.id}>{r.name}</option>
                ))}
              </select>
            </div>
            {draft.steps.length > 1 && (
              <div>
                <button
                  type="button"
                  className="btn btn-sm btn-secondary"
                  onClick={() => setDraft({ ...draft, steps: draft.steps.filter((_, j) => j !== i) })}
                >
                  Remove Step {i + 1}
                </button>
              </div>
            )}
          </fieldset>
        ))}
        {draft.steps.length < 10 && (
          <div>
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              onClick={() => {
                const last = draft.steps[draft.steps.length - 1];
                const after = String((parseInt(last?.after ?? '0', 10) || 0) + 15);
                setDraft({ ...draft, steps: [...draft.steps, { after, channelIds: [], rotationId: '' }] });
              }}
            >
              Add Step
            </button>
          </div>
        )}
        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-repeat`}>Repeat the steps (times)</label>
            <input
              id={`${formId}-repeat`}
              className="form-input"
              type="number"
              min={0}
              max={10}
              value={draft.repeatCount}
              onChange={(e) => setDraft({ ...draft, repeatCount: e.target.value })}
            />
          </div>
          {parseInt(draft.repeatCount, 10) > 0 && (
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-repeat-after`}>Minutes after the last step</label>
              <input
                id={`${formId}-repeat-after`}
                className="form-input"
                type="number"
                min={1}
                max={10080}
                required
                value={draft.repeatAfter}
                onChange={(e) => setDraft({ ...draft, repeatAfter: e.target.value })}
              />
            </div>
          )}
        </div>
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
          <input
            type="checkbox"
            checked={draft.isDefault}
            onChange={(e) => setDraft({ ...draft, isDefault: e.target.checked })}
          />
          Default policy: followed by every alert whose rule names no policy
        </label>
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
          <input type="checkbox" checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} />
          Enabled
        </label>
      </form>
    </Modal>
  );
}

interface RotationEditorProps {
  initial: RotationDraft;
  channels: NotificationChannel[];
  onClose: () => void;
  onSaved: (name: string) => void;
}

function RotationEditor({ initial, channels, onClose, onSaved }: RotationEditorProps) {
  const formId = useId();
  const save = useSaveOncallRotation();
  const [draft, setDraft] = useState(initial);
  const setMember = (i: number, patch: Partial<RotationDraft['members'][number]>) =>
    setDraft({ ...draft, members: draft.members.map((m, j) => (j === i ? { ...m, ...patch } : m)) });

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const body = rotationBody(draft);
    save.mutate({ id: draft.id, data: body }, { onSuccess: () => onSaved(body.name) });
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={draft.id ? 'Edit on-call rotation' : 'Add on-call rotation'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <BusyButton type="submit" form={formId} className="btn btn-primary" busy={save.isPending}>
            Save Rotation
          </BusyButton>
        </>
      }
    >
      <form id={formId} className="stack" onSubmit={submit}>
        {save.isError && <div className="form-error">{save.error.message}</div>}
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-name`}>Name</label>
          <input
            id={`${formId}-name`}
            className="form-input"
            value={draft.name}
            required
            maxLength={200}
            onChange={(e) => setDraft({ ...draft, name: e.target.value })}
          />
        </div>
        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-shift`}>Shift length (hours)</label>
            <input
              id={`${formId}-shift`}
              className="form-input"
              type="number"
              min={1}
              max={2160}
              required
              value={draft.shiftHours}
              onChange={(e) => setDraft({ ...draft, shiftHours: e.target.value })}
            />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-starts`}>First handover (UTC)</label>
            <input
              id={`${formId}-starts`}
              className="form-input"
              type="datetime-local"
              required
              value={draft.startsAt}
              onChange={(e) => setDraft({ ...draft, startsAt: e.target.value })}
            />
          </div>
        </div>
        <span className="form-label">Members, in turn order</span>
        {draft.members.map((m, i) => (
          <div key={i} style={{ display: 'flex', gap: '0.5rem', alignItems: 'flex-end', flexWrap: 'wrap' }}>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-member-${i}`}>Name</label>
              <input
                id={`${formId}-member-${i}`}
                className="form-input"
                value={m.name}
                required
                maxLength={100}
                onChange={(e) => setMember(i, { name: e.target.value })}
              />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-member-channel-${i}`}>Reached on</label>
              <select
                id={`${formId}-member-channel-${i}`}
                className="form-select"
                value={m.channelId}
                required
                onChange={(e) => setMember(i, { channelId: e.target.value })}
              >
                <option value="">Choose a channel</option>
                {channels.map((c) => (
                  <option key={c.id} value={c.id}>{c.name || c.id}</option>
                ))}
              </select>
            </div>
            {draft.members.length > 1 && (
              <div className="form-group">
                <button
                  type="button"
                  className="btn btn-sm btn-secondary"
                  aria-label={`Remove member ${i + 1}`}
                  onClick={() => setDraft({ ...draft, members: draft.members.filter((_, j) => j !== i) })}
                >
                  Remove
                </button>
              </div>
            )}
          </div>
        ))}
        <div>
          <button
            type="button"
            className="btn btn-sm btn-secondary"
            onClick={() => setDraft({ ...draft, members: [...draft.members, { name: '', channelId: '' }] })}
          >
            Add Member
          </button>
        </div>
      </form>
    </Modal>
  );
}
