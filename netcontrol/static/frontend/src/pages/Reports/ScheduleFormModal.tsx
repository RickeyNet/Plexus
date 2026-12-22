import { useId, useState, type FormEvent } from 'react';

import { groupLabel, useInventoryGroupsFull } from '@/api/inventory';
import {
  useCreateReportDefinition,
  useUpdateReportDefinition,
  type ReportDefinition,
} from '@/api/reports';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';

import {
  isScheduleOn,
  parseDefinitionParams,
  REPORT_TYPES,
  SCHEDULE_PRESETS,
  type ReportType,
} from './helpers';

const NO_DAYS = new Set<string>(['compliance', 'network_documentation']);
const OFF = 'off';

interface Props {
  /** The definition to edit; `null` creates a new one. */
  definition: ReportDefinition | null;
  onClose: () => void;
}

export function ScheduleFormModal({ definition, onClose }: Props) {
  const fid = useId();
  const formId = `${fid}-form`;
  const groups = useInventoryGroupsFull();
  const createMut = useCreateReportDefinition();
  const updateMut = useUpdateReportDefinition();
  const params = parseDefinitionParams(definition?.parameters_json);

  const [name, setName] = useState(definition?.name ?? '');
  const [reportType, setReportType] = useState<string>(definition?.report_type ?? 'availability');
  const [groupId, setGroupId] = useState(params.group_id != null ? String(params.group_id) : '');
  const [days, setDays] = useState(String(params.days ?? 30));
  const [schedule, setSchedule] = useState(
    definition && isScheduleOn(definition.schedule) ? definition.schedule.trim() : definition ? OFF : '@daily',
  );
  const [nameError, setNameError] = useState('');
  const [daysError, setDaysError] = useState('');
  const [error, setError] = useState('');

  const showDays = !NO_DAYS.has(reportType);
  const saving = createMut.isPending || updateMut.isPending;
  // A schedule saved as text the presets do not list (`6h`) stays selectable.
  const extra = schedule !== OFF && !SCHEDULE_PRESETS.some((p) => p.value === schedule) ? schedule : '';

  function submit(e: FormEvent) {
    e.preventDefault();
    setError('');
    const trimmed = name.trim();
    setNameError(trimmed ? '' : 'Enter a name.');
    const n = Number(days);
    const daysBad = showDays && !(Number.isInteger(n) && n >= 1 && n <= 3650);
    setDaysError(daysBad ? 'Enter a whole number of days from 1 to 3650.' : '');
    if (!trimmed || daysBad) return;

    // Keep parameters the form has no field for (an edit must not drop them).
    const next: Record<string, unknown> = { ...params };
    delete next.group_id;
    delete next.days;
    if (groupId) next.group_id = parseInt(groupId, 10);
    if (showDays) next.days = n;
    const data = { name: trimmed, parameters_json: JSON.stringify(next), schedule };
    const opts = { onSuccess: onClose, onError: (err: Error) => setError(err.message) };
    if (definition) updateMut.mutate({ id: definition.id, data }, opts);
    else createMut.mutate({ ...data, report_type: reportType }, opts);
  }

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={definition ? 'Edit Scheduled Report' : 'New Scheduled Report'}
      size="medium"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={saving}>
            {saving ? 'Saving…' : definition ? 'Save' : 'Create'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} noValidate>
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-name`}>Name</label>
          <input id={`${fid}-name`} className="form-input" value={name} onChange={(e) => setName(e.target.value)} aria-invalid={!!nameError} />
          <FieldError>{nameError}</FieldError>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-type`}>Report Type</label>
          <select
            id={`${fid}-type`}
            className="form-select"
            value={reportType}
            disabled={!!definition}
            onChange={(e) => setReportType(e.target.value as ReportType)}
          >
            {REPORT_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
            {definition && !REPORT_TYPES.some((t) => t.value === reportType) && (
              <option value={reportType}>{reportType}</option>
            )}
          </select>
          {definition && <small className="text-muted">The type cannot be changed. Create a new schedule for another type.</small>}
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-group`}>Group</label>
          <select id={`${fid}-group`} className="form-select" value={groupId} onChange={(e) => setGroupId(e.target.value)}>
            <option value="">All Groups</option>
            {(groups.data ?? []).map((g) => <option key={g.id} value={g.id}>{groupLabel(g)}</option>)}
          </select>
        </div>
        {showDays && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-days`}>Days</label>
            <input id={`${fid}-days`} className="form-input" inputMode="numeric" value={days} onChange={(e) => setDays(e.target.value)} aria-invalid={!!daysError} />
            <FieldError>{daysError}</FieldError>
          </div>
        )}
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-schedule`}>Runs</label>
          <select id={`${fid}-schedule`} className="form-select" value={schedule} onChange={(e) => setSchedule(e.target.value)}>
            {SCHEDULE_PRESETS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
            {extra && <option value={extra}>Every {extra}</option>}
            <option value={OFF}>Off (never runs by itself)</option>
          </select>
        </div>
      </form>
    </Modal>
  );
}
