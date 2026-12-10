import { useId, useState } from 'react';

import {
  type TopologyMute,
  type TopologyMuteTarget,
  useBulkMuteTopologyEntities,
  useMuteTopologyEntity,
} from '@/api/monitoring';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { joinNames } from '@/lib/formatCount';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';
import {
  BULK_MUTE_MAX,
  MUTE_REASON_MAX,
  bulkMuteRequestBody,
  entityTypeLabel,
  isMuteReasonValid,
  muteEntityChoiceLabel,
  muteRequestBody,
  muteTargetsLabel,
  submitMute,
} from '@/pages/Dashboard/sourceHealth';

type MuteEntityModalProps = {
  onClose: () => void;
  /** Called once the mute is stored, before the dialog closes (not on Cancel). */
  onMuted?: () => void;
} & (
  | { target: TopologyMuteTarget; targets?: never }
  | { targets: readonly TopologyMuteTarget[]; target?: never }
);

/** How many names the dialog lists for several targets before "and N more". */
const NAMES_SHOWN = 3;

/**
 * Mutes an integration entity, or everything at its site, with a reason. The
 * one mute dialog, opened from the Dashboard's integration problems and from
 * Monitoring -> Availability & SLA -> Integrations. With several `targets` it
 * mutes each of them (entity scope only) in one bulk request. (On screen the
 * thing muted is named by its type: device, tunnel, site...)
 */
export function MuteEntityModal({ target, targets, onClose, onMuted }: MuteEntityModalProps) {
  const fid = useId();
  const formId = `${fid}-form`;
  const [scope, setScope] = useState<TopologyMute['scope']>('entity');
  const [reason, setReason] = useState('');
  const [error, setError] = useState<string | null>(null);
  const mute = useMuteTopologyEntity();
  const bulkMute = useBulkMuteTopologyEntities();

  const list: readonly TopologyMuteTarget[] = targets ?? (target ? [target] : []);
  // One target keeps the single route and its entity / site choice.
  const one = list.length === 1 ? list[0] : null;
  const tooMany = list.length > BULK_MUTE_MAX;
  const canMute = list.length > 0 && !tooMany && isMuteReasonValid(reason);
  const busy = mute.isPending || bulkMute.isPending;

  function done() {
    onMuted?.();
    onClose();
  }

  async function handleMute() {
    setError(null);
    setError(
      one
        ? await submitMute(mute.mutateAsync, muteRequestBody(one, scope, reason), done)
        : await submitMute(bulkMute.mutateAsync, bulkMuteRequestBody(list, reason), done),
    );
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Mute alerts"
      size="small"
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel="Mute"
          primaryDisabled={!canMute}
          primaryBusy={busy}
          primaryBusyLabel="Muting…"
          formId={formId}
        />
      }
    >
      <ModalForm id={formId} onSubmit={() => void handleMute()} disabled={!canMute || busy} className="stack">
        {error && <Callout tone="danger">{error}</Callout>}
        {one ? (
          <>
            <div>
              {entityTypeLabel(one.entity_type)} <strong>{one.name}</strong>{' '}
              <span className="text-muted">({sourceTypeLabel(one.provider)})</span>
            </div>
            <div role="radiogroup" aria-label="What to mute" style={{ display: 'grid', gap: 'var(--space-1)' }}>
              <label style={{ display: 'flex', gap: 'var(--space-2)', alignItems: 'center' }}>
                <input
                  type="radio"
                  name={`${fid}-scope`}
                  value="entity"
                  checked={scope === 'entity'}
                  onChange={() => setScope('entity')}
                />
                {muteEntityChoiceLabel(one.entity_type)}
              </label>
              {one.site && (
                <label style={{ display: 'flex', gap: 'var(--space-2)', alignItems: 'center' }}>
                  <input
                    type="radio"
                    name={`${fid}-scope`}
                    value="site"
                    checked={scope === 'site'}
                    onChange={() => setScope('site')}
                  />
                  Everything at site {one.site}
                </label>
              )}
            </div>
          </>
        ) : (
          <div>
            <div>
              <strong>{muteTargetsLabel(list)}</strong>{' '}
              <span className="text-muted">
                ({[...new Set(list.map((t) => sourceTypeLabel(t.provider)))].join(', ')})
              </span>
            </div>
            <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
              {joinNames(list.map((t) => t.name), NAMES_SHOWN)}
            </div>
          </div>
        )}
        {tooMany && (
          <Callout tone="warning">
            Only {BULK_MUTE_MAX} can be muted at once, and {list.length} are selected. Narrow the list with the
            filters or the search, and mute the rest in another round.
          </Callout>
        )}
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-reason`}>
            Reason
          </label>
          <input
            id={`${fid}-reason`}
            className="form-input"
            required
            maxLength={MUTE_REASON_MAX}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            autoFocus
          />
        </div>
        <p className="text-muted" style={{ margin: 0, fontSize: 'var(--text-sm)' }}>
          {one
            ? 'Once muted, it is left off the Dashboard and sends no notifications until unmuted.'
            : 'Each one is muted on its own; the rest of their sites stays unmuted. Once muted, they are left off ' +
              'the Dashboard and send no notifications until unmuted.'}
        </p>
      </ModalForm>
    </Modal>
  );
}
