import { useMemo, useState } from 'react';

import type { InventoryGroupFull } from '@/api/inventory';

import { countTargetHosts, filterTargetGroups } from './helpers';

interface Props {
  groups: InventoryGroupFull[] | undefined;
  selected: ReadonlySet<number>;
  onChange: (next: Set<number>) => void;
  /** The id of the element naming the picker. */
  labelledBy: string;
  /** Shown in place of the list when the inventory could not be loaded. */
  loadError?: string;
}

/**
 * The inventory groups with their hosts as checkboxes, and a search box: a
 * group's box picks all its hosts. Shared by Launch Job and Run Commands.
 */
export function HostTargetPicker({ groups, selected, onChange, labelledBy, loadError }: Props) {
  const [query, setQuery] = useState('');
  const shownGroups = useMemo(() => filterTargetGroups(groups ?? [], query), [groups, query]);
  const totalHosts = useMemo(() => countTargetHosts(groups ?? []), [groups]);

  function toggle(ids: number[], checked: boolean) {
    const next = new Set(selected);
    ids.forEach((id) => { if (checked) next.add(id); else next.delete(id); });
    onChange(next);
  }

  return (
    <>
      {(groups ?? []).length > 0 && (
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap', marginBottom: '0.5rem' }}>
          <input
            type="search"
            className="form-input"
            placeholder="Search hosts or groups…"
            aria-label="Search targets"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            // Enter in this box would otherwise submit the form around it.
            onKeyDown={(e) => { if (e.key === 'Enter') e.preventDefault(); }}
            style={{ flex: '1 1 200px', width: 'auto' }}
          />
          <span className="text-muted" aria-live="polite" style={{ fontSize: '0.85rem', whiteSpace: 'nowrap' }}>
            {selected.size} of {totalHosts} selected
          </span>
          <button
            type="button"
            className="btn btn-sm btn-secondary"
            disabled={selected.size === 0}
            onClick={() => onChange(new Set())}
          >
            Clear
          </button>
        </div>
      )}
      <div role="group" aria-labelledby={labelledBy} style={{ background: 'var(--bg-secondary)', padding: '1rem', borderRadius: 6, maxHeight: 320, overflowY: 'auto', border: '1px solid var(--border)' }}>
        {(groups ?? []).length === 0 ? (
          <div className="empty-state">{loadError ?? 'No inventory groups available'}</div>
        ) : shownGroups.length === 0 ? (
          <div className="empty-state">No hosts or groups match the search</div>
        ) : shownGroups.map((group) => {
          const hosts = group.hosts ?? [];
          const groupHostIds = hosts.map((h) => h.id);
          const allChecked = hosts.length > 0 && groupHostIds.every((id) => selected.has(id));
          return (
            <div key={group.id} style={{ marginBottom: '0.75rem', paddingBottom: '0.5rem', borderBottom: '1px solid var(--border)' }}>
              <label style={{ display: 'flex', alignItems: 'center', cursor: 'pointer', fontWeight: 600 }}>
                <input
                  type="checkbox"
                  checked={allChecked}
                  onChange={(e) => toggle(groupHostIds, e.target.checked)}
                  style={{ marginRight: '0.5rem' }}
                />
                {group.name}
                <span className="text-muted" style={{ fontWeight: 400, marginLeft: '0.5rem' }}>({hosts.length} hosts)</span>
              </label>
              <div style={{ marginLeft: '1.5rem', marginTop: '0.25rem' }}>
                {hosts.map((h) => (
                  <label key={h.id} style={{ display: 'flex', alignItems: 'center', padding: '0.15rem 0', cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={selected.has(h.id)}
                      onChange={(e) => toggle([h.id], e.target.checked)}
                      style={{ marginRight: '0.5rem' }}
                    />
                    <span>{h.hostname}</span>
                    <span className="text-muted" style={{ marginLeft: '0.5rem', fontSize: '0.85rem' }}>{h.ip_address}</span>
                    <span className="text-muted" style={{ marginLeft: '0.5rem', fontSize: '0.75rem' }}>({h.device_type || 'cisco_ios'})</span>
                  </label>
                ))}
              </div>
            </div>
          );
        })}
      </div>
    </>
  );
}
