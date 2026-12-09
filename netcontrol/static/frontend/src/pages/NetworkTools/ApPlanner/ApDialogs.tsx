import { useId, useState } from 'react';

import { type ApPlacement, useCreateAp } from '@/api/apPlanner';
import { ApiError } from '@/api/client';
import { useUpdateGeoFloor } from '@/api/floorPlan';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { parseFiniteNumber } from '@/lib/numberInput';

import { DEFAULT_PLANNED_RADIOS } from './plannerState';
import { type ImageSize, type Point, scaleFromPoints } from './planning';
import { NAME_MAX } from './radios';

/**
 * Names a new planned AP and creates it, at `position` on the plan (or in
 * the tray when null), with 2.4 and 5 GHz on and automatic channels.
 */
export function AddApModal({
  floorId,
  position,
  onClose,
  onCreated,
}: {
  floorId: number;
  position: Point | null;
  onClose: () => void;
  onCreated: (ap: ApPlacement) => void;
}) {
  const id = useId();
  const [name, setName] = useState('');
  const [serial, setSerial] = useState('');
  const [errors, setErrors] = useState<{ name?: string; serial?: string }>({});
  const [failure, setFailure] = useState<string | null>(null);
  const create = useCreateAp();
  const trimmed = name.trim();
  const disabled = !trimmed || create.isPending;

  const submit = async () => {
    setFailure(null);
    if (!trimmed || trimmed.length > NAME_MAX) {
      setErrors({ name: trimmed ? `At most ${NAME_MAX} characters.` : 'The AP needs a name.' });
      return;
    }
    try {
      const ap = await create.mutateAsync({
        floorId,
        body: {
          name: trimmed,
          ...(serial.trim() ? { serial: serial.trim() } : {}),
          x_pct: position?.x ?? null,
          y_pct: position?.y ?? null,
          radios: [...DEFAULT_PLANNED_RADIOS],
        },
      });
      onCreated(ap);
      onClose();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setErrors({ serial: 'An AP with this serial is already on this floor.' });
      } else {
        setFailure(e instanceof Error ? e.message : String(e));
      }
    }
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Add AP"
      size="small"
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel="Add AP"
          formId={`${id}-form`}
          primaryDisabled={disabled}
          primaryBusy={create.isPending}
          primaryBusyLabel="Adding…"
        />
      }
    >
      <ModalForm id={`${id}-form`} onSubmit={() => void submit()} disabled={disabled}>
        <p className="form-help">
          {position
            ? 'A planned AP at the point you clicked. Set its channels and power in the editor after.'
            : 'A planned AP, not on the plan yet: it waits in the Not placed tray.'}
        </p>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-name`}>
            Name <span className="form-required">*</span>
          </label>
          <input
            id={`${id}-name`}
            className="form-input"
            placeholder="e.g. AP-Lobby-01"
            value={name}
            maxLength={NAME_MAX}
            autoFocus
            aria-invalid={!!errors.name}
            aria-describedby={errors.name ? `${id}-name-error` : undefined}
            onChange={(e) => {
              setName(e.target.value);
              setErrors((prev) => ({ ...prev, name: undefined }));
            }}
          />
          <FieldError id={`${id}-name-error`}>{errors.name}</FieldError>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-serial`}>
            Serial
          </label>
          <input
            id={`${id}-serial`}
            className="form-input"
            placeholder="Optional, e.g. Q2XX-AAAA-0001"
            value={serial}
            spellCheck={false}
            aria-invalid={!!errors.serial}
            aria-describedby={errors.serial ? `${id}-serial-error` : `${id}-serial-help`}
            onChange={(e) => {
              setSerial(e.target.value);
              setErrors((prev) => ({ ...prev, serial: undefined }));
            }}
          />
          <FieldError id={`${id}-serial-error`}>{errors.serial}</FieldError>
          {!errors.serial && (
            <div id={`${id}-serial-help`} className="form-help">
              With the serial of a Meraki AP, the next import fills in its status and radio readings.
            </div>
          )}
        </div>
        {failure && <Callout tone="danger">The AP was not added: {failure}</Callout>}
      </ModalForm>
    </Modal>
  );
}

/**
 * Turns two clicked points and the real distance between them into the
 * floor's width and height in meters, measured at the image's natural size.
 */
export function SetScaleModal({
  floorId,
  points,
  natural,
  onClose,
}: {
  floorId: number;
  points: readonly [Point, Point];
  natural: ImageSize;
  onClose: () => void;
}) {
  const id = useId();
  const [text, setText] = useState('');
  const [failure, setFailure] = useState<string | null>(null);
  const update = useUpdateGeoFloor();
  const meters = parseFiniteNumber(text, 0);
  const result = meters && meters > 0 ? scaleFromPoints(points[0], points[1], natural, meters) : null;
  const tooClose = scaleFromPoints(points[0], points[1], natural, 1) === null;
  const disabled = !result || update.isPending;

  const submit = async () => {
    if (!result) return;
    setFailure(null);
    try {
      await update.mutateAsync({ floorId, body: { width_m: result.width_m, height_m: result.height_m } });
      onClose();
    } catch (e) {
      setFailure(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Set scale"
      size="small"
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel="Set scale"
          formId={`${id}-form`}
          primaryDisabled={disabled}
          primaryBusy={update.isPending}
          primaryBusyLabel="Saving…"
        />
      }
    >
      <ModalForm id={`${id}-form`} onSubmit={() => void submit()} disabled={disabled}>
        {tooClose ? (
          <Callout tone="warning">The two points are on top of each other. Cancel and click two points further apart.</Callout>
        ) : (
          <div className="form-group">
            <label className="form-label" htmlFor={`${id}-m`}>
              Distance between the two points (m)
            </label>
            <input
              id={`${id}-m`}
              className="form-input"
              type="number"
              inputMode="decimal"
              min={0}
              step="any"
              autoFocus
              value={text}
              onChange={(e) => setText(e.target.value)}
              aria-describedby={`${id}-m-help`}
            />
            <div id={`${id}-m-help`} className="form-help">
              {result
                ? `The drawing is ${result.width_m} m wide and ${result.height_m} m tall.`
                : 'Measured along the line you drew, in meters.'}
            </div>
          </div>
        )}
        {failure && <Callout tone="danger">The scale was not saved: {failure}</Callout>}
      </ModalForm>
    </Modal>
  );
}
