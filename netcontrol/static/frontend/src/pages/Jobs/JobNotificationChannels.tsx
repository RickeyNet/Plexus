import { useScheduleChannels } from '@/api/jobSchedules';
import { QueryError } from '@/components/QueryError';

const MAX_NOTIFY_CHANNELS = 20;

/** Schedules and workflows share the same list of channels and selection limit. */
export function JobNotificationChannels({
  selected,
  onChange,
  copying = false,
}: {
  selected: Set<string>;
  onChange: (next: Set<string>) => void;
  copying?: boolean;
}) {
  const query = useScheduleChannels();
  if (query.isError && !query.data) return <QueryError what="notification channels" query={query} />;
  if (!query.data) return <small className="text-muted">Loading notification channels…</small>;

  const channels = query.data;
  const known = new Set(channels.map((c) => c.id));
  // Edits can keep or remove a missing channel. A copy only inherits configured ones.
  const ids = copying ? new Set([...selected].filter((id) => known.has(id))) : selected;
  const removed = [...ids].filter((id) => !known.has(id)).map((id) => ({
    id, name: `Removed channel ${id}`, type: '', enabled: false,
  }));
  if (!channels.length && !removed.length) {
    return <small className="text-muted">No notification channel is set up. An admin adds them under Settings.</small>;
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem' }}>
      {[...channels, ...removed].map((c) => (
        <label key={c.id} style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', overflowWrap: 'anywhere' }}>
          <input
            type="checkbox"
            checked={ids.has(c.id)}
            disabled={ids.size >= MAX_NOTIFY_CHANNELS && !ids.has(c.id)}
            onChange={(e) => {
              const next = new Set(ids);
              if (e.target.checked) next.add(c.id);
              else next.delete(c.id);
              onChange(next);
            }}
          />
          {c.name}
          {c.type && <span className="text-muted">({c.type})</span>}
          {!c.enabled && <span className="text-muted">gets no notice</span>}
        </label>
      ))}
      {ids.size >= MAX_NOTIFY_CHANNELS && <small className="text-muted">You can choose up to {MAX_NOTIFY_CHANNELS} channels.</small>}
    </div>
  );
}
