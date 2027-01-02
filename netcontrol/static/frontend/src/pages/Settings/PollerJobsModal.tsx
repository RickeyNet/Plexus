import { useId, useState } from 'react';
import { useSecretVariables } from '@/api/jobs';
import { useJobDevices, useJobPin, useJobPolicy, type RemotePoller } from '@/api/remotePollers';
import { useAccessGroups } from '@/api/settings';
import { Callout } from '@/components/Callout';
import { useDialogs } from '@/components/DialogProvider-context';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { QueryError } from '@/components/QueryError';

export function PollerJobsModal({ poller, onClose }: { poller: RemotePoller; onClose: () => void }) {
  const id = useId();
  const { confirm } = useDialogs();
  const policy = useJobPolicy(poller.id);
  const devices = useJobDevices(poller.id);
  const groups = useAccessGroups();
  const secrets = useSecretVariables();
  const pin = useJobPin();
  const [enabled, setEnabled] = useState(Boolean(poller.job_peer));
  const [peer, setPeer] = useState(poller.job_peer ?? '');
  const [allowed, setAllowed] = useState(poller.job_groups ?? []);
  const [grants, setGrants] = useState(poller.job_secrets ?? []);
  const [deviceId, setDeviceId] = useState('');
  const device = devices.data?.find((h) => String(h.id) === deviceId);
  const [port, setPort] = useState('22');
  const [key, setKey] = useState('');
  const [error, setError] = useState('');

  async function save() {
    if (enabled && !/^[a-f0-9]{64}$/.test(peer)) {
      setError('Enter the 64-character fingerprint from the poller console.');
      return;
    }
    if (!await confirm({
      title: enabled ? `Allow jobs on ${poller.name}?` : `Stop jobs on ${poller.name}?`,
      message: enabled
        ? `Verify this fingerprint at the site: ${peer}. The poller operator can read device passwords and commands during a job.`
        : 'The poller will stop receiving jobs. Check any devices with unfinished work.',
      confirmLabel: enabled ? 'Verified, allow jobs' : 'Stop jobs',
    })) return;
    policy.mutate({ generation: poller.job_generation ?? 0, peer: enabled ? peer : '',
      groups: enabled ? allowed : [], secrets: enabled ? grants : [] },
    { onSuccess: onClose, onError: (e) => setError(e.message) });
  }

  return (
    <Modal isOpen title={`Jobs on ${poller.name}`} onClose={onClose}
      footer={<ModalActions onClose={onClose} formId={id} primaryLabel="Save job access" primaryBusy={policy.isPending} />}>
      <ModalForm id={id} onSubmit={save} disabled={policy.isPending}>
        {error && <Callout tone="danger">{error}</Callout>}
        <label><input type="checkbox" checked={enabled} disabled={!poller.enabled}
          onChange={(e) => setEnabled(e.target.checked)} /> Allow jobs</label>
        {enabled && <>
          <label className="form-label">Job key fingerprint from the site console
            <input className="form-input" required pattern="[a-f0-9]{64}" value={peer} onChange={(e) => setPeer(e.target.value.trim())} />
          </label>
          <label className="form-label">Allowed access groups (none means admins only)
            <select className="form-select" multiple value={allowed.map(String)}
              onChange={(e) => setAllowed(Array.from(e.target.selectedOptions, (o) => Number(o.value)))}>
              {groups.data?.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
            </select>
          </label>
          <label className="form-label">Secrets allowed to leave central
            <select className="form-select" multiple value={grants.map(String)}
              onChange={(e) => setGrants(Array.from(e.target.selectedOptions, (o) => Number(o.value)))}>
              {secrets.data?.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          </label>
        </>}
        {devices.isError && <QueryError what="assigned devices" query={devices} />}
        <label className="form-label">Assigned and central devices
          <select className="form-select" value={deviceId} onChange={(e) => {
            const h = devices.data?.find((item) => String(item.id) === e.target.value);
            setDeviceId(e.target.value);
            setPort(String(h?.pin?.port ?? 22));
            setKey(h?.pin?.address === h?.address ? h?.pin?.fingerprint ?? '' : '');
            pin.reset();
          }}>
            <option value="">Select a device to verify its SSH key</option>
            {devices.data?.map((h) => <option value={h.id} key={h.id}>
              {h.central ? 'Central' : poller.name} · {h.hostname} ({h.address})
            </option>)}
          </select>
        </label>
      </ModalForm>
      {device && <form className="stack stack-sm" onSubmit={async (e) => {
        e.preventDefault();
        if (await confirm({ title: key ? 'Trust this SSH key?' : 'Revoke this SSH key?',
          message: `${device.hostname} (${device.address}, port ${port}) ${key}`, confirmLabel: key ? 'Verify' : 'Revoke' })) {
          pin.mutate({ id: device.id, address: device.address, port: Number(port), fingerprint: key });
        }
      }}>
        <label className="form-label">SSH port
          <input className="form-input" type="number" value={port} min={1} max={65535} required onChange={(e) => { setPort(e.target.value); setKey(''); }} />
        </label>
        <label className="form-label">Verified SSH fingerprint (clear to revoke)
          <input className="form-input" value={key} placeholder="SHA256:…" onChange={(e) => setKey(e.target.value.trim())} />
        </label>
        <button type="submit" className="btn btn-secondary" disabled={pin.isPending}>Save device key separately</button>
        {pin.isError && <Callout tone="danger">{pin.error.message}</Callout>}
        {pin.isSuccess && <p>Device key saved.</p>}
      </form>}
    </Modal>
  );
}
