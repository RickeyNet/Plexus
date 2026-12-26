import { useId, useState } from 'react';

import {
  type MonitoringKind,
  useCreateMonitoringKindRule,
  useMonitoringKindPreview,
  useMonitoringKindRules,
} from '@/api/monitoringKinds';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { countLabel } from '@/lib/formatCount';

import { EMPTY_KIND, KIND_FIELDS, kindValues } from './monitoringKinds';

/**
 * Stops monitoring every inventory device of a kind, present and future,
 * showing how many it matches before it is saved.
 */
export function KindRuleModal({ initial = EMPTY_KIND, onClose }: { initial?: MonitoringKind; onClose: () => void }) {
  const id = useId();
  const [kind, setKind] = useState<MonitoringKind>(initial);
  const options = useMonitoringKindRules();
  const chosen = KIND_FIELDS.some((field) => kind[field.prop]);
  const preview = useMonitoringKindPreview(chosen ? kind : null);
  const create = useCreateMonitoringKindRule();

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Stop monitoring a kind of device"
      size="small"
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel="Stop monitoring"
          primaryDisabled={!chosen || !preview.data}
          primaryBusy={create.isPending}
          primaryBusyLabel="Saving…"
          onPrimary={() => create.mutate(kind, { onSuccess: onClose })}
        />
      }
    >
      {create.error && <Callout tone="danger">The choice was not saved: {create.error.message} Try again.</Callout>}
      {options.error && <Callout tone="danger">The kinds could not be read: {options.error.message}</Callout>}
      <p style={{ marginTop: 0 }}>
        Every device with all you choose here, added now or later, is not polled and raises no alert, and its open
        polling alerts are closed. Turn the choice off under Monitoring &gt; Configure &gt; Not monitored.
      </p>
      {KIND_FIELDS.map((field) => (
        <div className="form-group" key={field.prop}>
          <label className="form-label" htmlFor={`${id}-${field.prop}`}>
            {field.label}
          </label>
          <select
            id={`${id}-${field.prop}`}
            className="form-select"
            value={kind[field.prop]}
            onChange={(e) => setKind({ ...kind, [field.prop]: e.target.value })}
          >
            <option value="">Any</option>
            {kindValues(options.data?.kinds ?? [], field.prop, kind).map((v) => (
              <option key={v} value={v}>
                {v}
              </option>
            ))}
          </select>
        </div>
      ))}
      <p role="status">
        {!chosen
          ? 'Choose at least one.'
          : preview.error
            ? `The devices could not be counted: ${preview.error.message}`
            : preview.data
              ? `Matches ${countLabel(preview.data.match_count, 'device', 'devices')} now.`
              : 'Counting…'}
      </p>
    </Modal>
  );
}
