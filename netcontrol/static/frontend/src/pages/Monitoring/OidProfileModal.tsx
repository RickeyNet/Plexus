import { useId, useState, type FormEvent } from 'react';

import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import {
  useCreateOidProfile,
  useOidProfile,
  useUpdateOidProfile,
} from '@/api/monitoring';

import { oidMappingsError } from './oidProfiles';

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
    } else if (mode === 'edit' && profileQuery.data) {
      const p = profileQuery.data;
      setName(p.name ?? '');
      setVendor(p.vendor ?? '');
      setDeviceType(p.device_type ?? '');
      setDescription(p.description ?? '');
      setOidsJson(p.oids_json ?? '[]');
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
      size="medium"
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
          <p className="text-muted" style={{ ...HINT_STYLE, marginTop: 0 }}>
            With a device type (for example cisco_ios) the profile applies to the hosts whose device type contains it.
            Without one, a vendor (for example Cisco, Juniper, Generic) applies it to the hosts whose built-in OIDs are
            that vendor&apos;s. With neither it applies to every host polled over SNMP.
          </p>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-description`}>Description</label>
            <input id={`${formId}-description`} className="form-input" value={description} onChange={(e) => setDescription(e.target.value)} />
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
              oid: a dotted numeric instance OID, read with a GET (never walked). metric_name: lower-case letters, digits
              and underscores, starting with a letter, at most 48, once per profile; it is stored as
              custom_&lt;metric_name&gt;. type: gauge stores the value read; counter stores its change per second
              between two polls. A host reads at most 100 custom OIDs.
            </p>
          </div>
        </form>
      )}
    </Modal>
  );
}
