import { useId, useState } from 'react';

import {
  useDeleteMacWatch,
  useMacWatches,
  useSaveMacWatch,
  type MacWatch,
  type MacWatchSettings,
} from '@/api/endpointTracking';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { QueryError } from '@/components/QueryError';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { formatBackendDateTime } from '@/lib/datetime';

import { CheckRow, InputField, SeverityField } from './EndpointFields';
import { isMac, watchSettings } from './endpointTracking';

/** The watched addresses: each alerts when it appears or moves. */
export function MacWatchList({ canWrite }: { canWrite: boolean }) {
  const query = useMacWatches();
  const remove = useDeleteMacWatch();
  const confirmDelete = useConfirmDelete();
  const [editing, setEditing] = useState<MacWatch | 'new' | null>(null);

  if (!query.data) return query.isError ? <QueryError what="the watch list" query={query} /> : <LoadingState />;
  if (!query.data.available)
    return (
      <EmptyState message="The watch list covers every switch, so only users who see the whole inventory can use it." />
    );

  const { watches } = query.data;
  const add = canWrite && (
    <button type="button" className="btn btn-sm btn-primary" onClick={() => setEditing('new')}>
      Watch address
    </button>
  );
  return (
    <>
      {watches.length === 0 ? (
        <EmptyState
          message="No address is watched yet."
          description="Watch the MAC address of a device to get an alert when it appears on the network or moves to another port."
          action={add}
        />
      ) : (
        <div className="glass-card card">
          {add && <div className="toolbar" style={{ justifyContent: 'flex-end' }}>{add}</div>}
          <DataTable aria-label="Watched addresses">
            <thead>
              <tr>
                <th>Name</th>
                <th>MAC address</th>
                <th>Place</th>
                <th>Last seen</th>
                <th>Alerts when it</th>
                {canWrite && <th aria-label="Actions" />}
              </tr>
            </thead>
            <tbody>
              {watches.map((w) => (
                <tr key={w.id}>
                  <td>{w.name}</td>
                  <td><code>{w.mac_address}</code></td>
                  <td>
                    {w.location_text || 'Not seen yet'}
                    {w.location_uplink && ' (a link between switches)'}
                    {w.vlan > 0 && `, VLAN ${w.vlan}`}
                    {w.ip_address && `, ${w.ip_address}`}
                  </td>
                  <td>
                    {formatBackendDateTime(w.last_seen_at)}
                    {w.last_seen_at && w.missing_since && <> <Badge size="sm" tone="warning">Away</Badge></>}
                  </td>
                  <td>
                    {[w.alert_appears && `appears (after ${w.absent_hours} h away)`, w.alert_moves && 'moves']
                      .filter(Boolean)
                      .join(' or ') || 'never'}
                  </td>
                  {canWrite && (
                    <td style={{ whiteSpace: 'nowrap' }}>
                      <button
                        type="button"
                        className="btn btn-sm btn-secondary"
                        aria-label={`Edit ${w.name}`}
                        onClick={() => setEditing(w)}
                      >
                        Edit
                      </button>{' '}
                      <DeleteButton
                        aria-label={`Delete ${w.name}`}
                        onClick={() =>
                          void confirmDelete(
                            'watched address',
                            w.name,
                            () => remove.mutateAsync(w.id),
                            'Its open alerts are closed.',
                          )
                        }
                      />
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </DataTable>
        </div>
      )}
      {editing && <WatchModal watch={editing === 'new' ? null : editing} onClose={() => setEditing(null)} />}
    </>
  );
}

function WatchModal({ watch, onClose }: { watch: MacWatch | null; onClose: () => void }) {
  const fid = useId();
  const save = useSaveMacWatch();
  const [mac, setMac] = useState(watch?.mac_address ?? '');
  const [hours, setHours] = useState(String(watch?.absent_hours ?? 24));
  const [form, setForm] = useState<MacWatchSettings>(() => watchSettings(watch));
  const [tried, setTried] = useState(false);
  const set = (patch: Partial<MacWatchSettings>) => setForm((f) => ({ ...f, ...patch }));
  const absent_hours = Number(hours);
  const errors = {
    mac: isMac(mac) ? '' : 'Enter a MAC address, such as 00:00:5e:00:53:01.',
    name: form.name.trim() ? '' : 'Enter a name.',
    hours:
      Number.isInteger(absent_hours) && absent_hours >= 1 && absent_hours <= 8760
        ? ''
        : 'Enter a whole number of hours from 1 to 8760.',
  };

  function submit() {
    setTried(true);
    if (Object.values(errors).some(Boolean)) return;
    save.mutate({ id: watch?.id, mac_address: mac.trim(), data: { ...form, absent_hours } }, { onSuccess: onClose });
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={watch ? `Edit ${watch.name}` : 'Watch address'}
      footer={
        <ModalActions
          onClose={onClose}
          formId={fid}
          primaryLabel="Save watch"
          primaryBusy={save.isPending}
          primaryBusyLabel="Saving…"
        />
      }
    >
      <ModalForm id={fid} onSubmit={submit} disabled={save.isPending}>
        {save.error && <Callout tone="danger">The watch was not saved: {save.error.message}</Callout>}
        <InputField
          id={`${fid}-mac`}
          label="MAC address"
          value={mac}
          disabled={watch !== null}
          error={tried ? errors.mac : ''}
          onText={setMac}
        />
        <InputField
          id={`${fid}-name`}
          label="Name"
          value={form.name}
          maxLength={120}
          error={tried ? errors.name : ''}
          onText={(name) => set({ name })}
        />
        <CheckRow
          label="Alert when it appears"
          checked={form.alert_appears}
          onChange={(alert_appears) => set({ alert_appears })}
        />
        <InputField
          id={`${fid}-hours`}
          label="Counts as away after (hours)"
          type="number"
          min={1}
          max={8760}
          value={hours}
          error={tried ? errors.hours : ''}
          help="Back sooner than this, it raises no alert: a switch forgets an idle device within minutes."
          onText={setHours}
        />
        <CheckRow
          label="Alert when it moves to another port or switch"
          checked={form.alert_moves}
          onChange={(alert_moves) => set({ alert_moves })}
        />
        <SeverityField id={`${fid}-severity`} value={form.severity} onChange={(severity) => set({ severity })} />
      </ModalForm>
    </Modal>
  );
}
