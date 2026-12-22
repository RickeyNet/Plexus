import { useId, useState } from 'react';

import {
  useDeleteNewAddressRule,
  useNewAddressRules,
  useSaveNewAddressRule,
  type NewAddressRule,
  type NewAddressRuleSettings,
  type NewAddressScope,
} from '@/api/endpointTracking';
import { groupLabel, useHostOptions, useInventoryGroups } from '@/api/inventory';
import { Badge, SeverityBadge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { CheckList } from '@/components/CheckList';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { EmptyState } from '@/components/EmptyState';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { QueryError } from '@/components/QueryError';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { formatBackendDateTime } from '@/lib/datetime';

import { CheckRow, InputField, SeverityField } from './EndpointFields';
import { parseVlans, ruleScopeText, ruleSettings, ruleState } from './endpointTracking';

/** The rules that alert on an address never seen before. */
export function NewAddressRules({ canWrite }: { canWrite: boolean }) {
  const query = useNewAddressRules();
  const rules = query.data?.rules ?? [];
  const groups = useInventoryGroups(false, rules.some((r) => r.scope === 'groups'));
  const hosts = useHostOptions(rules.some((r) => r.scope === 'hosts'));
  const remove = useDeleteNewAddressRule();
  const confirmDelete = useConfirmDelete();
  const [editing, setEditing] = useState<NewAddressRule | 'new' | null>(null);
  const [now] = useState(() => Date.now());

  if (!query.data) return query.isError ? <QueryError what="the new-address rules" query={query} /> : <LoadingState />;
  if (!query.data.available)
    return (
      <EmptyState message="New-address rules are for users who see the whole inventory." />
    );

  const groupNames = new Map((groups.data ?? []).map((g) => [g.id, groupLabel(g)]));
  const hostNames = new Map((hosts.data ?? []).map((h) => [h.id, h.label]));
  const add = canWrite && (
    <button type="button" className="btn btn-sm btn-primary" onClick={() => setEditing('new')}>
      Add rule
    </button>
  );
  return (
    <>
      {rules.length === 0 ? (
        <EmptyState
          message="No rule looks for new addresses yet."
          description="A rule raises an alert when a MAC address is seen for the first time on the switches, groups or VLANs you choose."
          action={add}
        />
      ) : (
        <div className="glass-card card">
          {add && <div className="toolbar" style={{ justifyContent: 'flex-end' }}>{add}</div>}
          <DataTable aria-label="New-address rules">
            <thead>
              <tr>
                <th>Name</th>
                <th>Looks at</th>
                <th>State</th>
                <th>Severity</th>
                {canWrite && <th aria-label="Actions" />}
              </tr>
            </thead>
            <tbody>
              {rules.map((r) => {
                const state = ruleState(r, now);
                return (
                  <tr key={r.id}>
                    <td>{r.name}</td>
                    <td>
                      {ruleScopeText(r, r.scope === 'hosts' ? hostNames : groupNames)}
                      {r.skip_randomized && ', without private addresses'}
                    </td>
                    <td>
                      <Badge size="sm" tone={state.tone}>{state.label}</Badge>
                      {state.label === 'Learning' && ` until ${formatBackendDateTime(r.learn_until)}`}
                    </td>
                    <td><SeverityBadge size="sm" severity={r.severity} /></td>
                    {canWrite && (
                      <td style={{ whiteSpace: 'nowrap' }}>
                        <button
                          type="button"
                          className="btn btn-sm btn-secondary"
                          aria-label={`Edit ${r.name}`}
                          onClick={() => setEditing(r)}
                        >
                          Edit
                        </button>{' '}
                        <DeleteButton
                          aria-label={`Delete ${r.name}`}
                          onClick={() =>
                            void confirmDelete(
                              'new-address rule',
                              r.name,
                              () => remove.mutateAsync(r.id),
                              'Its open alerts are closed.',
                            )
                          }
                        />
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </DataTable>
        </div>
      )}
      {editing && <RuleModal rule={editing === 'new' ? null : editing} onClose={() => setEditing(null)} />}
    </>
  );
}

function RuleModal({ rule, onClose }: { rule: NewAddressRule | null; onClose: () => void }) {
  const fid = useId();
  const save = useSaveNewAddressRule();
  const [form, setForm] = useState<NewAddressRuleSettings>(() => ruleSettings(rule));
  const [vlanText, setVlanText] = useState(() => form.vlans.join(', '));
  const [learn, setLearn] = useState('24');
  const [tried, setTried] = useState(false);
  const groups = useInventoryGroups(false, form.scope === 'groups');
  const hosts = useHostOptions(form.scope === 'hosts');
  const set = (patch: Partial<NewAddressRuleSettings>) => setForm((f) => ({ ...f, ...patch }));

  const picks = form.scope === 'groups' || form.scope === 'hosts';
  const source = form.scope === 'hosts' ? hosts : groups;
  const items =
    form.scope === 'hosts'
      ? (hosts.data ?? []).map((h) => ({ id: h.id, name: h.label, notes: [h.group_name] }))
      : (groups.data ?? []).map((g) => ({ id: g.id, name: groupLabel(g) }));
  const vlans = parseVlans(vlanText);
  const learn_hours = learn.trim() === '' ? NaN : Number(learn);
  const learnOk = rule !== null || (Number.isInteger(learn_hours) && learn_hours >= 0 && learn_hours <= 720);
  const errors = {
    name: form.name.trim() ? '' : 'Enter a name.',
    scope:
      picks && form.scope_ids.length === 0
        ? `Choose at least one ${form.scope === 'groups' ? 'group' : 'device'}.`
        : '',
    vlans: vlans && vlans.length <= 200 ? '' : 'Enter up to 200 VLAN numbers from 1 to 4094, such as 10, 20-22.',
    learn: learnOk ? '' : 'Enter a whole number of hours from 0 to 720.',
  };

  function submit() {
    setTried(true);
    if (!vlans || Object.values(errors).some(Boolean)) return;
    save.mutate({ id: rule?.id, learn_hours, data: { ...form, vlans } }, { onSuccess: onClose });
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={rule ? `Edit ${rule.name}` : 'Add new-address rule'}
      footer={
        <ModalActions
          onClose={onClose}
          formId={fid}
          primaryLabel="Save rule"
          primaryBusy={save.isPending}
          primaryBusyLabel="Saving…"
        />
      }
    >
      <ModalForm id={fid} onSubmit={submit} disabled={save.isPending}>
        {save.error && <Callout tone="danger">The rule was not saved: {save.error.message}</Callout>}
        <InputField
          id={`${fid}-name`}
          label="Name"
          value={form.name}
          maxLength={120}
          error={tried ? errors.name : ''}
          onText={(name) => set({ name })}
        />
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-scope`}>Look at</label>
          <select
            id={`${fid}-scope`}
            className="form-select"
            value={form.scope}
            onChange={(e) => set({ scope: e.target.value as NewAddressScope, scope_ids: [] })}
          >
            <option value="all">Every switch and Meraki network</option>
            <option value="groups">Inventory groups</option>
            <option value="hosts">Devices</option>
            <option value="meraki">Every Meraki network</option>
          </select>
        </div>
        {picks && (
          <>
            <CheckList
              label={form.scope === 'groups' ? 'Inventory groups' : 'Devices'}
              items={items}
              selected={new Set(form.scope_ids)}
              onChange={(next) => set({ scope_ids: [...next] })}
              placeholder={source.isError ? 'The list could not be loaded.' : source.isPending ? 'Loading…' : undefined}
            />
            <FieldError>{tried && errors.scope ? errors.scope : null}</FieldError>
          </>
        )}
        <InputField
          id={`${fid}-vlans`}
          label="VLANs (empty for all)"
          value={vlanText}
          placeholder="10, 20-22"
          error={tried ? errors.vlans : ''}
          onText={setVlanText}
        />
        {!rule && (
          <InputField
            id={`${fid}-learn`}
            label="Learn without alerting for (hours)"
            type="number"
            min={0}
            max={720}
            value={learn}
            error={tried ? errors.learn : ''}
            help="Every address Plexus has already seen there is known from the start."
            onText={setLearn}
          />
        )}
        <CheckRow
          label="Skip private (random) addresses of phones and laptops"
          checked={form.skip_randomized}
          onChange={(skip_randomized) => set({ skip_randomized })}
        />
        <SeverityField id={`${fid}-severity`} value={form.severity} onChange={(severity) => set({ severity })} />
        <CheckRow label="Enabled" checked={form.enabled} onChange={(enabled) => set({ enabled })} />
      </ModalForm>
    </Modal>
  );
}
