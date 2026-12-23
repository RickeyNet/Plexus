import { FormEvent, useId, useState } from 'react';

import { useIsAdmin } from '@/api/auth';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { RecordKindSelect } from '@/components/RecordKindSelect';
import { type SegmentedOption, SegmentedControl } from '@/components/SegmentedControl';
import { TenantSelect } from '@/components/TenantSelect';
import { useCreateIpamPrefix, useDefineNextPrefix } from '@/api/ipam';
import { blockLengthError, blockLengths, defaultBlockLength } from '@/lib/ipamModel';
import { serverFieldErrors } from '@/lib/serverFieldErrors';
import { useDebouncedValue } from '@/lib/useDebouncedValue';

import { NextFreeBlocks } from './NextFreePrefix';

interface Props {
  onClose: () => void;
}

type Mode = 'cidr' | 'next';

const MODES: readonly SegmentedOption<Mode>[] = [
  { key: 'cidr', label: 'A CIDR I choose' },
  { key: 'next', label: 'Next free block in a range' },
];

/** The problem with a parent range as typed, or null (empty is checked on submit). */
function parentProblem(parent: string): string | null {
  return parent.trim() && !blockLengths(parent.trim()) ? 'Enter a range in CIDR form, such as 198.51.100.0/24.' : null;
}

/**
 * + Define Subnet: a Plexus subnet from a CIDR the user types, or the next
 * free block of a length inside a parent range (the subnets IPAM knows in
 * the chosen VRF and namespace take space). Anyone with IPAM access sees the
 * free blocks; only admins define them, so without the admin role the dialog
 * is the free blocks alone (the page opens it with **Next Free Block**).
 */
export function DefineSubnetModal({ onClose }: Props) {
  const formId = useId();
  const isAdmin = useIsAdmin();
  const create = useCreateIpamPrefix();
  const defineNext = useDefineNextPrefix();
  const [chosenMode, setMode] = useState<Mode>('cidr');
  const mode: Mode = isAdmin ? chosenMode : 'next';
  const [subnet, setSubnet] = useState('');
  const [parent, setParent] = useState('');
  const [length, setLength] = useState('');
  const [description, setDescription] = useState('');
  const [vrf, setVrf] = useState('');
  const [tenantId, setTenantId] = useState<number | null>(null);
  const [namespaceId, setNamespaceId] = useState<number | null>(null);
  const [subnetError, setSubnetError] = useState<string | null>(null);
  const [parentError, setParentError] = useState<string | null>(null);
  // Messages the server gave for the other fields (data validation rules).
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  // The subnet the last next-free define made; the modal stays open to show it.
  const [defined, setDefined] = useState<string | null>(null);

  // An empty length means the suggested one, shown as the placeholder.
  const blockLength = length.trim() || String(defaultBlockLength(parent.trim()) ?? '');
  const lengthProblem = parent.trim() && !parentProblem(parent) ? blockLengthError(parent.trim(), blockLength) : null;
  const settledParent = useDebouncedValue(parent.trim());
  const settledLength = useDebouncedValue(blockLength);
  const settledVrf = useDebouncedValue(vrf.trim());
  const lookup =
    mode === 'next' && blockLengths(settledParent) && blockLengthError(settledParent, settledLength) === null
      ? { parent: settledParent, length: Number(settledLength), vrf: settledVrf, namespace_id: namespaceId }
      : null;
  const showDefineFields = isAdmin;

  const failed = (err: unknown, inputField: 'subnet' | 'parent') => {
    const fields = serverFieldErrors(err);
    if (inputField === 'subnet' && fields.subnet) setSubnetError(fields.subnet);
    if (inputField === 'parent' && fields.parent) setParentError(fields.parent);
    setServerErrors(fields);
    setSaveError((err as Error).message);
  };

  const submitNext = async () => {
    if (!parent.trim()) {
      setParentError('Parent range is required.');
      return;
    }
    if (parentProblem(parent) || lengthProblem) return;
    try {
      const made = await defineNext.mutateAsync({
        parent: parent.trim(),
        length: Number(blockLength),
        vrf: vrf.trim(),
        description: description.trim(),
        tenant_id: tenantId,
        namespace_id: namespaceId,
      });
      setDefined(made.prefix.subnet);
    } catch (err) {
      failed(err, 'parent');
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaveError(null);
    setDefined(null);
    if (mode === 'next') {
      if (isAdmin) await submitNext();
      return;
    }
    if (!subnet.trim()) {
      setSubnetError('Subnet CIDR is required.');
      return;
    }
    try {
      await create.mutateAsync({
        subnet: subnet.trim(),
        description: description.trim(),
        vrf: vrf.trim(),
        tenant_id: tenantId,
        namespace_id: namespaceId,
      });
      onClose();
    } catch (err) {
      failed(err, 'subnet');
    }
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={isAdmin ? 'Define a Subnet' : 'Next Free Block in a Range'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            {defined || !isAdmin ? 'Close' : 'Cancel'}
          </button>
          {mode === 'cidr' && (
            <button type="submit" form={formId} className="btn btn-primary" disabled={create.isPending}>
              {create.isPending ? 'Saving…' : 'Add Subnet'}
            </button>
          )}
          {mode === 'next' && isAdmin && (
            <BusyButton type="submit" form={formId} className="btn btn-primary" busy={defineNext.isPending} busyLabel="Saving…">
              Add Next Free Subnet
            </BusyButton>
          )}
        </>
      }
    >
      <form id={formId} onSubmit={submit}>
        {isAdmin && (
          <div className="form-group">
            <SegmentedControl
              options={MODES}
              value={mode}
              aria-label="Subnet to define"
              onChange={(next) => {
                setMode(next);
                setSaveError(null);
                setDefined(null);
              }}
            />
          </div>
        )}
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        {defined && <Callout tone="success">Defined {defined} as a Plexus subnet.</Callout>}
        {mode === 'cidr' ? (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-cidr`}>
              CIDR <span className="text-muted">(e.g. 198.51.100.0/24)</span>
            </label>
            <input
              id={`${formId}-cidr`}
              className="form-input"
              value={subnet}
              onChange={(e) => {
                setSubnet(e.target.value);
                setSubnetError(null);
              }}
              required
              placeholder="192.0.2.0/24"
              aria-invalid={!!subnetError}
            />
            <FieldError>{subnetError}</FieldError>
          </div>
        ) : (
          <>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-parent`}>
                Parent range <span className="text-muted">(the subnets of the VRF and namespace below take space)</span>
              </label>
              <input
                id={`${formId}-parent`}
                className="form-input"
                value={parent}
                onChange={(e) => {
                  setParent(e.target.value);
                  setParentError(null);
                }}
                required
                placeholder="198.51.100.0/22"
                aria-invalid={!!(parentError || parentProblem(parent))}
              />
              <FieldError>{parentError || parentProblem(parent)}</FieldError>
            </div>
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-length`}>
                Prefix length
              </label>
              <input
                id={`${formId}-length`}
                className="form-input"
                type="number"
                style={{ width: '8rem' }}
                value={length}
                placeholder={String(defaultBlockLength(parent.trim()) ?? '')}
                onChange={(e) => {
                  setLength(e.target.value);
                  setServerErrors((prev) => ({ ...prev, length: '' }));
                }}
                aria-invalid={!!(lengthProblem || serverErrors.length)}
              />
              <FieldError>{lengthProblem || serverErrors.length}</FieldError>
            </div>
            <div className="form-group">
              <NextFreeBlocks lookup={lookup} hint="Enter a parent range to see its next free blocks." />
              {!isAdmin && <div className="text-muted">An admin can define it as a subnet.</div>}
            </div>
          </>
        )}
        {showDefineFields && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-description`}>
              Description <span className="text-muted">(optional)</span>
            </label>
            <input
              id={`${formId}-description`}
              className="form-input"
              value={description}
              onChange={(e) => {
                setDescription(e.target.value);
                setServerErrors((prev) => ({ ...prev, description: '' }));
              }}
              maxLength={255}
              placeholder="e.g. Server VLAN"
              aria-invalid={!!serverErrors.description}
            />
            <FieldError>{serverErrors.description}</FieldError>
          </div>
        )}
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-vrf`}>
            VRF <span className="text-muted">(optional)</span>
          </label>
          <input
            id={`${formId}-vrf`}
            className="form-input"
            value={vrf}
            onChange={(e) => {
              setVrf(e.target.value);
              setServerErrors((prev) => ({ ...prev, vrf: '' }));
            }}
            maxLength={120}
            placeholder="global"
            aria-invalid={!!serverErrors.vrf}
          />
          <FieldError>{serverErrors.vrf}</FieldError>
        </div>
        {showDefineFields && (
          <TenantSelect
            id={`${formId}-tenant`}
            value={tenantId}
            error={serverErrors.tenant_id}
            onChange={(v) => {
              setTenantId(v);
              setServerErrors((prev) => ({ ...prev, tenant_id: '' }));
            }}
          />
        )}
        <RecordKindSelect
          id={`${formId}-namespace`}
          kind="namespace"
          label="Namespace"
          noneLabel="The VRF's namespace (Global for none)"
          value={namespaceId}
          help="A subnet is unique per namespace and VRF; the same one may exist in another namespace."
          error={serverErrors.namespace_id}
          onChange={(v) => {
            setNamespaceId(v);
            setServerErrors((prev) => ({ ...prev, namespace_id: '' }));
          }}
        />
      </form>
    </Modal>
  );
}
