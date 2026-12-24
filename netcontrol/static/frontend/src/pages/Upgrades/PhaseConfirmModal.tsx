import { useEffect, useId, useMemo, useState } from 'react';

import {
  type UpgradeDevice,
  type UpgradePhase,
  useExecuteUpgradePhase,
} from '@/api/upgrades';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { toLocalInputValue } from '@/lib/datetime';

import { phaseLabel, stackReloads } from './helpers';

interface Props {
  campaignId: number;
  phase: UpgradePhase;
  schedule: boolean;
  selectedDeviceIds: number[];
  explicitDeviceIds?: number[];
  /** The campaign's devices, to name the stacks that reload; none for a UPS campaign. */
  devices: UpgradeDevice[];
  onClose: () => void;
}

function defaultScheduleValue(): { min: string; value: string } {
  const min = new Date(Date.now() + 60 * 1000);
  min.setSeconds(0, 0);
  const def = new Date(Date.now() + 30 * 60 * 1000);
  def.setSeconds(0, 0);
  return { min: toLocalInputValue(min), value: toLocalInputValue(def) };
}

export function PhaseConfirmModal({
  campaignId,
  phase,
  schedule,
  selectedDeviceIds,
  explicitDeviceIds,
  devices,
  onClose,
}: Props) {
  const execute = useExecuteUpgradePhase();
  const deviceIds = explicitDeviceIds ?? selectedDeviceIds;
  const targetText =
    deviceIds.length > 0
      ? `${deviceIds.length} selected device(s)`
      : 'all campaign devices';

  const initialSchedule = useMemo(() => defaultScheduleValue(), []);
  const [scheduledAt, setScheduledAt] = useState(initialSchedule.value);
  const [error, setError] = useState<string | null>(null);
  const [timeError, setTimeError] = useState<string | null>(null);
  const formId = useId();
  const timeErrorId = useId();
  const timezone =
    Intl.DateTimeFormat().resolvedOptions().timeZone || 'local timezone';

  useEffect(() => {
    // Clear any stale mutation state on open (error starts null already).
    execute.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const label = phaseLabel(phase);
  const isActivate = phase === 'activate';
  const isCpld = phase === 'cpld';
  const isEpld = phase === 'epld';
  const { stacks, unread } = stackReloads(isActivate ? devices : [], deviceIds);
  const title = schedule
    ? 'Schedule Reload (Activate)'
    : phase === 'verify'
      ? 'Verify Upgrade'
      : phase === 'verify_prestage'
        ? 'Check Status'
        : isCpld
          ? 'Upgrade Supervisor CPLD'
          : isEpld
            ? label
            : `Execute ${label}`;

  const body = schedule
    ? `Schedule the activate/reload phase for ${targetText}.`
    : isActivate
      ? `This will reload switches and cause downtime on ${targetText}. Are you sure?`
      : phase === 'verify'
        ? `Connect to ${targetText} and check the running version against the target?`
        : phase === 'verify_prestage'
          ? `Connect to ${targetText} and update the checkmarks from what is on the switch: already on the target version, or the image fully transferred (MD5 matches the server copy) and expanded. Nothing is copied, installed or reloaded.`
          : isCpld
            ? `Upgrade the supervisor CPLD on ${targetText} where it is behind the running release (Catalyst 9400 only; other devices are skipped, and nothing is sent where it is current). A standby supervisor reloads and power cycles for about 5 minutes while the active keeps forwarding; a chassis with one supervisor reloads and stops forwarding. The switchover to finish the second supervisor is left to you. Are you sure?`
            : isEpld
              ? `Upgrade the EPLDs on ${targetText} (NX-OS only; other devices are skipped, and nothing is sent where none needs it). A switch that needs it reloads and stops forwarding. The switches of a vPC pair go one at a time, and the second waits until the pair is healthy again. Are you sure?`
              : `Run ${label} phase on ${targetText}?`;

  const confirmText = schedule
    ? 'Schedule Reload'
    : isActivate
      ? 'Activate & Reload'
      : phase === 'verify'
        ? 'Verify'
        : phase === 'verify_prestage'
          ? 'Run Check'
          : isCpld
            ? 'Upgrade CPLD (reload)'
            : isEpld
              ? 'Upgrade EPLD (reload)'
              : `Run ${label}`;

  const confirmClass = schedule || isActivate || isCpld || isEpld ? 'btn-danger' : 'btn-primary';

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setTimeError(null);

    let scheduledIso: string | undefined;
    if (schedule) {
      const when = new Date(scheduledAt);
      if (!scheduledAt || Number.isNaN(when.getTime())) {
        setTimeError('Choose a valid schedule time');
        return;
      }
      if (when <= new Date()) {
        setTimeError('Schedule time must be in the future');
        return;
      }
      scheduledIso = when.toISOString();
    }

    execute.mutate(
      {
        campaignId,
        payload: {
          phase,
          device_ids: deviceIds,
          ...(scheduledIso ? { scheduled_at: scheduledIso } : {}),
        },
      },
      {
        onSuccess: () => onClose(),
        onError: (err) => setError((err as Error).message),
      },
    );
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={title}
      size="small"
      footer={
        <>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={onClose}
            disabled={execute.isPending}
          >
            Cancel
          </button>
          <button
            type="submit"
            form={formId}
            className={`btn ${confirmClass}`}
            disabled={execute.isPending}
          >
            {execute.isPending ? 'Working…' : confirmText}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit}>
        <p style={{ margin: '0 0 0.75rem', opacity: 0.85 }}>{body}</p>
        {stacks.length > 0 && (
          <>
            <p style={{ margin: '0 0 0.25rem' }}>All members of a stack reload together:</p>
            <ul style={{ margin: '0 0 0.75rem', paddingLeft: '1.25rem' }}>
              {stacks.map((s) => (
                <li key={s.id}>
                  <strong>{s.name}</strong>: all {s.members} members will reload
                </li>
              ))}
            </ul>
          </>
        )}
        {unread > 0 && (
          <p style={{ margin: '0 0 0.75rem', opacity: 0.85 }}>
            {`The stack size of ${unread} device(s) has not been read yet. If one is a stack, all of its members reload. Check status reads the size of a Cisco IOS stack.`}
          </p>
        )}
        {schedule && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-run-at`}>Run At ({timezone})</label>
            <input
              id={`${formId}-run-at`}
              type="datetime-local"
              className="form-input"
              required
              min={initialSchedule.min}
              value={scheduledAt}
              aria-invalid={!!timeError}
              aria-describedby={timeError ? timeErrorId : undefined}
              onChange={(e) => {
                setScheduledAt(e.target.value);
                setTimeError(null);
              }}
            />
            <FieldError id={timeErrorId}>{timeError}</FieldError>
            <p style={{ fontSize: '0.85em', opacity: 0.75, marginTop: '0.5rem' }}>
              Devices will reload at this time, which can cause downtime.
            </p>
          </div>
        )}
        {error && <Callout tone="danger">{error}</Callout>}
      </form>
    </Modal>
  );
}
