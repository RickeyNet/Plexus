import { useId, useState, type FormEvent } from 'react';

import { Callout } from '@/components/Callout';
import { DeleteButton } from '@/components/DeleteButton';
import { EmptyState } from '@/components/EmptyState';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { useDialogs } from '@/components/DialogProvider-context';
import { useAuthStatus } from '@/api/auth';
import { groupLabel, useHostOptions, useInventoryGroupsFull } from '@/api/inventory';
import {
  useCreateSlaTarget,
  useDeleteSlaTarget,
  useEvaluateSla,
  useSlaTargets,
  useUpdateSlaTarget,
  type SlaTarget,
  type SlaTargetCreate,
} from '@/api/monitoring';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { providerLabel } from '@/pages/Topology/helpers';

import { ScopeLabel } from './ScopeLabel';
import { INTEGRATION_PROVIDERS, slaTargetScopeLabel, targetEntityTypes, type TargetScope } from './slaTargetScope';

// SLA targets are configuration (Monitoring -> Configure -> SLA Targets). The
// server evaluates every enabled target over its window after each hourly
// rollup (a group target covers the group's sub-groups too); the SLA tab
// reports the result, and a warn or breach opens an alert. A target of an
// integration covers the entities that integration's collections track
// (gateway uplinks, tunnels...) instead of inventory hosts.

const DEFAULT_WINDOW_DAYS = 30;

const METRIC_LABELS: Record<string, string> = {
  uptime: 'Uptime %',
  latency: 'Latency (ms)',
  jitter: 'Jitter (ms)',
  packet_loss: 'Packet Loss %',
};

export function SlaTargetsTab() {
  const targetsQuery = useSlaTargets();
  const targets = targetsQuery.data ?? [];
  const { confirm, alert } = useDialogs();
  const deleteMut = useDeleteSlaTarget();
  const evaluateMut = useEvaluateSla();
  const isAdmin = useAuthStatus().data?.role === 'admin';
  const [editing, setEditing] = useState<SlaTarget | null>(null);
  const [creating, setCreating] = useState(false);
  const deleting = usePendingKeys<number>();

  function handleEvaluate() {
    evaluateMut.mutate(undefined, {
      onSuccess: (r) => {
        const e = r.evaluation;
        const topo = r.topology_evaluation;
        const topoText = topo?.evaluated
          ? ` On integrations: ${topo.evaluated} evaluated, ${topo.met} met, ${topo.warn} warning, ${topo.breach} breach, ${topo.no_data} no data, ${topo.alerts} alerts raised.`
          : '';
        void alert(`Evaluated ${e.evaluated} target/device pairs: ${e.met} met, ${e.warn} warning, ${e.breach} breach, ${e.no_data} no data. ${e.alerts} alerts raised.${topoText}`);
      },
      onError: (e) => { void alert({ message: (e as Error).message, variant: 'error' }); },
    });
  }

  async function handleDelete(t: SlaTarget) {
    if (!(await confirm({ title: 'Delete SLA target', message: `Delete SLA target '${t.name}'?`, confirmLabel: 'Delete' }))) return;
    await deleting.run(t.id, async () => {
      try {
        await deleteMut.mutateAsync(t.id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  return (
    <div>
      <div className="toolbar" style={{ justifyContent: 'flex-end' }}>
        {isAdmin && (
          <button className="btn btn-secondary" onClick={handleEvaluate} disabled={evaluateMut.isPending}>
            {evaluateMut.isPending ? 'Evaluating…' : 'Evaluate Now'}
          </button>
        )}
        <button className="btn btn-primary" onClick={() => setCreating(true)}>+ New Target</button>
      </div>
      {targetsQuery.error && !targetsQuery.data ? (
        <QueryError what="SLA targets" query={targetsQuery} />
      ) : targetsQuery.isPending ? (
        <LoadingState />
      ) : targets.length === 0 ? (
        <EmptyState message="No SLA targets defined" />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          {targets.map((t) => {
            return (
              <div key={t.id} className="card card-sm">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.5rem' }}>
                  <div>
                    <strong>{t.name}</strong>
                    {!t.enabled && <span className="text-muted" style={{ fontSize: '0.8em', marginLeft: '0.5rem' }}>(disabled)</span>}
                  </div>
                  <div style={{ display: 'flex', gap: '0.4rem' }}>
                    <button className="btn btn-sm btn-secondary" onClick={() => setEditing(t)}>Edit</button>
                    <DeleteButton busy={deleting.isPending(t.id)} onClick={() => void handleDelete(t)} />
                  </div>
                </div>
                <div style={{ display: 'flex', gap: '1.5rem', marginTop: '0.5rem', fontSize: '0.9em', flexWrap: 'wrap' }}>
                  <div><span className="text-muted">Metric:</span> {METRIC_LABELS[t.metric] ?? t.metric}</div>
                  <div><span className="text-muted">Target:</span> <strong style={{ color: 'var(--success)' }}>{t.target_value}</strong></div>
                  <div><span className="text-muted">Warning:</span> <strong style={{ color: 'var(--warning)' }}>{t.warning_value}</strong></div>
                  <div><span className="text-muted">Window:</span> {t.window_days ?? DEFAULT_WINDOW_DAYS} days</div>
                  <div>
                    <span className="text-muted">Scope:</span>{' '}
                    {t.provider ? (
                      slaTargetScopeLabel(t)
                    ) : (
                      <ScopeLabel hostId={t.host_id} hostName={t.host_name} groupName={t.group_name} everything="Global" />
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Mounted only while open so its inventory query does not run behind a closed modal. */}
      {(creating || editing) && (
        <SlaTargetFormModal
          key={editing?.id ?? 'new'}
          target={editing}
          onClose={() => { setEditing(null); setCreating(false); }}
        />
      )}
    </div>
  );
}

// The parent mounts this per open, keyed by target, so the form starts from the target each time.
function SlaTargetFormModal({ target, onClose }: { target: SlaTarget | null; onClose: () => void }) {
  const formId = useId();
  const createMut = useCreateSlaTarget();
  const updateMut = useUpdateSlaTarget();
  const groups = useInventoryGroupsFull(true);
  const hosts = useHostOptions();

  const [name, setName] = useState(target?.name ?? '');
  const [metric, setMetric] = useState(target?.metric ?? 'uptime');
  const [targetValue, setTargetValue] = useState(target ? String(target.target_value) : '99.9');
  const [warningValue, setWarningValue] = useState(target ? String(target.warning_value) : '99.0');
  const [windowDays, setWindowDays] = useState(String(target?.window_days ?? DEFAULT_WINDOW_DAYS));
  const [scope, setScope] = useState<TargetScope>(() => {
    if (target?.provider) return 'integration';
    if (target?.host_id != null) return 'host';
    if (target?.group_id != null) return 'group';
    return 'global';
  });
  const [groupId, setGroupId] = useState(
    target && !target.provider && target.host_id == null && target.group_id != null ? String(target.group_id) : '',
  );
  const [hostId, setHostId] = useState(
    target && !target.provider && target.host_id != null ? String(target.host_id) : '',
  );
  const [provider, setProvider] = useState(target?.provider ?? '');
  const uptimeOnly = scope === 'integration' && provider === 'cisco_aci';
  const [entityType, setEntityType] = useState(target?.entity_type ?? '');
  const [providerError, setProviderError] = useState('');
  const [nameError, setNameError] = useState('');
  const [windowError, setWindowError] = useState('');
  const [saveError, setSaveError] = useState('');

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaveError('');
    const days = parseInt(windowDays, 10);
    const nameErr = name.trim() ? '' : 'Name is required';
    const windowErr = !Number.isFinite(days) || days < 1 || days > 365 ? 'Window must be 1 to 365 days' : '';
    const providerErr = scope === 'integration' && !provider ? 'Select an integration' : '';
    setNameError(nameErr);
    setWindowError(windowErr);
    setProviderError(providerErr);
    if (nameErr || windowErr || providerErr) return;
    const data: SlaTargetCreate = {
      name: name.trim(),
      metric,
      target_value: parseFloat(targetValue) || 0,
      warning_value: parseFloat(warningValue) || 0,
      window_days: days,
      host_id: scope === 'host' ? (Number.isFinite(parseInt(hostId, 10)) ? parseInt(hostId, 10) : null) : null,
      group_id: scope === 'group' ? (Number.isFinite(parseInt(groupId, 10)) ? parseInt(groupId, 10) : null) : null,
      provider: scope === 'integration' ? provider : '',
      entity_type: scope === 'integration' ? entityType : '',
    };
    if (target) {
      updateMut.mutate({ id: target.id, data }, {
        onSuccess: onClose,
        onError: (e) => { setSaveError((e as Error).message); },
      });
    } else {
      createMut.mutate(data, {
        onSuccess: onClose,
        onError: (e) => { setSaveError((e as Error).message); },
      });
    }
  }

  const pending = createMut.isPending || updateMut.isPending;

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={target ? 'Edit SLA Target' : 'New SLA Target'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={pending}>
            {pending ? 'Saving…' : 'Save'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-name`}>Name</label>
          <input
            id={`${formId}-name`}
            className="form-input"
            value={name}
            onChange={(e) => { setName(e.target.value); setNameError(''); }}
            aria-invalid={!!nameError}
            required
          />
          <FieldError>{nameError}</FieldError>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-metric`}>Metric</label>
          <select id={`${formId}-metric`} className="form-select" disabled={uptimeOnly} value={metric} onChange={(e) => setMetric(e.target.value)}>
            <option value="uptime">Uptime %</option>
            <option value="latency">Latency (ms)</option>
            <option value="jitter">Jitter (ms)</option>
            <option value="packet_loss">Packet Loss %</option>
          </select>
        </div>
        <div style={{ display: 'flex', gap: '0.5rem' }}>
          <div className="form-group" style={{ flex: 1 }}>
            <label className="form-label" htmlFor={`${formId}-target`}>Target</label>
            <input id={`${formId}-target`} className="form-input" type="number" step="0.01" value={targetValue} onChange={(e) => setTargetValue(e.target.value)} />
          </div>
          <div className="form-group" style={{ flex: 1 }}>
            <label className="form-label" htmlFor={`${formId}-warning`}>Warning</label>
            <input id={`${formId}-warning`} className="form-input" type="number" step="0.01" value={warningValue} onChange={(e) => setWarningValue(e.target.value)} />
          </div>
          <div className="form-group" style={{ flex: 1 }}>
            <label className="form-label" htmlFor={`${formId}-window`}>Window (days)</label>
            <input
              id={`${formId}-window`}
              className="form-input"
              type="number"
              min={1}
              max={365}
              step={1}
              value={windowDays}
              onChange={(e) => { setWindowDays(e.target.value); setWindowError(''); }}
              aria-invalid={!!windowError}
            />
            <FieldError>{windowError}</FieldError>
          </div>
        </div>
        <div className="text-muted" style={{ fontSize: '0.8em', marginTop: '-0.5rem', marginBottom: '0.75rem' }}>
          {metric === 'uptime'
            ? 'Met at or above Target, Warning at or above Warning, Breach below it.'
            : 'Met at or below Target, Warning at or below Warning, Breach above it.'}
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-scope`}>Scope</label>
          <select id={`${formId}-scope`} className="form-select" value={scope} onChange={(e) => {
            setScope(e.target.value as TargetScope);
            if (e.target.value === 'integration' && provider === 'cisco_aci') setMetric('uptime');
          }}>
            <option value="global">Global (all devices)</option>
            <option value="group">Group</option>
            <option value="host">Device</option>
            <option value="integration">Integration (gateways, tunnels, sites...)</option>
          </select>
        </div>
        {scope === 'integration' && (
          <>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-provider`}>Integration</label>
              <select
                id={`${formId}-provider`}
                className="form-select"
                value={provider}
                onChange={(e) => {
                  setProvider(e.target.value);
                  if (e.target.value === 'cisco_aci') setMetric('uptime');
                  setProviderError('');
                  if (!targetEntityTypes(e.target.value)[entityType]) setEntityType('');
                }}
                aria-invalid={!!providerError}
              >
                <option value="">Select integration…</option>
                {INTEGRATION_PROVIDERS.map((p) => (
                  <option key={p} value={p}>{providerLabel(p)}</option>
                ))}
              </select>
              <FieldError>{providerError}</FieldError>
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-entity-type`}>Applies to</label>
              <select id={`${formId}-entity-type`} className="form-select" value={entityType} onChange={(e) => setEntityType(e.target.value)}>
                <option value="">Everything the integration tracks</option>
                {Object.entries(targetEntityTypes(provider)).map(([value, label]) => (
                  <option key={value} value={value}>{label}</option>
                ))}
              </select>
              <div className="text-muted" style={{ fontSize: '0.8em', marginTop: '0.25rem' }}>
                {uptimeOnly
                  ? 'Cisco ACI supports uptime targets for devices and connections. Use metric rules for health scores.'
                  : 'Latency, jitter and packet loss are available when reported for OPNsense gateways, Cato WAN links, Meraki AutoVPN tunnels and Cisco Catalyst SD-WAN tunnels. Meraki uplinks report latency and loss only. Other targets for these metrics show no data.'}
              </div>
            </div>
          </>
        )}
        {scope === 'group' && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-group`}>Group</label>
            <select id={`${formId}-group`} className="form-select" value={groupId} onChange={(e) => setGroupId(e.target.value)}>
              <option value="">Select group…</option>
              {(groups.data ?? []).map((g) => (
                <option key={g.id} value={g.id}>{groupLabel(g)}</option>
              ))}
            </select>
          </div>
        )}
        {scope === 'host' && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-host`}>Device</label>
            <select id={`${formId}-host`} className="form-select" value={hostId} onChange={(e) => setHostId(e.target.value)}>
              <option value="">Select device…</option>
              {(hosts.data ?? []).map((h) => (
                <option key={h.id} value={h.id}>{h.hostname} ({h.group_name})</option>
              ))}
            </select>
          </div>
        )}
      </form>
    </Modal>
  );
}
