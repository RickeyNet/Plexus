import { useId, useState } from 'react';

import { useDeleteApSource, useSyncApSource, useUpdateApSource, type ApSourceUpdate } from '@/api/apPlanner';
import type { GeoApSource, GeoFloor } from '@/api/floorPlan';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { useDialogs } from '@/components/DialogProvider-context';
import { DefinitionList } from '@/components/DefinitionList';
import { Modal } from '@/components/Modal';
import { formatBackendDateTime } from '@/lib/datetime';

import { linkStatusText } from './syncSource';

interface Props {
  links: readonly GeoApSource[];
  /** The site's floors, for the fallback floor of each link. */
  floors: readonly Pick<GeoFloor, 'id' | 'name'>[];
  /** May change, sync and unlink links (floor-plan write and topology). */
  canWrite: boolean;
  /** Opened by Sync on a floor that names none of the site's networks: ask which one. */
  pick?: boolean;
  onClose: () => void;
  /** A sync started: the page follows the job. */
  onSyncStarted: (jobId: string) => void;
}

const STATUS_TONE = { '': 'neutral', completed: 'success', partial: 'warning', failed: 'danger' } as const;

/**
 * Meraki sync: the Meraki networks the site's floors come from (one link per
 * imported network), when each last synced, and per link whether it syncs
 * after each collection of its source, its fallback floor, whether radios
 * are read, Sync now and Unlink.
 */
export function ApSourcesModal({ links, floors, canWrite, pick = false, onClose, onSyncStarted }: Props) {
  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Meraki sync"
      size="medium"
      footer={
        <button type="button" className="btn btn-secondary" onClick={onClose}>
          Close
        </button>
      }
    >
      <div className="stack">
        <p className="form-help">
          {pick
            ? 'This site is linked to several Meraki networks. Choose the one to sync.'
            : "The Meraki networks this site's floors come from. Auto-sync imports a network again after each collection of its source, without downloading the floor images again and reading radios only through the organization-wide calls."}
        </p>
        {links.length === 0 ? (
          <p className="text-muted">No Meraki network is linked to this site.</p>
        ) : (
          links.map((link) => (
            <LinkCard key={link.id} link={link} floors={floors} canWrite={canWrite} onSyncStarted={onSyncStarted} />
          ))
        )}
      </div>
    </Modal>
  );
}

function LinkCard({
  link,
  floors,
  canWrite,
  onSyncStarted,
}: {
  link: GeoApSource;
  floors: readonly Pick<GeoFloor, 'id' | 'name'>[];
  canWrite: boolean;
  onSyncStarted: (jobId: string) => void;
}) {
  const id = useId();
  const update = useUpdateApSource();
  const remove = useDeleteApSource();
  const sync = useSyncApSource();
  const dialogs = useDialogs();
  const [failure, setFailure] = useState<string | null>(null);

  const save = async (body: ApSourceUpdate) => {
    setFailure(null);
    try {
      await update.mutateAsync({ sourceId: link.id, body });
    } catch (e) {
      setFailure(`Not saved: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const syncNow = async () => {
    setFailure(null);
    try {
      const { job_id } = await sync.mutateAsync(link.id);
      onSyncStarted(job_id);
    } catch (e) {
      setFailure(`Sync did not start: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const unlink = async () => {
    const ok = await dialogs.confirm({
      title: `Unlink ${link.network_name}`,
      message: `Sync and auto-sync stop for the Meraki network ${link.network_name}. Its floors and APs stay on this site. Importing the network again links it again, as a first import: the APs it finds then are not marked New.`,
      confirmLabel: 'Unlink',
      confirmVariant: 'danger',
    });
    if (!ok) return;
    setFailure(null);
    try {
      await remove.mutateAsync(link.id);
    } catch (e) {
      setFailure(`Not unlinked: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const fallbackName = floors.find((f) => f.id === link.fallback_floor_id)?.name;
  const busy = update.isPending;

  return (
    <section className="card-inset stack-sm ap-source-card" aria-label={`Meraki network ${link.network_name}`}>
      <div className="ap-side-head">
        <h3 className="ap-side-title">{link.network_name}</h3>
        <span className="text-muted">{link.org_name}</span>
      </div>
      <div className="ap-source-status">
        {link.last_synced_at ? (
          <>
            <span>Last synced {formatBackendDateTime(link.last_synced_at)}</span>{' '}
            <Badge tone={STATUS_TONE[link.last_status] ?? 'neutral'} size="sm">
              {linkStatusText(link)}
            </Badge>
          </>
        ) : (
          <span className="text-muted">Not synced yet</span>
        )}
        {link.last_message && <div className="form-help">{link.last_message}</div>}
      </div>

      {canWrite ? (
        <>
          <label className="form-check">
            <input
              type="checkbox"
              role="switch"
              checked={link.auto_sync}
              disabled={busy}
              onChange={(e) => void save({ auto_sync: e.target.checked })}
            />
            Auto-sync after each collection
          </label>
          <div className="form-group">
            <label className="form-label" htmlFor={`${id}-fallback`}>
              Floor for APs without a Meraki floor plan
            </label>
            <select
              id={`${id}-fallback`}
              className="form-select form-select-sm"
              value={link.fallback_floor_id ?? ''}
              disabled={busy}
              onChange={(e) => void save({ fallback_floor_id: e.target.value ? Number(e.target.value) : null })}
            >
              <option value="">Automatic (the site's first floor)</option>
              {floors.map((f) => (
                <option key={f.id} value={f.id}>
                  {f.name}
                </option>
              ))}
            </select>
          </div>
          <label className="form-check">
            <input
              type="checkbox"
              checked={link.read_radios}
              disabled={busy}
              onChange={(e) => void save({ read_radios: e.target.checked })}
            />
            Read radio channel and power
          </label>
          <div className="toolbar">
            <BusyButton
              type="button"
              className="btn btn-primary btn-sm"
              busy={sync.isPending}
              busyLabel="Starting…"
              onClick={() => void syncNow()}
            >
              Sync now
            </BusyButton>
            <span className="toolbar-spacer" />
            <BusyButton
              type="button"
              className="btn btn-danger btn-sm"
              busy={remove.isPending}
              busyLabel="Unlinking…"
              onClick={() => void unlink()}
            >
              Unlink
            </BusyButton>
          </div>
        </>
      ) : (
        <DefinitionList
          label={`Settings of ${link.network_name}`}
          rows={[
            ['Auto-sync after each collection', link.auto_sync ? 'On' : 'Off'],
            ['Floor for APs without a Meraki floor plan', fallbackName ?? "Automatic (the site's first floor)"],
            ['Read radio channel and power', link.read_radios ? 'Yes' : 'No'],
          ]}
        />
      )}
      {failure && <Callout tone="danger">{failure}</Callout>}
    </section>
  );
}
