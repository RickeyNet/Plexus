import { useId, useState } from 'react';

import { type ApPlacement, type ApUpdateInput, useResetApPosition, useUpdateAp } from '@/api/apPlanner';
import type { GeoFloor } from '@/api/floorPlan';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DefinitionList } from '@/components/DefinitionList';
import { DeleteButton } from '@/components/DeleteButton';
import { FieldError } from '@/components/FieldError';
import { ModalForm } from '@/components/ModalForm';
import { formatBackendDateTime } from '@/lib/datetime';
import { statusColor } from '@/pages/FloorPlan/statusColor';

import { ApFloorSelect } from './ApFloorSelect';
import { floorMoveError } from './pending';
import {
  apStatusText,
  BAND_LABELS,
  draftsToRadios,
  draftToRadio,
  NAME_MAX,
  nameChange,
  observedLabel,
  plannedDiffers,
  POWER_MAX_DBM,
  POWER_MIN_DBM,
  positionSourceLabel,
  radioDraft,
  radioDraftErrors,
  type RadioDraft,
  radioDrafts,
  radioFor,
  VALID_CHANNELS,
  VALID_WIDTHS,
} from './radios';

interface Props {
  floorId: number;
  ap: ApPlacement;
  canWrite: boolean;
  /** The floor has an image, so an unplaced AP can be placed on it. */
  canPlace: boolean;
  onClose: () => void;
  /** Starts placing this (unplaced) AP: the next click on the plan sets its position. */
  onPlace: (apId: number) => void;
  onDelete: (ap: ApPlacement) => void;
  /** The site's floors, for moving the AP to another one. */
  floors?: readonly Pick<GeoFloor, 'id' | 'name'>[];
  /** The AP was moved to another floor: follow it there. */
  onMoved?: (ap: ApPlacement) => void;
}

/**
 * The selected AP: its Meraki facts read-only, its name and notes, and one
 * row per band with the planned channel, width and power beside what Meraki
 * last reported. A name unlike the one in Meraki asks which of the two to
 * use. Save sends the whole `radios` array, and the name only when the user
 * changed it. Mounted with a `key` per AP so each AP starts from its own
 * values.
 */
export function ApEditor({
  floorId,
  ap,
  canWrite,
  canPlace,
  onClose,
  onPlace,
  onDelete,
  floors = [],
  onMoved,
}: Props) {
  const id = useId();
  // Null until the user types: the field follows the AP's name.
  const [typedName, setTypedName] = useState<string | null>(null);
  const [notes, setNotes] = useState(ap.notes ?? '');
  const [drafts, setDrafts] = useState<RadioDraft[]>(() => radioDrafts(ap.radios));
  const [nameError, setNameError] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const update = useUpdateAp();
  const reset = useResetApPosition();
  const confirm = useUpdateAp();
  const choose = useUpdateAp();
  const move = useUpdateAp();
  const [floorError, setFloorError] = useState<string | null>(null);

  const radioErrors = drafts.map(radioDraftErrors);
  const invalid = radioErrors.some((e) => Object.keys(e).length > 0);
  const busy = update.isPending;
  const choosing = choose.isPending ? choose.variables?.body.name_choice : undefined;

  const setDraft = (band: RadioDraft['band'], change: Partial<RadioDraft>) => {
    setSaved(false);
    setDrafts((list) => list.map((d) => (d.band === band ? { ...d, ...change } : d)));
  };

  const save = async () => {
    setFailure(null);
    setSaved(false);
    const { name, error } = nameChange(typedName, ap.name);
    if (error) {
      setNameError(error);
      return;
    }
    if (invalid) return;
    try {
      await update.mutateAsync({
        floorId,
        apId: ap.id,
        body: { name, notes: notes.trim(), radios: draftsToRadios(drafts) },
      });
      // Not what the user typed while it was saving.
      setTypedName((now) => (now === typedName ? null : now));
      setSaved(true);
    } catch (e) {
      setFailure(e instanceof Error ? e.message : String(e));
    }
  };

  const resetPosition = async () => {
    setFailure(null);
    try {
      await reset.mutateAsync({ floorId, apId: ap.id });
    } catch (e) {
      setFailure(`The position was not reset: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const confirmLocation = async () => {
    setFailure(null);
    try {
      await confirm.mutateAsync({ floorId, apId: ap.id, body: { needs_review: false } });
    } catch (e) {
      setFailure(`The location was not confirmed: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const chooseName = async (choice: NonNullable<ApUpdateInput['name_choice']>) => {
    setFailure(null);
    setSaved(false);
    try {
      await choose.mutateAsync({ floorId, apId: ap.id, body: { name_choice: choice } });
      if (choice === 'meraki') {
        setTypedName(null);
        setNameError(null);
      }
    } catch (e) {
      setFailure(`The name choice was not saved: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const moveToFloor = async (toFloorId: number) => {
    if (toFloorId === floorId) return;
    setFloorError(null);
    setFailure(null);
    try {
      const moved = await move.mutateAsync({ floorId, apId: ap.id, body: { floor_id: toFloorId } });
      onMoved?.(moved);
    } catch (e) {
      setFloorError(floorMoveError(e));
    }
  };

  const placed = ap.x_pct != null && ap.y_pct != null;
  const canReset = canWrite && ap.locked && ap.lat != null && ap.lng != null;

  return (
    <section className="stack-sm" aria-label={`AP ${ap.name}`}>
      <div className="ap-side-head">
        <h3 className="ap-side-title">{ap.name}</h3>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>
          Back to list
        </button>
      </div>

      {ap.needs_review && (
        <Callout
          tone="warning"
          title="New from Meraki"
          action={
            canWrite && (
              <BusyButton
                type="button"
                className="btn btn-secondary btn-sm"
                busy={confirm.isPending}
                busyLabel="Confirming…"
                title="Keep it where it is and stop listing it as needing a location"
                onClick={() => void confirmLocation()}
              >
                Confirm location
              </BusyButton>
            )
          }
        >
          Check where it is (drag it or move it to its floor), then confirm.
        </Callout>
      )}

      {ap.name_state === 'differs' && (
        <Callout tone="warning" title="Name differs from Meraki">
          <div className="stack stack-sm">
            <div>
              The name is <strong>{ap.name}</strong> in Plexus and <strong>{ap.vendor_name}</strong> in Meraki. A sync
              keeps the Plexus name.
            </div>
            {canWrite && (
              <div className="section-actions">
                <BusyButton
                  className="btn btn-secondary btn-sm"
                  busy={choosing === 'meraki'}
                  busyLabel="Saving…"
                  disabled={choose.isPending}
                  onClick={() => void chooseName('meraki')}
                >
                  Use Meraki name
                </BusyButton>
                <BusyButton
                  className="btn btn-secondary btn-sm"
                  busy={choosing === 'plexus'}
                  busyLabel="Saving…"
                  disabled={choose.isPending}
                  title="Keep it and stop asking, until Meraki renames the AP"
                  onClick={() => void chooseName('plexus')}
                >
                  Keep Plexus name
                </BusyButton>
              </div>
            )}
          </div>
        </Callout>
      )}

      <DefinitionList
        label="AP details"
        rows={[
          ['Serial', ap.serial || 'Planned (no serial)'],
          ['Model', ap.model || '-'],
          ['MAC', ap.mac || '-'],
          [
            'Status',
            <span key="status">
              <span className="ap-status-dot" style={{ background: statusColor(ap.status) }} aria-hidden="true" />{' '}
              {apStatusText(ap.status)}
            </span>,
          ],
          ['Clients', ap.clients ?? '-'],
          ['RF profile', ap.rf_profile || '-'],
          [
            'Position',
            <span key="position" className="ap-position">
              {positionSourceLabel(ap)}
              {ap.locked && placed && <Badge tone="info" size="sm">Locked</Badge>}
              {canReset && (
                <BusyButton
                  type="button"
                  className="btn btn-secondary btn-xs"
                  busy={reset.isPending}
                  busyLabel="Resetting…"
                  onClick={() => void resetPosition()}
                  title="Unlock the AP and put it back where Meraki places it"
                >
                  Reset to Meraki location
                </BusyButton>
              )}
              {canWrite && !placed && canPlace && (
                <button type="button" className="btn btn-secondary btn-xs" onClick={() => onPlace(ap.id)}>
                  Place on plan
                </button>
              )}
            </span>,
          ],
          ['Read from Meraki', ap.observed_at ? formatBackendDateTime(ap.observed_at) : 'Never'],
        ]}
      />

      {canWrite && floors.length > 1 && (
        <ApFloorSelect
          value={floorId}
          floors={floors}
          disabled={move.isPending}
          error={floorError}
          onChange={(to) => void moveToFloor(to)}
        />
      )}

      <ModalForm id={`${id}-form`} onSubmit={() => void save()} disabled={!canWrite || busy || invalid}>
        <fieldset className="fieldset-plain stack-sm" disabled={!canWrite}>
          <div className="form-group">
            <label className="form-label" htmlFor={`${id}-name`}>
              Name
            </label>
            <input
              id={`${id}-name`}
              className="form-input"
              value={typedName ?? ap.name}
              maxLength={NAME_MAX}
              aria-invalid={!!nameError}
              aria-describedby={nameError ? `${id}-name-error` : undefined}
              onChange={(e) => {
                setTypedName(e.target.value);
                setNameError(null);
                setSaved(false);
              }}
            />
            <FieldError id={`${id}-name-error`}>{nameError}</FieldError>
            {ap.name_state === 'kept' && (
              <div className="ap-radio-observed form-help">
                <span>Meraki: {ap.vendor_name}</span>
                {canWrite && (
                  <BusyButton
                    className="btn btn-secondary btn-xs"
                    busy={choose.isPending}
                    busyLabel="Saving…"
                    onClick={() => void chooseName('meraki')}
                  >
                    Use Meraki name
                  </BusyButton>
                )}
              </div>
            )}
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${id}-notes`}>
              Notes
            </label>
            <textarea
              id={`${id}-notes`}
              className="form-textarea"
              rows={2}
              value={notes}
              onChange={(e) => {
                setNotes(e.target.value);
                setSaved(false);
              }}
            />
          </div>

          <h4 className="ap-side-subtitle">Radios</h4>
          {drafts.map((draft, i) => (
            <RadioRow
              key={draft.band}
              idPrefix={`${id}-${draft.band}`}
              draft={draft}
              errors={radioErrors[i]}
              ap={ap}
              canWrite={canWrite}
              onChange={(change) => setDraft(draft.band, change)}
            />
          ))}
        </fieldset>

        {failure && <Callout tone="danger">{failure}</Callout>}
        {saved && <Callout tone="success">Saved.</Callout>}

        {canWrite && (
          <div className="ap-editor-actions">
            <BusyButton type="submit" className="btn btn-primary" busy={busy} busyLabel="Saving…" disabled={invalid}>
              Save
            </BusyButton>
            <DeleteButton size="md" onClick={() => onDelete(ap)} aria-label={`Delete AP ${ap.name}`} />
          </div>
        )}
      </ModalForm>
    </section>
  );
}

function RadioRow({
  idPrefix,
  draft,
  errors,
  ap,
  canWrite,
  onChange,
}: {
  idPrefix: string;
  draft: RadioDraft;
  errors: ReturnType<typeof radioDraftErrors>;
  ap: ApPlacement;
  canWrite: boolean;
  onChange: (change: Partial<RadioDraft>) => void;
}) {
  const band = draft.band;
  const observed = radioFor(ap.observed, band);
  const differs = plannedDiffers(draftToRadio(draft), observed);
  const channelValue = draft.channel;
  // A stored channel the list does not offer (an old or odd value) stays selectable so it shows.
  const channels = VALID_CHANNELS[band];
  const extraChannel = channelValue && !channels.includes(Number(channelValue)) ? channelValue : null;
  const widthValue = draft.width;
  const widths = VALID_WIDTHS[band];
  const extraWidth = widthValue && !widths.includes(Number(widthValue)) ? widthValue : null;

  return (
    <div className="card-inset ap-radio-row" role="group" aria-label={BAND_LABELS[band]}>
      <div className="ap-radio-head">
        <label className="form-check">
          <input type="checkbox" checked={draft.enabled} onChange={(e) => onChange({ enabled: e.target.checked })} />
          <strong>{BAND_LABELS[band]}</strong>
        </label>
        {differs && (
          <Badge tone="warning" size="sm" title="The planned settings differ from what Meraki last reported">
            Differs from Meraki
          </Badge>
        )}
      </div>
      <div className="ap-radio-fields">
        <div className="form-group">
          <label className="form-label" htmlFor={`${idPrefix}-ch`}>
            Channel
          </label>
          <select
            id={`${idPrefix}-ch`}
            className="form-select form-select-sm"
            value={channelValue}
            disabled={!draft.enabled}
            aria-invalid={!!errors.channel}
            onChange={(e) => onChange({ channel: e.target.value })}
          >
            <option value="">Auto</option>
            {extraChannel && <option value={extraChannel}>{extraChannel}</option>}
            {channels.map((ch) => (
              <option key={ch} value={String(ch)}>
                {ch}
              </option>
            ))}
          </select>
          <FieldError>{errors.channel}</FieldError>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${idPrefix}-w`}>
            Width
          </label>
          <select
            id={`${idPrefix}-w`}
            className="form-select form-select-sm"
            value={widthValue}
            disabled={!draft.enabled}
            aria-invalid={!!errors.width}
            onChange={(e) => onChange({ width: e.target.value })}
          >
            <option value="">-</option>
            {extraWidth && <option value={extraWidth}>{extraWidth} MHz</option>}
            {widths.map((w) => (
              <option key={w} value={String(w)}>
                {w} MHz
              </option>
            ))}
          </select>
          <FieldError>{errors.width}</FieldError>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${idPrefix}-p`}>
            Power (dBm)
          </label>
          <input
            id={`${idPrefix}-p`}
            className="form-input form-input-sm"
            type="number"
            inputMode="decimal"
            min={POWER_MIN_DBM}
            max={POWER_MAX_DBM}
            step="any"
            placeholder="Auto"
            value={draft.power}
            disabled={!draft.enabled}
            aria-invalid={!!errors.power}
            onChange={(e) => onChange({ power: e.target.value })}
          />
          <FieldError>{errors.power}</FieldError>
        </div>
      </div>
      <div className="ap-radio-observed">
        <span className="text-muted">{observedLabel(ap, band)}</span>
        {canWrite && observed && ap.observed_at && (
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            onClick={() => onChange({ ...radioDraft(band, observed) })}
            aria-label={`Use the Meraki values for ${BAND_LABELS[band]}`}
          >
            Use Meraki values
          </button>
        )}
      </div>
    </div>
  );
}
