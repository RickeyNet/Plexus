import { useMemo } from 'react';

import { useInterfaceTimeSeries } from '@/api/deviceDetail';
import { useProbes, type MemberType } from '@/api/serviceMonitoring';
import { FieldError } from '@/components/FieldError';
import { HostSelect } from '@/pages/Routing/RoutingParts';

import { MEMBER_GROUP_MAX, MEMBER_TYPE_LABELS, newMemberRow, SERVICE_MEMBERS_MAX, type MemberRow } from './services';

// The interface names of a host come from the same series the device page's
// Interfaces tab reads; the shortest range keeps the request small.
const INTERFACE_RANGE = '1h';

function InterfacePicker({
  id,
  hostId,
  value,
  invalid,
  onChange,
}: {
  id: string;
  hostId: number | null;
  value: string;
  invalid: boolean;
  onChange: (v: string) => void;
}) {
  const query = useInterfaceTimeSeries(hostId, INTERFACE_RANGE, hostId != null);
  const names = useMemo(() => {
    const rows = query.data?.latest ?? query.data?.data ?? query.data?.interfaces ?? [];
    const set = new Set<string>();
    for (const r of rows) if (r.if_name) set.add(r.if_name);
    return [...set].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
  }, [query.data]);

  if (hostId == null) {
    return <input id={id} className="form-input" value="" disabled placeholder="Choose a host first" aria-label="Interface" />;
  }
  if (names.length === 0) {
    // No interface samples for this host: the name is typed.
    return (
      <input
        id={id}
        className="form-input"
        aria-label="Interface"
        aria-invalid={invalid}
        placeholder={query.isPending ? 'Loading interfaces…' : 'Interface name, e.g. Gi1/0/1'}
        value={value}
        maxLength={128}
        onChange={(e) => onChange(e.target.value)}
      />
    );
  }
  const options = value && !names.includes(value) ? [value, ...names] : names;
  return (
    <select id={id} className="form-select" aria-label="Interface" aria-invalid={invalid} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">Choose an interface</option>
      {options.map((n) => <option key={n} value={n}>{n}</option>)}
    </select>
  );
}

/** The members of a service being added or edited: one row per member. */
export function ServiceMembersEditor({
  formId,
  rows,
  rowErrors,
  error,
  onChange,
}: {
  formId: string;
  rows: MemberRow[];
  rowErrors: Record<string, string>;
  error?: string;
  onChange: (rows: MemberRow[]) => void;
}) {
  const hasProbe = rows.some((r) => r.member_type === 'probe');
  const probes = useProbes(hasProbe);
  const probeList = probes.data?.probes ?? [];

  function update(key: string, patch: Partial<MemberRow>) {
    onChange(rows.map((r) => (r.key === key ? { ...r, ...patch } : r)));
  }

  return (
    <div className="form-group">
      <div className="form-label">Members</div>
      <div className="form-help" style={{ marginBottom: '0.5rem' }}>
        Members that share a redundancy group name are redundant with each other: the group is down only when all
        of them are down. Members with no group are each required.
      </div>
      {rows.length === 0 && <p className="text-muted" style={{ fontSize: '0.85em' }}>No members yet.</p>}
      {rows.map((r, i) => {
        const rid = `${formId}-member-${i}`;
        const err = rowErrors[r.key];
        return (
          <div key={r.key} className="card card-sm" style={{ marginBottom: '0.4rem' }}>
            <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', alignItems: 'flex-end' }}>
              <div style={{ flex: '0 0 8rem' }}>
                <label className="form-label" htmlFor={`${rid}-type`}>Type</label>
                <select
                  id={`${rid}-type`}
                  className="form-select"
                  value={r.member_type}
                  onChange={(e) => update(r.key, { member_type: e.target.value as MemberType, if_name: '', probe_id: null })}
                >
                  {(Object.keys(MEMBER_TYPE_LABELS) as MemberType[]).map((t) => (
                    <option key={t} value={t}>{MEMBER_TYPE_LABELS[t]}</option>
                  ))}
                </select>
              </div>
              {r.member_type !== 'probe' && (
                <div style={{ flex: '1 1 12rem' }}>
                  <label className="form-label" htmlFor={`${rid}-host`}>Host</label>
                  <HostSelect
                    id={`${rid}-host`}
                    value={r.host_id}
                    invalid={!!err && r.host_id == null}
                    onChange={(v) => update(r.key, { host_id: v, if_name: '' })}
                  />
                </div>
              )}
              {r.member_type === 'interface' && (
                <div style={{ flex: '1 1 10rem' }}>
                  <label className="form-label" htmlFor={`${rid}-if`}>Interface</label>
                  <InterfacePicker
                    id={`${rid}-if`}
                    hostId={r.host_id}
                    value={r.if_name}
                    invalid={!!err && !r.if_name.trim()}
                    onChange={(v) => update(r.key, { if_name: v })}
                  />
                </div>
              )}
              {r.member_type === 'probe' && (
                <div style={{ flex: '1 1 14rem' }}>
                  <label className="form-label" htmlFor={`${rid}-probe`}>Probe</label>
                  <select
                    id={`${rid}-probe`}
                    className="form-select"
                    value={r.probe_id ?? ''}
                    aria-invalid={!!err && r.probe_id == null}
                    disabled={probes.isPending}
                    onChange={(e) => update(r.key, { probe_id: e.target.value ? Number(e.target.value) : null })}
                  >
                    <option value="">{probes.isPending ? 'Loading probes…' : 'Choose a probe'}</option>
                    {probeList.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                  </select>
                </div>
              )}
              <div style={{ flex: '1 1 9rem' }}>
                <label className="form-label" htmlFor={`${rid}-group`}>Redundancy group</label>
                <input
                  id={`${rid}-group`}
                  className="form-input"
                  value={r.group_name}
                  maxLength={MEMBER_GROUP_MAX}
                  placeholder="None (required)"
                  onChange={(e) => update(r.key, { group_name: e.target.value })}
                />
              </div>
              <button
                type="button"
                className="btn btn-sm btn-secondary"
                aria-label={`Remove member ${i + 1}`}
                onClick={() => onChange(rows.filter((x) => x.key !== r.key))}
              >
                Remove
              </button>
            </div>
            <FieldError>{err}</FieldError>
          </div>
        );
      })}
      <button
        type="button"
        className="btn btn-sm btn-secondary"
        disabled={rows.length >= SERVICE_MEMBERS_MAX}
        onClick={() => onChange([...rows, newMemberRow()])}
      >
        + Add member
      </button>
      <FieldError>{error}</FieldError>
    </div>
  );
}
