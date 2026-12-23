import { FormEvent, type ReactNode, useId, useMemo, useState } from 'react';

import { useAuthStatus, useIsAdmin } from '@/api/auth';
import {
  type CustomField,
  type ObjectRef,
  useCustomFields,
  useObjectData,
  useSaveObjectData,
} from '@/api/customData';
import { Callout } from '@/components/Callout';
import { ChangelogPanel } from '@/components/ChangelogPanel';
import { CustomDataSection } from '@/components/CustomDataSection';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { FieldError } from '@/components/FieldError';
import {
  type IpamAllocation,
  type IpamPrefixRecord,
  type IpamSubnetDetail,
  useCreateIpamAllocation,
  useCreateIpamReservation,
  useDeleteIpamAllocation,
  useDeleteIpamPrefix,
  useDeleteIpamReservation,
} from '@/api/ipam';
import type { InterfaceAddress } from '@/api/networkObjects';
import { useSetIpamTenant } from '@/api/organization';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { TagChips } from '@/components/TagChips';
import { TenantSelect } from '@/components/TenantSelect';
import { applicableFields, formatCustomValue } from '@/lib/customData';
import { formatCount } from '@/lib/formatCount';
import { aggregateUsageLabel } from '@/lib/ipamModel';
import { addressRoleLabel, describeCarriers, formatInterfaceAddress, interfacesByAddress } from '@/lib/networkObjects';
import { serverFieldErrors } from '@/lib/serverFieldErrors';
import { saveCustomDataDraft, useCustomDataDraft } from '@/lib/useCustomDataDraft';
import { StatGrid, StatTile } from '@/components/StatTile';

import { AddressHistoryModal } from './AddressHistoryModal';
import { AllocationEditForm } from './AllocationEditForm';
import { historyVrf, vrfLabel } from './addressHistory';
import { addressSighting, cloudResourceLabel, filterAllocations } from './helpers';
import { NextIp } from './NextIp';
import { PrefixEditForm } from './PrefixEditForm';
import { UtilizationTrend } from './UtilizationTrend';

/** Inline form buttons: Cancel then the primary action, right-aligned like a modal footer. */
const FORM_ACTIONS_STYLE = {
  display: 'flex',
  justifyContent: 'flex-end',
  gap: 'var(--space-2)',
} as const;

interface Props {
  subnet: string;
  /** The subnet's VRF ('' for none); with the subnet it names the prefix's tags and fields. */
  vrf?: string | null;
  detail: IpamSubnetDetail | undefined;
  isLoading: boolean;
  /** Shown in place of the drilldown when the detail request failed with nothing cached. */
  loadError: ReactNode;
  onRefresh: () => void;
  /** What the address filter starts with: a part of the subnet the list search named ('' none). */
  addressQuery?: string;
}

export function SubnetDrilldown({ subnet, vrf, detail, isLoading, loadError, onRefresh, addressQuery = '' }: Props) {
  if (loadError) return loadError;
  if (isLoading) {
    return (
      <LoadingState text="Loading subnet allocations and reservation data…" />
    );
  }
  if (!detail) {
    return (
      <p className="text-muted" style={{ margin: 0 }}>
        No drilldown data available for the selected subnet.
      </p>
    );
  }

  const summary = detail.summary ?? {};
  const reservations = detail.reservations ?? [];
  const allocations = detail.allocations ?? [];
  const cloudResources = detail.cloud_resources ?? [];
  const availablePreview = detail.available_preview ?? [];
  const interfaces = detail.interfaces ?? [];

  return (
    <div style={{ display: 'grid', gap: '1rem' }}>
      <div>
        <div style={{ fontSize: '1rem', fontWeight: 700 }}>
          {detail.subnet || subnet}
        </div>
        <div className="text-muted" style={{ fontSize: '0.9em' }}>
          {vrfLabel(vrf ?? '')} · {formatCount(summary.total_addresses)} total addresses ·{' '}
          {formatCount(summary.usable_address_count)} usable
        </div>
        {detail.aggregate && (
          <div className="text-muted" style={{ fontSize: '0.9em' }}>
            In aggregate {detail.aggregate.prefix}
            {detail.aggregate.rir_name ? ` (${detail.aggregate.rir_name})` : ''}, {aggregateUsageLabel(detail.aggregate)} used
          </div>
        )}
      </div>
      <StatGrid compact minTileWidth={120}>
        <StatTile label="Available" value={formatCount(summary.available_address_count)} />
        <StatTile
          label="In use"
          value={formatCount(summary.in_use_address_count ?? summary.allocated_address_count)}
          hint={`${formatCount(summary.allocated_address_count)} allocated`}
        />
        <StatTile
          label="Seen"
          value={formatCount(summary.seen_address_count)}
          hint={`${formatCount(summary.unrecorded_address_count)} not recorded`}
          title={`Addresses seen in an ARP or NDP table, a DHCP lease or a Meraki client list, or that a cloud resource holds, in the last ${summary.seen_window_days ?? 7} days`}
        />
        <StatTile label="Reserved" value={formatCount(summary.reserved_address_count)} />
        <StatTile label="Utilized" value={`${summary.utilization_pct ?? 0}%`} />
      </StatGrid>

      <CustomDataPanel key={`${subnet}|${vrf ?? ''}`} subnet={subnet} vrf={vrf ?? ''} />

      <div>
        <div style={{ fontWeight: 600, marginBottom: '0.45rem' }}>
          Available Address Preview
        </div>
        <div className="text-muted" style={{ lineHeight: 1.5 }}>
          {availablePreview.length
            ? availablePreview.join(', ')
            : 'No free addresses to show.'}
        </div>
      </div>

      <ReservationsSection
        subnet={subnet}
        reservations={reservations}
        onChanged={onRefresh}
      />

      {(detail.prefixes ?? []).length > 0 && <PrefixTenantsSection subnet={subnet} prefixes={detail.prefixes ?? []} onChanged={onRefresh} />}

      <AllocationsSection
        subnet={subnet}
        vrf={vrf ?? ''}
        allocations={allocations}
        interfaces={interfaces}
        onChanged={onRefresh}
        initialFilter={addressQuery}
      />

      <UtilizationTrend subnet={detail.subnet || subnet} vrf={vrf ?? ''} />

      {/* The cloud networks and subnets that hold exactly this range. */}
      {cloudResources.length > 0 && (
        <div>
          <div style={{ fontWeight: 600, marginBottom: '0.45rem' }}>
            Cloud Resources
          </div>
          <div
            className="text-muted"
            style={{ display: 'grid', gap: '0.35rem', lineHeight: 1.45 }}
          >
            {cloudResources.map((item, i) => (
              <div key={i}>{cloudResourceLabel(item)}</div>
            ))}
          </div>
        </div>
      )}

      {/* The changes of the Plexus-defined prefix of this subnet (by its CIDR). */}
      <ChangelogPanel objectType="prefix" objectLabel={detail.subnet || subnet} pageSize={10} />
    </div>
  );
}

/** A stored value as text, URLs as links. */
function FieldValue({ field, value }: { field: CustomField; value: string | number | boolean }) {
  const text = formatCustomValue(field, value);
  if (field.field_type === 'url') {
    return (
      <a href={text} target="_blank" rel="noopener noreferrer" style={{ overflowWrap: 'anywhere' }}>
        {text}
      </a>
    );
  }
  return <span style={{ overflowWrap: 'anywhere' }}>{text}</span>;
}

/**
 * The prefix's tags and custom field values: read-only for everyone, with
 * an Edit button for admins (prefix writes are admin-only, like every other
 * IPAM write).
 */
function CustomDataPanel({ subnet, vrf }: { subnet: string; vrf: string }) {
  const isAdmin = useAuthStatus().data?.role === 'admin';
  const ref: ObjectRef = { type: 'prefix', subnet, vrf };
  const dataQ = useObjectData(ref);
  const fieldsQ = useCustomFields('prefix');
  const [editing, setEditing] = useState(false);

  const fields = applicableFields(fieldsQ.data ?? [], 'prefix');
  const stored = dataQ.data?.fields ?? {};
  const shownFields = fields.filter((f) => stored[f.key] !== undefined && stored[f.key] !== '');
  const tags = dataQ.data?.tags ?? [];
  const editButton = isAdmin && !editing && (
    <button
      type="button"
      className="btn btn-secondary btn-sm"
      aria-label="Edit tags and custom fields"
      onClick={() => setEditing(true)}
    >
      Edit
    </button>
  );

  let body;
  if (editing) {
    body = <CustomDataEditor prefixRef={ref} onDone={() => setEditing(false)} />;
  } else if (dataQ.isError && !dataQ.data) {
    body = <QueryError what="tags and custom fields" query={dataQ} />;
  } else if (dataQ.isPending) {
    body = <LoadingState text="Loading tags and custom fields…" />;
  } else if (tags.length === 0 && shownFields.length === 0) {
    body = (
      <EmptyState
        compact
        message="No tags or custom fields set."
        description={isAdmin ? undefined : 'An admin can add them.'}
        action={editButton || undefined}
      />
    );
  } else {
    body = (
      <div style={{ display: 'grid', gap: '0.35rem', lineHeight: 1.45 }}>
        {tags.length > 0 && <TagChips tags={tags} />}
        {shownFields.map((field) => (
          <div key={field.id}>
            <span className="text-muted">{field.label}: </span>
            <FieldValue field={field} value={stored[field.key]} />
          </div>
        ))}
      </div>
    );
  }

  const showHeaderButton = editButton && (tags.length > 0 || shownFields.length > 0);
  return (
    <div>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: '0.5rem',
          marginBottom: '0.45rem',
        }}
      >
        <div style={{ fontWeight: 600 }}>Tags and Custom Fields</div>
        {showHeaderButton && editButton}
      </div>
      {body}
    </div>
  );
}

function CustomDataEditor({ prefixRef, onDone }: { prefixRef: ObjectRef; onDone: () => void }) {
  const draft = useCustomDataDraft('prefix', prefixRef);
  const save = useSaveObjectData();
  const [saveError, setSaveError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaveError(null);
    if (!draft.ready || Object.keys(draft.checkRequired()).length > 0) return;
    const failure = await saveCustomDataDraft(save, draft, prefixRef);
    if (failure) setSaveError(`The tags and custom fields were not saved: ${failure} Fix them and save again.`);
    else onDone();
  };

  return (
    <form onSubmit={submit} style={{ display: 'grid', gap: '0.6rem' }}>
      {saveError && <Callout tone="danger">{saveError}</Callout>}
      <CustomDataSection objectType="prefix" draft={draft} canCreateTags title={null} />
      <div style={FORM_ACTIONS_STYLE}>
        <button type="button" className="btn btn-secondary btn-sm" onClick={onDone}>
          Cancel
        </button>
        <button type="submit" className="btn btn-primary btn-sm" disabled={save.isPending || !draft.ready}>
          {save.isPending ? 'Saving…' : 'Save'}
        </button>
      </div>
    </form>
  );
}

interface ReservationsSectionProps {
  subnet: string;
  reservations: NonNullable<IpamSubnetDetail['reservations']>;
  onChanged: () => void;
}

function ReservationsSection({
  subnet,
  reservations,
  onChanged,
}: ReservationsSectionProps) {
  const fid = useId();
  const isAdmin = useIsAdmin();
  const { confirm, alert } = useDialogs();
  const create = useCreateIpamReservation();
  const remove = useDeleteIpamReservation();
  const [showForm, setShowForm] = useState(false);
  const [startIp, setStartIp] = useState('');
  const [endIp, setEndIp] = useState('');
  const [reason, setReason] = useState('');
  const [startIpError, setStartIpError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaveError(null);
    if (!startIp.trim()) {
      setStartIpError('Start IP is required.');
      return;
    }
    try {
      await create.mutateAsync({
        subnet,
        payload: {
          start_ip: startIp.trim(),
          end_ip: endIp.trim() || null,
          reason: reason.trim() || 'Reserved range',
        },
      });
      setStartIp('');
      setEndIp('');
      setReason('');
      onChanged();
    } catch (err) {
      setSaveError((err as Error).message);
    }
  };

  const handleDelete = async (item: NonNullable<IpamSubnetDetail['reservations']>[number]) => {
    if (
      !(await confirm({
        title: 'Delete reserved range',
        message: `Delete reserved range ${item.start_ip || ''} to ${item.end_ip || ''}?`,
        confirmLabel: 'Delete',
      }))
    )
      return;
    remove.mutate(item.id, {
      onSuccess: () => onChanged(),
      onError: (e) => {
        void alert({ message: (e as Error).message, variant: 'error' });
      },
    });
  };

  return (
    <div>
      <div style={{ fontWeight: 600, marginBottom: '0.45rem' }}>Reserved Ranges</div>
      {reservations.length ? (
        reservations.map((item) => (
          <div
            key={item.id}
            style={{
              padding: '0.5rem 0',
              borderBottom: '1px solid var(--border)',
            }}
          >
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                gap: '0.75rem',
                flexWrap: 'wrap',
                alignItems: 'flex-start',
              }}
            >
              <div>
                <strong>{item.start_ip || ''}</strong>
                <span className="text-muted"> to {item.end_ip || ''}</span>
              </div>
              <div
                style={{
                  display: 'flex',
                  gap: '0.5rem',
                  alignItems: 'center',
                  flexWrap: 'wrap',
                }}
              >
                <span
                  className={`badge ${
                    item.kind === 'custom' ? 'badge-warning' : 'badge-secondary'
                  }`}
                >
                  {item.kind || 'reserved'}
                </span>
                {isAdmin && item.kind === 'custom' && (
                  <DeleteButton
                    size="xs"
                    aria-label={`Delete reservation ${item.start_ip || ''}`.trim()}
                    onClick={() => handleDelete(item)}
                  />
                )}
              </div>
            </div>
            <div
              className="text-muted"
              style={{ fontSize: '0.9em', lineHeight: 1.45 }}
            >
              {formatCount(item.address_count)} addresses · {item.reason || 'Reserved range'}
            </div>
          </div>
        ))
      ) : (
        <p className="text-muted" style={{ margin: 0 }}>
          No reserved ranges recorded for this subnet.
        </p>
      )}

      {showForm ? (
        <form
          onSubmit={submit}
          style={{ display: 'grid', gap: '0.6rem', marginTop: '0.65rem' }}
        >
          {saveError && <Callout tone="danger">{saveError}</Callout>}
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: '1fr 1fr',
              gap: '0.5rem',
            }}
          >
            <div>
              <label className="form-label" htmlFor={`${fid}-start-ip`}>Start IP</label>
              <input
                id={`${fid}-start-ip`}
                className="form-input"
                value={startIp}
                onChange={(e) => {
                  setStartIp(e.target.value);
                  setStartIpError(null);
                }}
                required
                placeholder="10.0.0.10"
                aria-invalid={!!startIpError}
              />
              <FieldError>{startIpError}</FieldError>
            </div>
            <div>
              <label className="form-label" htmlFor={`${fid}-end-ip`}>
                End IP <span className="text-muted">(optional)</span>
              </label>
              <input
                id={`${fid}-end-ip`}
                className="form-input"
                value={endIp}
                onChange={(e) => setEndIp(e.target.value)}
                placeholder="10.0.0.20"
              />
            </div>
          </div>
          <div>
            <label className="form-label" htmlFor={`${fid}-reason`}>Reason</label>
            <input
              id={`${fid}-reason`}
              className="form-input"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              maxLength={255}
              placeholder="Reserved range"
            />
          </div>
          <div style={FORM_ACTIONS_STYLE}>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setShowForm(false)}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="btn btn-primary btn-sm"
              disabled={create.isPending}
            >
              {create.isPending ? 'Saving…' : 'Reserve'}
            </button>
          </div>
        </form>
      ) : isAdmin ? (
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          style={{ marginTop: '0.5rem' }}
          onClick={() => setShowForm(true)}
        >
          + Add Reservation
        </button>
      ) : null}
    </div>
  );
}

/** The prefix records of the subnet with their tenant; an admin can change it in place. */
function PrefixTenantsSection({
  subnet,
  prefixes,
  onChanged,
}: {
  subnet: string;
  prefixes: IpamPrefixRecord[];
  onChanged: () => void;
}) {
  const fid = useId();
  const isAdmin = useAuthStatus().data?.role === 'admin';
  const setTenant = useSetIpamTenant();
  const removePrefix = useDeleteIpamPrefix();
  const { confirm, alert } = useDialogs();
  // The Plexus prefix whose description, site and VLAN are being edited.
  const [editingId, setEditingId] = useState<number | null>(null);
  const handleDelete = async (p: IpamPrefixRecord) => {
    const name = `${subnet}${p.vrf ? ` in VRF ${p.vrf}` : ''}`;
    if (
      !(await confirm({
        title: 'Delete subnet',
        message: `Delete the subnet ${name} defined in Plexus? Its IP allocations and reserved ranges stay.`,
        confirmLabel: 'Delete subnet',
      }))
    )
      return;
    removePrefix.mutate(p.id, {
      onSuccess: () => onChanged(),
      onError: (e) => void alert({ message: `The subnet was not deleted: ${(e as Error).message} Try again.`, variant: 'error' }),
    });
  };
  const change = (id: number, tenantId: number | null) =>
    setTenant.mutate(
      { kind: 'prefixes', id, tenantId },
      {
        onSuccess: () => onChanged(),
        onError: (e) => void alert({ message: `The tenant was not changed: ${(e as Error).message} Try again.`, variant: 'error' }),
      },
    );
  return (
    <div>
      <div style={{ fontWeight: 600, marginBottom: '0.45rem' }}>Prefix records</div>
      <div style={{ display: 'grid', gap: '0.5rem' }}>
        {prefixes.map((p) => (
          <div key={p.id}>
            <div className="text-muted" style={{ fontSize: '0.9em' }}>
              {p.source_name || p.provider || 'IPAM'}
              {p.vrf ? ` · VRF ${p.vrf}` : ''}
              {p.description ? ` · ${p.description}` : ''}
              {p.site ? ` · Site ${p.site}` : ''}
              {p.vlan ? ` · VLAN ${p.vlan}` : ''}
            </div>
            {isAdmin ? (
              <TenantSelect id={`${fid}-${p.id}`} value={p.tenant_id} disabled={setTenant.isPending} onChange={(v) => change(p.id, v)} />
            ) : (
              <div>Tenant: {p.tenant_name || '-'}</div>
            )}
            {/* An external source's next sync would undo an edit, so only Plexus subnets have one. */}
            {isAdmin && p.provider === 'plexus' &&
              (editingId === p.id ? (
                <PrefixEditForm prefix={p} onSaved={onChanged} onDone={() => setEditingId(null)} />
              ) : (
                <div style={{ display: 'flex', gap: 'var(--space-2)', marginTop: '0.4rem' }}>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => setEditingId(p.id)}>
                    Edit subnet
                  </button>
                  <button
                    type="button"
                    className="btn btn-danger btn-sm"
                    disabled={removePrefix.isPending}
                    onClick={() => void handleDelete(p)}
                  >
                    Delete subnet
                  </button>
                </div>
              ))}
          </div>
        ))}
      </div>
    </div>
  );
}

/** When and where an address row was last seen live; nothing when it was not. */
function SightingLine({ item }: { item: IpamAllocation }) {
  const text = addressSighting(item);
  if (!text) return null;
  return (
    <div className="text-muted" style={{ fontSize: '0.85em', lineHeight: 1.45 }}>
      {text}
    </div>
  );
}

interface AllocationsSectionProps {
  subnet: string;
  /**
   * The subnet's VRF ('' none): the VRF an allocation added here is in, and
   * the history VRF of a row that names none (a seen address).
   */
  vrf: string;
  allocations: NonNullable<IpamSubnetDetail['allocations']>;
  /** Addresses device interfaces carry in the subnet: shown on the matching rows. */
  interfaces: InterfaceAddress[];
  onChanged: () => void;
  /** What the address filter holds until the user types in it. */
  initialFilter?: string;
}

function AllocationsSection({
  subnet,
  vrf,
  allocations,
  interfaces,
  onChanged,
  initialFilter = '',
}: AllocationsSectionProps) {
  const fid = useId();
  const isAdmin = useAuthStatus().data?.role === 'admin';
  // The typed filter, kept only while the list search that seeded it stands:
  // another subnet or search starts from its own seed again.
  const seed = `${subnet}|${vrf}|${initialFilter}`;
  const [typed, setTyped] = useState<{ seed: string; value: string } | null>(null);
  const filter = typed && typed.seed === seed ? typed.value : initialFilter;
  const shown = useMemo(() => filterAllocations(allocations, filter), [allocations, filter]);
  // The address whose History dialog is open.
  const [historyOf, setHistoryOf] = useState<{ address: string; vrf: string } | null>(null);
  // The local allocation whose host name and description are being edited.
  const [editingId, setEditingId] = useState<number | null>(null);
  const carriers = useMemo(() => interfacesByAddress(interfaces), [interfaces]);
  const allocated = new Set(allocations.map((a) => a.ip_address ?? ''));
  const untracked = interfaces.filter((i) => !allocated.has(i.address));
  const { confirm, alert } = useDialogs();
  const create = useCreateIpamAllocation();
  const remove = useDeleteIpamAllocation();
  const [showForm, setShowForm] = useState(false);
  const [address, setAddress] = useState('');
  const [hostname, setHostname] = useState('');
  const [description, setDescription] = useState('');
  const [tenantId, setTenantId] = useState<number | null>(null);
  const [addressError, setAddressError] = useState<string | null>(null);
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaveError(null);
    if (!address.trim()) {
      setAddressError('IP address is required.');
      return;
    }
    try {
      await create.mutateAsync({
        subnet,
        payload: {
          address: address.trim(),
          hostname: hostname.trim(),
          description: description.trim(),
          tenant_id: tenantId,
          vrf_name: vrf,
        },
      });
      setAddress('');
      setHostname('');
      setDescription('');
      onChanged();
    } catch (err) {
      // A value a data validation rule refuses is a 422 naming its field.
      const fields = serverFieldErrors(err);
      if (fields.address) setAddressError(fields.address);
      setServerErrors(fields);
      setSaveError((err as Error).message);
    }
  };

  const handleDelete = async (id: number, ip: string | undefined) => {
    if (
      !(await confirm({
        title: 'Remove local allocation',
        message: `Remove local allocation ${ip || ''}?`,
        confirmLabel: 'Remove',
      }))
    )
      return;
    remove.mutate(id, {
      onSuccess: () => onChanged(),
      onError: (e) => {
        void alert({ message: (e as Error).message, variant: 'error' });
      },
    });
  };

  return (
    <div>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: '0.5rem',
          flexWrap: 'wrap',
          marginBottom: '0.45rem',
        }}
      >
        <div style={{ fontWeight: 600 }}>
          Allocations
          {filter.trim() ? ` (${formatCount(shown.length)} of ${formatCount(allocations.length)})` : ''}
        </div>
        {allocations.length > 0 && (
          <input
            type="search"
            className="form-input form-input-sm"
            aria-label="Filter the addresses of this subnet"
            placeholder="Address, range, name or user"
            title="An address, a CIDR, a first-last range (192.0.2.10-50) or leading octets (192.0.2) keep the addresses inside it; other words match the address, names, group, description, source and the Seen line, which names a lease's user."
            value={filter}
            onChange={(e) => setTyped({ seed, value: e.target.value })}
            style={{ width: 240, maxWidth: '100%' }}
          />
        )}
      </div>
      {allocations.length && !shown.length ? (
        <p className="text-muted" style={{ margin: 0 }}>
          No address of this subnet matches “{filter.trim()}”.{' '}
          <button type="button" className="btn btn-secondary btn-xs" onClick={() => setTyped({ seed, value: '' })}>
            Clear filter
          </button>
        </p>
      ) : allocations.length ? (
        <div
          style={{ display: 'grid', gap: '0.5rem', maxHeight: 360, overflow: 'auto' }}
        >
          {shown.map((item, i) => (
            <div
              key={`${item.allocation_id ?? i}-${item.ip_address}`}
              style={{
                padding: '0.6rem 0.7rem',
                border: '1px solid var(--border)',
                borderRadius: 10,
              }}
            >
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  gap: '0.75rem',
                  alignItems: 'flex-start',
                  flexWrap: 'wrap',
                }}
              >
                <div>
                  <div style={{ fontWeight: 600 }}>{item.ip_address || ''}</div>
                  <div
                    className="text-muted"
                    style={{ fontSize: '0.9em', lineHeight: 1.45 }}
                  >
                    {item.hostname ||
                      item.dns_name ||
                      item.source_name ||
                      'Allocation'}
                    {item.group_name ? ` · ${item.group_name}` : ''}
                    {item.description ? ` · ${item.description}` : ''}
                    {item.tenant_name ? ` · Tenant ${item.tenant_name}` : ''}
                  </div>
                  {carriers.has(item.ip_address ?? '') && (
                    <div className="text-muted" style={{ fontSize: '0.85em', lineHeight: 1.45 }}>
                      On {describeCarriers(carriers.get(item.ip_address ?? '') ?? [])}
                    </div>
                  )}
                  <SightingLine item={item} />
                </div>
                <div
                  style={{
                    display: 'flex',
                    gap: '0.35rem',
                    flexWrap: 'wrap',
                    justifyContent: 'flex-end',
                    alignItems: 'center',
                  }}
                >
                  <span
                    className={`badge ${
                      item.source_type === 'local'
                        ? 'badge-success'
                        : item.source_type === 'seen'
                          ? 'badge-info'
                          : 'badge-secondary'
                    }`}
                    title={
                      item.source_type === 'seen'
                        ? 'Seen live, but no inventory host, device interface or allocation records it'
                        : undefined
                    }
                  >
                    {item.source_type || 'allocation'}
                  </span>
                  {item.status && (
                    <span className="badge badge-secondary">{item.status}</span>
                  )}
                  {item.is_duplicate && (
                    <span className="badge badge-danger">Duplicate</span>
                  )}
                  {item.is_reserved && (
                    <span className="badge badge-warning">Reserved</span>
                  )}
                  {item.ip_address && (
                    <button
                      type="button"
                      className="btn btn-secondary btn-xs"
                      title="Who held this address, and when"
                      aria-label={`History of ${item.ip_address}`}
                      onClick={() => setHistoryOf({ address: item.ip_address!, vrf: historyVrf(item, vrf) })}
                    >
                      History
                    </button>
                  )}
                  {isAdmin && item.source_type === 'local' && item.allocation_id && editingId !== item.allocation_id && (
                    <button
                      type="button"
                      className="btn btn-secondary btn-xs"
                      title="Change the host name and description; the address keeps its history"
                      aria-label={`Edit allocation ${item.ip_address || ''}`.trim()}
                      onClick={() => setEditingId(item.allocation_id!)}
                    >
                      Edit
                    </button>
                  )}
                  {isAdmin && item.source_type === 'local' && item.allocation_id && (
                    <DeleteButton
                      size="xs"
                      label="✕"
                      title="Remove local allocation"
                      aria-label={`Remove allocation ${item.ip_address || ''}`.trim()}
                      onClick={() => handleDelete(item.allocation_id!, item.ip_address)}
                    />
                  )}
                </div>
              </div>
              {item.source_type === 'local' && item.allocation_id && editingId === item.allocation_id && (
                <AllocationEditForm
                  key={item.allocation_id}
                  allocationId={item.allocation_id}
                  address={item.ip_address || ''}
                  hostname={item.hostname || ''}
                  description={item.description || ''}
                  onSaved={onChanged}
                  onDone={() => setEditingId(null)}
                />
              )}
            </div>
          ))}
        </div>
      ) : (
        <p className="text-muted" style={{ margin: 0 }}>
          No allocations tracked for this subnet.
        </p>
      )}
      {untracked.length > 0 && (
        <div style={{ marginTop: '0.65rem' }}>
          <div style={{ fontWeight: 600, marginBottom: '0.35rem' }}>Interface addresses</div>
          <div className="text-muted" style={{ display: 'grid', gap: '0.25rem', lineHeight: 1.45, maxHeight: 240, overflow: 'auto' }}>
            {untracked.map((i) => (
              <div key={`${i.host_id}|${i.interface}|${i.address}`}>
                <span style={{ color: 'var(--text)', fontWeight: 600 }}>{formatInterfaceAddress(i)}</span> on{' '}
                {i.hostname} {i.interface}
                {i.role !== 'primary' ? ` · ${addressRoleLabel(i)}` : ''}
              </div>
            ))}
          </div>
        </div>
      )}
      {showForm ? (
        <form
          onSubmit={submit}
          style={{ display: 'grid', gap: '0.6rem', marginTop: '0.65rem' }}
        >
          {saveError && <Callout tone="danger">{saveError}</Callout>}
          <div>
            <label className="form-label" htmlFor={`${fid}-ip-address`}>IP Address</label>
            <input
              id={`${fid}-ip-address`}
              className="form-input"
              value={address}
              onChange={(e) => {
                setAddress(e.target.value);
                setAddressError(null);
              }}
              required
              placeholder="10.0.0.50"
              aria-invalid={!!addressError}
            />
            <FieldError>{addressError}</FieldError>
          </div>
          <div>
            <label className="form-label" htmlFor={`${fid}-hostname-label`}>
              Hostname / Label <span className="text-muted">(optional)</span>
            </label>
            <input
              id={`${fid}-hostname-label`}
              className="form-input"
              value={hostname}
              onChange={(e) => {
                setHostname(e.target.value);
                setServerErrors((prev) => ({ ...prev, hostname: '' }));
              }}
              maxLength={255}
              placeholder="e.g. printer-floor2"
              aria-invalid={!!serverErrors.hostname}
            />
            <FieldError>{serverErrors.hostname}</FieldError>
          </div>
          <div>
            <label className="form-label" htmlFor={`${fid}-description`}>
              Description <span className="text-muted">(optional)</span>
            </label>
            <input
              id={`${fid}-description`}
              className="form-input"
              value={description}
              onChange={(e) => {
                setDescription(e.target.value);
                setServerErrors((prev) => ({ ...prev, description: '' }));
              }}
              maxLength={255}
              placeholder="e.g. Managed by IT"
              aria-invalid={!!serverErrors.description}
            />
            <FieldError>{serverErrors.description}</FieldError>
          </div>
          <TenantSelect
            id={`${fid}-tenant`}
            value={tenantId}
            error={serverErrors.tenant_id}
            onChange={(v) => {
              setTenantId(v);
              setServerErrors((prev) => ({ ...prev, tenant_id: '' }));
            }}
          />
          <div style={FORM_ACTIONS_STYLE}>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setShowForm(false)}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="btn btn-primary btn-sm"
              disabled={create.isPending}
            >
              {create.isPending ? 'Saving…' : 'Add Allocation'}
            </button>
          </div>
        </form>
      ) : isAdmin ? (
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          style={{ marginTop: '0.5rem' }}
          onClick={() => setShowForm(true)}
        >
          + Add IP Allocation
        </button>
      ) : null}
      {/* Keyed: an address held in one subnet or VRF is not offered under another. */}
      <NextIp key={`${subnet}|${vrf}`} subnet={subnet} vrf={vrf} isAdmin={isAdmin} onChanged={onChanged} />
      {historyOf && (
        <AddressHistoryModal
          key={`${historyOf.address}|${historyOf.vrf}`}
          address={historyOf.address}
          vrf={historyOf.vrf}
          onClose={() => setHistoryOf(null)}
        />
      )}
    </div>
  );
}
