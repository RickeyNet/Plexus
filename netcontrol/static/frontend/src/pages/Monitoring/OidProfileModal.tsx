import { useId, useState, type FormEvent } from 'react';

import { groupLabel, useHostOptions, useInventoryGroupsFull } from '@/api/inventory';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import {
  useCreateOidProfile,
  useOidProfile,
  useSnmpMibObjects,
  useUpdateOidProfile,
} from '@/api/monitoring';

import { oidMappingsError, withMibEntry } from './oidProfiles';

interface Props {
  mode: 'create' | 'edit' | null;
  profileId: number | null;
  onClose: () => void;
}

const DEFAULT_OIDS = '[\n  {"oid": "", "metric_name": "", "label": "", "type": "gauge"}\n]';
const HINT_STYLE = { fontSize: '0.85em', marginTop: '0.25rem' } as const;

export function OidProfileModal({ mode, profileId, onClose }: Props) {
  const isOpen = mode != null;
  const profileQuery = useOidProfile(mode === 'edit' ? profileId : null);
  const createMut = useCreateOidProfile();
  const updateMut = useUpdateOidProfile();

  const [name, setName] = useState('');
  const [vendor, setVendor] = useState('');
  const [deviceType, setDeviceType] = useState('');
  const [description, setDescription] = useState('');
  const [oidsJson, setOidsJson] = useState(DEFAULT_OIDS);
  const [hostIds, setHostIds] = useState<number[]>([]);
  const [groupIds, setGroupIds] = useState<number[]>([]);
  const [mibSearch, setMibSearch] = useState('');
  const groups = useInventoryGroupsFull(true, isOpen);
  const hosts = useHostOptions(isOpen);
  const mibObjects = useSnmpMibObjects(isOpen ? mibSearch : '');
  const [nameError, setNameError] = useState('');
  const [jsonError, setJsonError] = useState('');
  const [saveError, setSaveError] = useState('');
  const formId = useId();

  // Re-seed when the dialog opens, moves to another profile or its data
  // loads. prevData starts empty so a profile already cached at mount still
  // fills the form.
  const [prevMode, setPrevMode] = useState(mode);
  const [prevId, setPrevId] = useState(profileId);
  const [prevData, setPrevData] = useState<typeof profileQuery.data>(undefined);
  if (mode !== prevMode || profileId !== prevId || profileQuery.data !== prevData) {
    setPrevMode(mode);
    setPrevId(profileId);
    setPrevData(profileQuery.data);
    setNameError(''); setJsonError(''); setSaveError('');
    if (mode === 'create') {
      setName(''); setVendor(''); setDeviceType(''); setDescription(''); setOidsJson(DEFAULT_OIDS);
      setHostIds([]); setGroupIds([]); setMibSearch('');
    } else if (mode === 'edit' && profileQuery.data) {
      const p = profileQuery.data;
      setName(p.name ?? '');
      setVendor(p.vendor ?? '');
      setDeviceType(p.device_type ?? '');
      setDescription(p.description ?? '');
      setOidsJson(p.oids_json ?? '[]');
      setHostIds(p.host_ids ?? []);
      setGroupIds(p.group_ids ?? []);
      setMibSearch('');
    }
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaveError('');
    const nameErr = name.trim() ? '' : 'Profile name is required';
    const jsonErr = oidMappingsError(oidsJson);
    setNameError(nameErr);
    setJsonError(jsonErr);
    if (nameErr || jsonErr) return;
    const data = {
      name: name.trim(),
      vendor: vendor.trim(),
      device_type: deviceType.trim(),
      description: description.trim(),
      oids_json: oidsJson.trim(),
      host_ids: hostIds,
      group_ids: groupIds,
    };
    const onError = (err: unknown) => { setSaveError((err as Error).message); };
    if (mode === 'edit' && profileId != null) {
      updateMut.mutate({ id: profileId, data }, { onSuccess: onClose, onError });
    } else {
      createMut.mutate(data, { onSuccess: onClose, onError });
    }
  }

  const pending = createMut.isPending || updateMut.isPending;

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={mode === 'edit' ? 'Edit OID Profile' : 'New OID Profile'}
      size="large"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button
            type="submit"
            form={formId}
            className="btn btn-primary"
            disabled={pending || (mode === 'edit' && !profileQuery.data)}
          >
            {pending ? 'Saving…' : mode === 'edit' ? 'Save' : 'Create'}
          </button>
        </>
      }
    >
      {mode === 'edit' && profileQuery.error && !profileQuery.data ? (
        <QueryError what="OID profile" query={profileQuery} />
      ) : mode === 'edit' && profileQuery.isPending ? (
        <LoadingState />
      ) : (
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
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.75rem' }}>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-vendor`}>Vendor</label>
              <input id={`${formId}-vendor`} className="form-input" value={vendor} onChange={(e) => setVendor(e.target.value)} />
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-device-type`}>Device Type</label>
              <input id={`${formId}-device-type`} className="form-input" value={deviceType} onChange={(e) => setDeviceType(e.target.value)} />
            </div>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.75rem' }}>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-groups`}>Assigned groups</label>
              <select
                id={`${formId}-groups`}
                className="form-select"
                multiple
                size={4}
                value={groupIds.map(String)}
                onChange={(e) => setGroupIds([...e.target.selectedOptions].map((o) => Number(o.value)))}
              >
                {(groups.data ?? []).map((g) => <option key={g.id} value={g.id}>{groupLabel(g)}</option>)}
              </select>
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-hosts`}>Assigned devices</label>
              <select
                id={`${formId}-hosts`}
                className="form-select"
                multiple
                size={4}
                value={hostIds.map(String)}
                onChange={(e) => setHostIds([...e.target.selectedOptions].map((o) => Number(o.value)))}
              >
                {(hosts.data ?? []).map((h) => <option key={h.id} value={h.id}>{h.hostname} ({h.ip_address})</option>)}
              </select>
            </div>
          </div>
          <p className="text-muted" style={{ ...HINT_STYLE, marginTop: 0 }}>
            Assigned to groups or devices (Ctrl or Cmd and click to pick several), the profile applies to those devices
            only, still narrowed by a device type or vendor when one is set. Otherwise, with a device type (for example
            cisco_ios) it applies to the devices whose device type contains it; without one, a vendor (for example
            Cisco, Juniper, Generic) applies it to the devices whose built-in OIDs are that vendor&apos;s; with neither
            it applies to every device polled over SNMP.
          </p>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-description`}>Description</label>
            <input id={`${formId}-description`} className="form-input" value={description} onChange={(e) => setDescription(e.target.value)} />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-mib-search`}>Find an OID by name</label>
            <input
              id={`${formId}-mib-search`}
              className="form-input"
              value={mibSearch}
              onChange={(e) => setMibSearch(e.target.value)}
              placeholder="e.g. ifHCInOctets"
            />
            {mibSearch.trim().length >= 2 && mibObjects.data && (
              mibObjects.data.objects.length === 0 ? (
                <p className="text-muted" style={HINT_STYLE}>
                  No object of an uploaded MIB matches. Upload its MIB under OID Profiles &gt; MIBs.
                </p>
              ) : (
                <ul style={{ listStyle: 'none', padding: 0, margin: '0.25rem 0 0', maxHeight: '10rem', overflowY: 'auto' }}>
                  {mibObjects.data.objects.map((o) => (
                    <li key={`${o.module}::${o.name}`} style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', padding: '0.15rem 0' }}>
                      <button
                        type="button"
                        className="btn btn-sm btn-secondary"
                        onClick={() => { setOidsJson((t) => withMibEntry(t, o)); setJsonError(''); }}
                      >
                        Add
                      </button>
                      <span>
                        <code>{o.module}::{o.name}</code>{' '}
                        <span className="text-muted">{o.kind} {o.syntax} · {o.oid}</span>
                      </span>
                    </li>
                  ))}
                </ul>
              )
            )}
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-oid-mappings`}>OID Mappings (JSON)</label>
            <textarea
              id={`${formId}-oid-mappings`}
              className="form-textarea"
              rows={10}
              value={oidsJson}
              onChange={(e) => { setOidsJson(e.target.value); setJsonError(''); }}
              aria-invalid={!!jsonError}
              style={{ fontFamily: 'monospace', fontSize: '0.85rem' }}
            />
            <FieldError>{jsonError}</FieldError>
            <p className="text-muted" style={HINT_STYLE}>
              A list of at most 50 entries, each{' '}
              <code>{'{"oid": "1.3.6.1.2.1.6.9.0", "metric_name": "tcp_estab", "label": "TCP connections", "type": "gauge"}'}</code>.
              oid: a dotted numeric instance OID read with a GET, or a name of an uploaded MIB object
              (IF-MIB::ifHCInOctets, sysUpTime.0). metric_name: lower-case letters, digits and underscores, starting
              with a letter, at most 48, once per profile; it is stored as custom_&lt;metric_name&gt;. type: gauge stores
              the value read; counter its change per second between two polls; enum a number with names
              (<code>{'"enum": {"1": "up", "2": "down"}'}</code>, taken from the MIB when the OID is a name); text the text
              read, shown on the device page. A table column: <code>{'"table": true'}</code>, each row walked (at most
              200), named by <code>label_oid</code> (another column, such as ifDescr) or its index; an alert rule
              compares the <code>aggregate</code> of the rows (max, min, sum or avg). transform: arithmetic on x for a
              gauge or counter (<code>x / 100</code>, <code>x * 8 / 1000000</code>). A device reads at most 100 custom
              OIDs, 10 of them tables.
            </p>
          </div>
        </form>
      )}
    </Modal>
  );
}
