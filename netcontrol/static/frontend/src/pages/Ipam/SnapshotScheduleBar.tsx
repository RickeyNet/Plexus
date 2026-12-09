import { type ChangeEvent, type FormEvent, useState } from 'react';

import { useIsAdmin } from '@/api/auth';
import { type IpamSnapshotConfig, useIpamSnapshotConfig, useUpdateIpamSnapshotConfig } from '@/api/ipam';
import { useDialogs } from '@/components/DialogProvider-context';
import { QueryError } from '@/components/QueryError';

import { SNAPSHOT_BOUNDS, snapshotConfigProblem } from './snapshotSchedule';

const BAR_STYLE = {
  marginTop: 'var(--space-2)',
  padding: 'var(--space-2) var(--space-3)',
  background: 'rgba(from var(--text) r g b / 0.04)',
  borderRadius: 'var(--radius-lg)',
  flexWrap: 'wrap',
} as const;
const FIELD_STYLE = { display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em' } as const;

/**
 * The utilization snapshot schedule and the subnet fill alert thresholds
 * (`ipam_snapshot`), shown beside the sync schedule. Admins change them;
 * everyone else sees them.
 */
export function SnapshotScheduleBar() {
  const query = useIpamSnapshotConfig();
  const isAdmin = useIsAdmin();
  if (query.isError && query.data === undefined) {
    return <QueryError what="snapshot schedule" query={query} />;
  }
  const config = query.data?.config;
  if (!config) return null;
  // Remounts on a saved change, so the fields start from the stored values.
  return <SnapshotScheduleForm key={JSON.stringify(config)} config={config} canEdit={isAdmin} />;
}

export function SnapshotScheduleForm({ config, canEdit }: { config: IpamSnapshotConfig; canEdit: boolean }) {
  const { alert } = useDialogs();
  const update = useUpdateIpamSnapshotConfig();
  const [values, setValues] = useState<IpamSnapshotConfig>(config);
  const problem = snapshotConfigProblem(values);
  const isDirty = (Object.keys(config) as (keyof IpamSnapshotConfig)[]).some((k) => values[k] !== config[k]);

  const setNumber = (key: keyof typeof SNAPSHOT_BOUNDS) => (e: ChangeEvent<HTMLInputElement>) =>
    setValues((v) => ({ ...v, [key]: e.target.value === '' ? Number.NaN : Number(e.target.value) }));

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (problem) return;
    update.mutate(values, {
      onError: (err) => {
        void alert({ message: (err as Error).message, variant: 'error' });
      },
    });
  };

  const number = (key: keyof typeof SNAPSHOT_BOUNDS, label: string) => (
    <input
      className="form-input form-input-sm"
      type="number"
      min={SNAPSHOT_BOUNDS[key].min}
      max={SNAPSHOT_BOUNDS[key].max}
      value={Number.isNaN(values[key]) ? '' : values[key]}
      onChange={setNumber(key)}
      disabled={!canEdit}
      style={{ width: 70 }}
      aria-label={label}
    />
  );

  return (
    <form onSubmit={submit} className="toolbar" style={BAR_STYLE} aria-label="Utilization snapshots and fill alerts">
      <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
        <input
          type="checkbox"
          checked={values.enabled}
          onChange={(e) => setValues((v) => ({ ...v, enabled: e.target.checked }))}
          disabled={!canEdit}
        />
        Scheduled utilization snapshots
      </label>
      <label className="text-muted" style={FIELD_STYLE}>
        Every
        {number('interval_hours', 'Snapshot interval in hours')}h
      </label>
      <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
        <input
          type="checkbox"
          checked={values.alerts_enabled}
          onChange={(e) => setValues((v) => ({ ...v, alerts_enabled: e.target.checked }))}
          disabled={!canEdit}
        />
        Subnet fill alerts
      </label>
      <label className="text-muted" style={FIELD_STYLE}>
        Warning at
        {number('warning_pct', 'Warning threshold, percent in use')}%
      </label>
      <label className="text-muted" style={FIELD_STYLE}>
        Critical at
        {number('critical_pct', 'Critical threshold, percent in use')}%
      </label>
      <label
        className="text-muted"
        style={FIELD_STYLE}
        title="Warn when the forecast says a subnet reaches the critical threshold within this many days. 0 turns it off."
      >
        Forecast warning within
        {number('forecast_days', 'Forecast warning window in days, 0 for off')}
        days
      </label>
      {canEdit ? (
        <button
          type="submit"
          className="btn btn-sm btn-primary"
          style={{ marginLeft: 'auto' }}
          disabled={!isDirty || Boolean(problem) || update.isPending}
        >
          {update.isPending ? 'Saving…' : 'Save'}
        </button>
      ) : (
        <span className="text-muted" style={{ marginLeft: 'auto', fontSize: '0.9em' }}>
          Only admins can change this.
        </span>
      )}
      {canEdit && isDirty && problem && (
        <span role="alert" className="text-danger" style={{ flexBasis: '100%', fontSize: '0.9em' }}>
          {problem}
        </span>
      )}
    </form>
  );
}
