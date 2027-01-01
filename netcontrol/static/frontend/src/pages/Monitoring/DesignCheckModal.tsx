import { useId, useMemo, useState, type ReactNode } from 'react';

import {
  designConflict,
  useCreateDesignCheck,
  useDesignCheckPreview,
  useUpdateDesignCheck,
  type DesignCheck,
  type DesignCheckChange,
  type DesignCheckKind,
} from '@/api/designChecks';
import { useDynamicGroups, type DynamicGroupMembers } from '@/api/dynamicGroups';
import { useInventoryGroupsFull } from '@/api/inventory';
import { Callout } from '@/components/Callout';
import { DeviceLink } from '@/components/DeviceLink';
import { useDialogs } from '@/components/DialogProvider-context';
import { GuideLink } from '@/components/GuideLink';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { useDebouncedValue } from '@/lib/useDebouncedValue';

import {
  DESIGN_FAMILIES,
  DESIGN_KINDS,
  DESIGN_SEVERITIES,
  EMPTY_DESIGN_CHECK_FORM,
  LEARNED,
  NOT_EVALUATED_KINDS,
  NOT_EVALUATED_NOTE,
  PAIR_COMPARE,
  ROUTING_PROTOCOLS,
  SAME_VALUES,
  SPLIT_BY,
  TRAFFIC_PROTOCOLS,
  bodyFromDesignCheckForm,
  changeFromDesignCheckForm,
  designKind,
  formFromDesignCheck,
  hasProtocol,
  hasSplit,
  isLinkKind,
  isTrafficKind,
  questionFromForm,
  questionKey,
  type DesignCheckForm,
} from './designChecks';
import { DesignSelectionField } from './DesignSelectionField';

const ROW = { display: 'flex', gap: '0.5rem', flexWrap: 'wrap' } as const;
const CHECKBOX = { display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em', marginBottom: '0.5rem' } as const;
const PREVIEW_ROWS = 20;

function Field({ id, label, hint, children }: { id: string; label: string; hint?: string; children: ReactNode }) {
  return (
    <div className="form-group" style={{ flex: '1 1 10rem' }}>
      <label className="form-label" htmlFor={id}>{label}</label>
      {children}
      {hint && <div id={`${id}-hint`} className="text-muted" style={{ fontSize: '0.78em', marginTop: '0.2rem' }}>{hint}</div>}
    </div>
  );
}

/** The devices one selection covers now. */
function PreviewDevices({ label, devices }: { label: string; devices: DynamicGroupMembers }) {
  return (
    <div style={{ flex: '1 1 14rem', minWidth: 0 }}>
      <div>
        <strong>{label}:</strong> {devices.count} device{devices.count === 1 ? '' : 's'}
        {devices.count > PREVIEW_ROWS ? `; the first ${PREVIEW_ROWS}` : ''}
      </div>
      {devices.hosts.length > 0 && (
        <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.1rem', maxHeight: 180, overflowY: 'auto' }}>
          {devices.hosts.slice(0, PREVIEW_ROWS).map((h) => (
            <li key={h.id}>
              <DeviceLink hostId={h.id} name={h.hostname} address={h.ip_address} />
              {h.group_name && <span className="text-muted"> · {h.group_name}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/**
 * Build a design check (check null) or edit one; mounted anew for each. The
 * devices of each selection are shown as they resolve now while the form is
 * filled in. A change is sent with the revision it was made from, so the
 * second of two users is told instead of overwriting the first.
 */
export function DesignCheckModal({ check, onClose }: { check: DesignCheck | null; onClose: () => void }) {
  const formId = useId();
  const create = useCreateDesignCheck();
  const update = useUpdateDesignCheck();
  const inventoryGroups = useInventoryGroupsFull(false);
  const dynamicGroups = useDynamicGroups();
  const { confirm } = useDialogs();
  const [form, setForm] = useState<DesignCheckForm>(() => (check ? formFromDesignCheck(check) : EMPTY_DESIGN_CHECK_FORM));
  const [saveError, setSaveError] = useState('');
  /** Someone else changed the check: this form no longer matches it. */
  const [stale, setStale] = useState(false);
  const saving = create.isPending || update.isPending;
  const field = (key: string) => `${formId}-${key}`;
  const kind = designKind(form.kind);

  const question = useMemo(() => questionFromForm(form), [form]);
  // The preview follows the form once it stops changing.
  const asked = useDebouncedValue(question.ok ? question.value : null, 400);
  const preview = useDesignCheckPreview(asked, asked ? questionKey(asked) : null);

  function patch(changes: Partial<DesignCheckForm>) {
    setForm((prev) => ({ ...prev, ...changes }));
  }

  function failed(err: Error) {
    setStale(designConflict(err)?.check !== undefined);
    setSaveError(err.message);
  }

  function sendChange(id: number, data: DesignCheckChange) {
    update.mutate({ id, data }, {
      onSuccess: onClose,
      onError: (err) => {
        const ends = designConflict(err)?.exceptions;
        if (ends === undefined) return failed(err);
        // The kind or its settings changed on a check with exceptions: they end with the change.
        void confirm({
          title: 'End the exceptions of this check',
          message: `This change alters what the check compares, so it ends ${ends} exception${ends === 1 ? '' : 's'} granted on it. Its results are dropped until the next run.`,
          confirmLabel: 'Save and end exceptions',
        }).then((ok) => {
          if (ok) sendChange(id, { ...data, end_exceptions: true });
        });
      },
    });
  }

  function save() {
    setSaveError('');
    if (!form.name.trim()) return setSaveError('Name: type a name');
    if (check) {
      const change = changeFromDesignCheckForm(check, form);
      if (!change.ok) return setSaveError(change.problem);
      if (Object.keys(change.value).length === 1) return onClose(); // only the revision: nothing changed
      return sendChange(check.id, change.value);
    }
    const body = bodyFromDesignCheckForm(form);
    if (!body.ok) return setSaveError(body.problem);
    create.mutate(body.value, { onSuccess: onClose, onError: failed });
  }

  const text = (key: 'pattern' | 'vlans' | 'network' | 'from_zone' | 'to_zone' | 'from_networks' | 'to_networks', label: string, hint?: string, required = false) => (
    <Field id={field(key)} label={label} hint={hint}>
      <input
        id={field(key)}
        className="form-input"
        value={form[key]}
        onChange={(e) => patch({ [key]: e.target.value })}
        required={required}
        maxLength={500}
        aria-describedby={hint ? `${field(key)}-hint` : undefined}
      />
    </Field>
  );
  const number = (key: 'min_links' | 'min_neighbors' | 'port' | 'interval_minutes' | 'max_age_hours', label: string, min: number, max: number, hint?: string) => (
    <Field id={field(key)} label={label} hint={hint}>
      <input
        id={field(key)}
        className="form-input"
        type="number"
        min={min}
        max={max}
        step="1"
        value={form[key]}
        onChange={(e) => patch({ [key]: e.target.value })}
        aria-describedby={hint ? `${field(key)}-hint` : undefined}
      />
    </Field>
  );
  const choice = (key: 'value' | 'split_by' | 'protocol' | 'learned' | 'traffic_protocol' | 'severity', label: string, options: readonly { value: string; label: string }[], hint?: string) => (
    <Field id={field(key)} label={label} hint={hint}>
      <select
        id={field(key)}
        className="form-select"
        value={form[key]}
        onChange={(e) => patch({ [key]: e.target.value } as Partial<DesignCheckForm>)}
        aria-describedby={hint ? `${field(key)}-hint` : undefined}
      >
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </Field>
  );
  const option = (key: 'one_end' | 'require_defined' | 'same_cost' | 'at_least_two' | 'alert_not_read' | 'enabled', label: string) => (
    <label style={CHECKBOX}>
      <input type="checkbox" checked={form[key]} onChange={(e) => patch({ [key]: e.target.checked })} />
      {label}
    </label>
  );
  const selections = { groups: inventoryGroups.data ?? [], dynamicGroups: dynamicGroups.data ?? [] };
  const hasPort = form.traffic_protocol === 'tcp' || form.traffic_protocol === 'udp';

  return (
    <Modal
      isOpen
      onClose={onClose}
      size="large"
      title={check ? 'Edit Design Check' : 'Create Design Check'}
      footer={
        <ModalActions
          onClose={onClose}
          formId={formId}
          primaryLabel={check ? 'Save Check' : 'Create Check'}
          primaryBusy={saving}
          primaryBusyLabel="Saving…"
          primaryDisabled={stale}
        />
      }
    >
      <ModalForm id={formId} onSubmit={save} disabled={saving || stale}>
        {saveError && (
          <Callout tone="danger">
            {saveError}
            {stale && ' Close this dialog and open the check again to see it as it is now.'}
          </Callout>
        )}
        <div style={ROW}>
          <Field id={field('name')} label="Name">
            <input id={field('name')} className="form-input" value={form.name} onChange={(e) => patch({ name: e.target.value })} required maxLength={100} autoFocus />
          </Field>
          <Field id={field('description')} label="Description (optional)">
            <input id={field('description')} className="form-input" value={form.description} onChange={(e) => patch({ description: e.target.value })} maxLength={500} />
          </Field>
        </div>

        <Field id={field('kind')} label="What to compare" hint={kind?.asks}>
          <select
            id={field('kind')}
            className="form-select"
            value={form.kind}
            onChange={(e) => patch({ kind: e.target.value as DesignCheckKind })}
            aria-describedby={`${field('kind')}-hint`}
          >
            {DESIGN_FAMILIES.map((family) => (
              <optgroup key={family} label={family}>
                {DESIGN_KINDS.filter((k) => k.family === family).map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
              </optgroup>
            ))}
          </select>
        </Field>
        {NOT_EVALUATED_KINDS.includes(form.kind) && <Callout tone="warning">{NOT_EVALUATED_NOTE}</Callout>}
        <p className="text-muted" style={{ fontSize: '0.85em', marginTop: 0 }}>
          A design check reads what Plexus has already collected; it sends nothing to a device.{' '}
          <GuideLink guide="Design-Checks#the-kinds">What each kind reads</GuideLink>
        </p>

        {isLinkKind(form.kind) && option('one_end', 'One end is enough: also compare a link with only one end among the devices chosen')}
        {form.kind === 'link_vlans' && option('require_defined', 'Also require the VLAN to be defined on both devices')}
        {form.kind === 'link_ospf' && option('same_cost', 'Same cost both ways')}
        {form.kind === 'gateway_group' && option('at_least_two', 'At least two devices: fail a virtual address only one device holds')}
        {form.kind === 'same_value' && (
          <div style={ROW}>
            {choice('value', 'Value compared', SAME_VALUES)}
            {form.value === 'config' &&
              text('pattern', 'Pattern', 'A regular expression with one capture group, such as ^ntp server (\\S+): the devices are compared on what it captures', true)}
          </div>
        )}
        {form.kind === 'root_in_set' && text('vlans', 'VLANs (optional)', 'VLAN numbers separated by commas; empty for every VLAN')}
        {hasSplit(form.kind) && choice('split_by', 'Split by', SPLIT_BY, 'One set of devices per value, each compared on its own')}
        {form.kind === 'linked_to' && number('min_links', 'Links needed', 1, 16, 'To this many different devices of the second selection')}
        {hasProtocol(form.kind) && (
          <div style={ROW}>
            {choice('protocol', 'Protocol', ROUTING_PROTOCOLS)}
            {form.kind === 'routing_neighbors' && number('min_neighbors', 'Neighbors needed', 0, 16, '0: a neighbor of every device of the second selection')}
          </div>
        )}
        {form.kind === 'route_path' && text('network', 'Network', 'A prefix such as 203.0.113.0/24, or default', true)}
        {form.kind === 'default_route' && choice('learned', 'Learned by', LEARNED)}
        {form.kind === 'pair_alike' && (
          <fieldset className="fieldset-plain form-group">
            <legend className="form-label">Compare the two members on</legend>
            <div style={ROW}>
              {PAIR_COMPARE.map((c) => (
                <label key={c.value} style={CHECKBOX}>
                  <input
                    type="checkbox"
                    checked={form.compare.includes(c.value)}
                    onChange={(e) => patch({ compare: e.target.checked ? [...form.compare, c.value] : form.compare.filter((v) => v !== c.value) })}
                  />
                  {c.label}
                </label>
              ))}
            </div>
          </fieldset>
        )}
        {isTrafficKind(form.kind) && (
          <>
            <div style={ROW}>
              {choice('traffic_protocol', 'Traffic', TRAFFIC_PROTOCOLS)}
              {hasPort && number('port', 'Port (optional)', 1, 65535)}
            </div>
            <div style={ROW}>
              {text('from_zone', 'From zone (optional)', 'Keeps the networks on an interface of this zone')}
              {text('from_networks', 'From networks (optional)', 'Prefixes separated by commas: keeps the networks inside them')}
            </div>
            <div style={ROW}>
              {text('to_zone', 'To zone (optional)')}
              {text('to_networks', 'To networks (optional)')}
            </div>
          </>
        )}

        <DesignSelectionField
          id={field('selection')}
          label={kind?.first ?? 'Devices compared'}
          value={form.selection}
          onChange={(selection) => patch({ selection })}
          {...selections}
        />
        {kind?.second !== undefined && (
          <DesignSelectionField
            id={field('second')}
            label={kind.second}
            value={form.second}
            onChange={(second) => patch({ second })}
            {...selections}
          />
        )}
        {form.kind === 'route_path' && (
          <DesignSelectionField
            id={field('backup')}
            label="Backup path through (optional)"
            hint="With devices chosen, each device checked must also hold a second path through one of them"
            value={form.backup}
            onChange={(backup) => patch({ backup })}
            optional
            {...selections}
          />
        )}

        <div className="form-group" aria-live="polite">
          <span className="form-label">Devices covered now</span>
          {!question.ok ? (
            <div className="text-muted">{question.problem}.</div>
          ) : preview.error ? (
            <Callout tone="warning">{(preview.error as Error).message}</Callout>
          ) : preview.data ? (
            <>
              <div style={{ ...ROW, gap: '1rem' }}>
                <PreviewDevices label={kind?.first ?? 'Devices compared'} devices={preview.data.devices} />
                {preview.data.second_devices && <PreviewDevices label={kind?.second ?? 'Second selection'} devices={preview.data.second_devices} />}
              </div>
              {preview.data.warnings.map((w) => <Callout key={w} tone="warning">{w}</Callout>)}
              {preview.isFetching && <div className="text-muted">Updating…</div>}
            </>
          ) : (
            <div className="text-muted">Checking…</div>
          )}
        </div>

        <div style={ROW}>
          {choice('severity', 'Severity', DESIGN_SEVERITIES)}
          {number('interval_minutes', 'Run every (min)', 0, 10080, 'At least 15; 0 to run it only by hand')}
          {number('max_age_hours', 'Oldest reading accepted (hours)', 1, 720, 'A device whose reading is older is not read, never failed')}
        </div>
        {option('alert_not_read', 'Also alert on missing data: devices that could not be read raise the alert too')}
        {option('enabled', 'Enabled')}
      </ModalForm>
    </Modal>
  );
}
